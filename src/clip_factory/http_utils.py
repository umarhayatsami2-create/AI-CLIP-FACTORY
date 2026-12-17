"""Small standard-library HTTP helpers with total response deadlines."""
from __future__ import annotations

import http.client
import json
import os
import random
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Iterable


class HTTPClientError(RuntimeError):
    pass


USER_AGENT = "AI-Clip-Factory/0.1 (local production pipeline)"


def _socket_for(response: object):
    pending = [response]
    seen = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if callable(getattr(current, "settimeout", None)) and callable(getattr(current, "recv", None)):
            return current
        for name in ("fp", "raw", "_sock", "sock"):
            child = getattr(current, name, None)
            if child is not None:
                pending.append(child)
    return None


def _reader(response: object):
    for current in (response, getattr(response, "fp", None)):
        method = getattr(current, "read1", None)
        if callable(method):
            return method
    method = getattr(response, "read", None)
    if callable(method):
        return lambda size: method(1)
    raise HTTPClientError("HTTP response has no readable body.")


def _read(response: object, deadline: float, monotonic: Callable[[], float],
          maximum: int) -> bytes:
    sock = _socket_for(response)
    if sock is None:
        raise HTTPClientError("Cannot enforce a total response-body timeout.")
    read = _reader(response)
    body = bytearray()
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError("HTTP response exceeded its total timeout.")
        sock.settimeout(remaining)
        chunk = read(65536)
        if monotonic() > deadline:
            raise TimeoutError("HTTP response exceeded its total timeout.")
        if not chunk:
            return bytes(body)
        body.extend(chunk)
        if len(body) > maximum:
            raise HTTPClientError(f"HTTP response exceeds {maximum} bytes.")


def request_json(url: str, *, timeout: float = 30, retries: int = 3,
                 opener: Callable = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic) -> dict:
    if timeout <= 0 or not 1 <= retries <= 5:
        raise ValueError("Timeout must be positive and retries must be between 1 and 5.")
    error = None
    for attempt in range(retries):
        deadline = monotonic() + timeout
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with opener(request, timeout=timeout) as response:
                data = _read(response, deadline, monotonic, 32 * 1024 * 1024)
            return json.loads(data.decode("utf-8"))
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                socket.timeout, OSError, json.JSONDecodeError) as exc:
            error = exc
            if attempt + 1 < retries:
                sleep(min(8, 0.5 * (2 ** attempt)))
    raise HTTPClientError(f"Request to {url} failed after {retries} attempts: {error}") from error


def download_url(url: str, destination: str | Path, *, allowed_hosts: Iterable[str],
                 timeout: float = 300, retries: int = 3, maximum: int = 2_000_000_000,
                 expected_size: int | None = None, opener: Callable = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in set(allowed_hosts):
        raise HTTPClientError("Refusing media URL outside the source's official HTTPS host.")
    if timeout <= 0 or not 1 <= retries <= 5:
        raise ValueError("Timeout must be positive and retries must be between 1 and 5.")
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error = None
    for attempt in range(retries):
        deadline = monotonic() + timeout
        try:
            target.unlink(missing_ok=True)
            total = 0
            with opener(request, timeout=timeout) as response, target.open("wb") as output:
                sock = _socket_for(response)
                if sock is None:
                    raise HTTPClientError("Cannot enforce a total media response timeout.")
                read = _reader(response)
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Media response exceeded its total timeout.")
                    sock.settimeout(remaining)
                    chunk = read(1024 * 1024)
                    if monotonic() > deadline:
                        raise TimeoutError("Media response exceeded its total timeout.")
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > maximum or (expected_size is not None and total > expected_size):
                        raise ValueError("Downloaded media exceeds its verified size limit.")
                    output.write(chunk)
            if total < 1024:
                raise ValueError("Downloaded media is missing or unexpectedly small.")
            if expected_size is not None and total != expected_size:
                raise ValueError("Downloaded media size differs from source metadata.")
            return
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                socket.timeout, OSError, ValueError) as exc:
            last_error = exc
            target.unlink(missing_ok=True)
            if attempt + 1 < retries:
                sleep(min(8, 0.5 * (2 ** attempt)))
    raise HTTPClientError(f"Media download failed after {retries} attempts: {last_error}") from last_error
