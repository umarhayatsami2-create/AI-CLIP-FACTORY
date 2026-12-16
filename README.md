# AI-CLIP-FACTORY

A rights-gated foundation for a future automated clipping workflow targeting up to **3 clips per day**. This repository currently includes the permission register and a Python checker; video processing, discovery, cloud scheduling, Drive delivery, and publishing are not implemented.

## Safety and cost rules

- Process only footage whose documented permission explicitly allows editing and reposting.
- Never infer permission from public availability, a hashtag, or platform presence.
- No paid APIs, AI credits, subscriptions, billing, or automatic upgrades.
- Stop safely when local resources are insufficient. Three clips per day cannot be guaranteed.
- Never bypass DRM, access controls, paywalls, or platform download restrictions.

## What is included

- `config/approved_sources.csv`: empty-by-default rights register.
- `src/clip_factory/rights.py`: fail-closed permission check for a source and local file.
- `config/settings.toml`: explicit permission requirements.
- `tests/`: basic checks for approval, evidence, use permissions, expiry, and invalid inputs.

The checker does not download, edit, or publish videos.

## Beginner setup

Install Python 3.10 or newer. In a terminal, from the repository folder:

```powershell
py -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[test]"
python -m pytest
```

On macOS or Linux, activate with `source .venv/bin/activate`.

## Registering permission

Add a row to `config/approved_sources.csv` only after receiving permission and saving its evidence. Keep the evidence reachable (for example, a written permission record) and record its reference in `permission_evidence`. Use an unambiguous source name. The columns are:

- `source_name`: exact creator/source label used by the checker.
- `platform`, `channel_url`: platform and source/channel URL.
- `permission_type`, `permission_evidence`: what grants permission and a verifiable evidence reference.
- `allowed_use`: include both `edit` and `repost` only when each is explicitly allowed.
- `attribution_required`: whether attribution is required.
- `approved`: set to `true` only after a person verifies the evidence and allowed uses.
- `notes`: restrictions or attribution wording.
- `expires_on`: optional expiry date in `YYYY-MM-DD` format.

A CSV entry is a record of the human verification; the code cannot independently verify that linked evidence is authentic or legally sufficient. Empty, ambiguous, expired, or incomplete entries are rejected.

## Calling the permission gate

From the repository root, after activating the virtual environment:

```powershell
python -c "from clip_factory.rights import authorize_video_file; authorize_video_file('inputs/example.mp4', 'Approved Creator', 'config/approved_sources.csv')"
```

Only add video-processing code that calls `authorize_video_file` before opening or transforming the footage.

## Future direction

After this foundation is reviewed, the next implementation step is a local-only workflow for creator-provided files, followed by transcription, moment selection, vertical rendering, and quality checks. Cloud scheduling, Drive integration, and platform publishing are separate future work and are not enabled here.
