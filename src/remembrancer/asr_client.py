"""Client for the remembrancer-asr service.

OpenAI-compatible shape: base_url ends with /v1 and audio goes to
/v1/audio/transcriptions. Responses carry a speaker extension
(segments with word timestamps); the memo pipeline consumes the
`text` field - speaker-labelled transcript lines that stage 1 of the
pipeline maps onto roles.
"""
from __future__ import annotations

from pathlib import Path

import httpx


class TransientASRError(RuntimeError):
    """ASR declined for now (e.g. GPU busy/503) - safe to requeue, not a
    real failure; the watcher retries silently up to its attempt cap."""


def transcribe(
    audio_path: str | Path,
    base_url: str,
    *,
    diarize: bool = True,
    language: str = "en",
    prompt: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    num_speakers: int = 0,
    timeout: float = 3600.0,
) -> tuple[str, list[dict] | None]:
    """Transcribe a meeting recording. Returns (text, segments)."""
    url = base_url.rstrip("/") + "/audio/transcriptions"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    p = Path(audio_path).expanduser()
    with p.open("rb") as fh:
        resp = httpx.post(
            url,
            files={"file": (p.name, fh, "application/octet-stream")},
            data={
                "diarize": "true" if diarize else "false",
                "language": language,
                **({"prompt": prompt} if prompt else {}),
                **({"model": model} if model else {}),
                # 0 = service auto-count; 1 = single voice (service skips the
                # diarizer); 2+ = roster-constrained diarization.
                "num_speakers": str(int(num_speakers or 0)),
            },
            headers=headers,
            timeout=timeout,
        )
    if resp.status_code == 503:
        raise TransientASRError(f"asr busy (503): {resp.text[:200]}")
    if resp.status_code >= 400:
        raise RuntimeError(f"asr HTTP {resp.status_code}: {resp.text[:300]}")
    payload = resp.json()
    text = payload.get("text") or ""
    if not text.strip():
        raise RuntimeError("asr returned an empty transcript")
    return text, payload.get("segments")


def health(base_url: str, timeout: float = 5.0) -> dict:
    url = base_url.rstrip("/")
    if url.endswith("/v1"):
        url = url[: -len("/v1")]
    r = httpx.get(url.rstrip("/") + "/health", timeout=timeout)
    r.raise_for_status()
    return r.json()
