import socket
import urllib.error

import pytest

from clip_factory.http_utils import HTTPClientError, download_url, request_json


def test_request_json_applies_body_timeout_and_retries():
    calls, applied, delays = [], [], []
    class Response:
        def __init__(self): self.fp = self
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def settimeout(self, value): applied.append(value)
        def recv(self, count): return b""
        def read1(self, count): raise socket.timeout("stalled")
    def opener(request, timeout):
        calls.append((request.full_url, timeout))
        return Response()
    with pytest.raises(HTTPClientError, match="failed after 2 attempts"):
        request_json("https://example.test/api", timeout=2, retries=2,
                     opener=opener, sleep=delays.append)
    assert len(calls) == 2 and len(applied) == 2
    assert all(0 < value <= 2 for value in applied)
    assert delays == [0.5]


def test_media_downloader_rejects_unofficial_host_before_request(tmp_path):
    called = []
    with pytest.raises(HTTPClientError, match="outside the source's official HTTPS host"):
        download_url("https://example.test/video.mp4", tmp_path / "video.mp4",
                     allowed_hosts={"images-assets.nasa.gov"},
                     opener=lambda *args, **kwargs: called.append(args))
    assert called == []
