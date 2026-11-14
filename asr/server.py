"""remembrancer-asr: batch meeting transcription + speaker diarization.

A small FastAPI service for one machine you trust: audio in, diarized
transcript out. OpenAI-style endpoint shape (POST /v1/audio/transcriptions)
so any client can point at it, with a `segments`/speaker extension beyond
the OpenAI schema.

Design notes:
- Batch-oriented by intent: one 45-min meeting takes ~2-4 min on a Volta
  GPU; there is no streaming path (streaming upgrades belong in a
  WhisperLiveKit-shaped service later, not bolted on here).
- faster-whisper (CTranslate2) with word timestamps + Silero VAD, then
  pyannote diarization; each WORD is bound to the speaker with maximal
  time overlap, and consecutive same-speaker words are merged into
  utterances. Word-level binding beats segment-level: Whisper segments
  routinely straddle speaker changes.
- `initial_prompt` is Whisper's soft hotword channel; clients send a
  short roster/agenda sentence. Echo filtering of the prompt is the
  client's job (the memo pipeline has a deterministic respell layer).
- All model choices come from environment variables; nothing is hardcoded.

Environment:
  WHISPER_MODEL      HF repo id or local dir   (default Systran/faster-whisper-large-v3)
  COMPUTE_TYPE       int8_float16 | float16 | int8  (default int8_float16)
  DIARIZATION_MODEL  HF repo id                (default pyannote/speaker-diarization-community-1)
  HF_TOKEN           required for gated pyannote models
  ASR_DEVICE         cuda device index for both models (default 0)
                     (or set CUDA_VISIBLE_DEVICES externally)
  ASR_PORT           listen port (default 8100)
  ASR_WORKDIR        temp dir for audio conversion (default ~/.cache/remembrancer-asr)
"""
from __future__ import annotations

import os
import gc
import shutil
import subprocess
import tempfile
from pathlib import Path

# must precede any pyannote/torchaudio import (legacy API restoration)
try:
    import compat_torchaudio  # noqa: F401
except ModuleNotFoundError:  # packaged installs may not ship the shim dir
    pass

os.environ.setdefault("HF_HOME", str(Path.home() / ".cache" / "huggingface"))
if os.environ.get("ASR_DEVICE") is not None and "CUDA_VISIBLE_DEVICES" not in os.environ:
    os.environ["CUDA_VISIBLE_DEVICES"] = os.environ["ASR_DEVICE"]

import torch  # noqa: E402
import uvicorn  # noqa: E402
from fastapi import FastAPI, File, Form, HTTPException, UploadFile  # noqa: E402
from faster_whisper import WhisperModel  # noqa: E402

MODEL_ID = os.environ.get("WHISPER_MODEL", "Systran/faster-whisper-large-v3")
COMPUTE_TYPE = os.environ.get("COMPUTE_TYPE", "int8_float16")
DIAR_ID = os.environ.get("DIARIZATION_MODEL", "pyannote/speaker-diarization-community-1")
WORKDIR = Path(os.environ.get("ASR_WORKDIR", str(Path.home() / ".cache" / "remembrancer-asr")))
WORKDIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="remembrancer-asr", version="0.1.0")

_state: dict = {"whisper": None, "diar": None, "diar_error": None}


def _load() -> None:
    if _state["whisper"] is None:
        _state["whisper"] = WhisperModel(MODEL_ID, device="cuda", compute_type=COMPUTE_TYPE)
    if _state["diar"] is None and _state["diar_error"] is None:
        try:
            from pyannote.audio import Pipeline

            # pyannote 3.3.x: huggingface_hub picks the token up from the
            # HF_TOKEN env var; older signatures want use_auth_token=.
            try:
                p = Pipeline.from_pretrained(DIAR_ID)
            except TypeError:
                p = Pipeline.from_pretrained(
                    DIAR_ID, use_auth_token=os.environ.get("HF_TOKEN") or None)
            if p is None:
                raise RuntimeError(
                    "pipeline could not be loaded (gated model? set HF_TOKEN)")
            _state["diar"] = p.to(torch.device("cuda"))
        except Exception as e:  # diarization degrades, transcription must not
            _state["diar_error"] = str(e)


@app.on_event("startup")
def startup() -> None:
    _load()


@app.get("/health")
def health() -> dict:
    return {
        "status": "ready" if _state["whisper"] is not None else "loading",
        "whisper": MODEL_ID,
        "compute_type": COMPUTE_TYPE,
        "diarization": DIAR_ID if _state["diar"] is not None
        else f"unavailable: {_state['diar_error']}",
    }


def _free_gpu() -> None:
    """Whisper (CTranslate2) and pyannote share one card's free headroom;
    return transient activations between phases so repeated requests do not
    ratchet into OOM."""
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _to_wav(src: Path) -> Path:
    """Normalize any input (m4a/webm/mp3/wav) to 16 kHz mono PCM."""
    dst = src.with_suffix(".r16.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-i", str(src), "-ar", "16000", "-ac", "1", str(dst)],
        check=True, capture_output=True)
    return dst


def _diarize(wav: Path):
    out = _state["diar"](str(wav))
    # pyannote 4 returns a DiarizeOutput wrapper; 3.x returned the
    # Annotation directly. Normalize to something with .itertracks().
    if hasattr(out, "itertracks"):
        return out
    for attr in ("annotation", "speaker_diarization", "exclusive_speaker_diarization"):
        inner = getattr(out, attr, None)
        if inner is not None and hasattr(inner, "itertracks"):
            return inner
    raise RuntimeError(f"unexpected diarization output type: {type(out)!r}")


def _speaker_for(span, diar) -> str:
    """Speaker whose overlap with the word span is greatest."""
    best, best_ov = "SPEAKER_??", 0.0
    for seg, _s, lab in diar.itertracks(yield_label=True):
        ov = min(seg.end, span[1]) - max(seg.start, span[0])
        if ov > best_ov:
            best, best_ov = str(lab), ov
    return best


def _merge(words: list[dict], gap: float = 1.5, max_dur: float = 30.0) -> list[dict]:
    """Group timestamped words into per-speaker utterances."""
    out: list[dict] = []
    for w in words:
        if (out and out[-1]["speaker"] == w["speaker"]
                and w["start"] - out[-1]["words"][-1]["end"] <= gap
                and w["end"] - out[-1]["start"] <= max_dur):
            out[-1]["words"].append(w)
        else:
            out.append({"speaker": w["speaker"], "start": w["start"],
                        "end": w["end"], "words": [w]})
    for u in out:
        u["text"] = "".join(x["text"] for x in u["words"]).strip()
        u["end"] = u["words"][-1]["end"]
    return out


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    diarize: bool = Form(True),
    language: str = Form("en"),
    prompt: str = Form(""),
):
    _load()
    if _state["whisper"] is None:
        raise HTTPException(503, "model not loaded")
    with tempfile.TemporaryDirectory(dir=WORKDIR) as td:
        src = Path(td) / ("in" + Path(file.filename or ".wav").suffix)
        src.write_bytes(await file.read())
        wav = _to_wav(src)

        seg_iter, _info = _state["whisper"].transcribe(
            str(wav),
            language=language or None,
            beam_size=5,
            vad_filter=True,
            word_timestamps=True,
            condition_on_previous_text=False,
            initial_prompt=prompt or None,
        )
        words: list[dict] = []
        for s in seg_iter:
            for w in (s.words or []):
                words.append({"start": w.start, "end": w.end, "text": w.word})
        if not words:
            raise HTTPException(422, "empty transcript (silent input?)")
        _free_gpu()  # hand headroom from whisper to the diarizer

        diar = _diarize(wav) if (diarize and _state["diar"] is not None) else None
        _free_gpu()  # diarization activations done; annotation is tiny
        if diar is not None:
            for w in words:
                w["speaker"] = _speaker_for((w["start"], w["end"]), diar)
        else:
            for w in words:
                w["speaker"] = "SPEAKER_00"

        utts = _merge(words)

    lines = "\n".join(f"{u['speaker']}: {u['text']}" for u in utts)
    return {
        "text": lines,
        "segments": [
            {"start": round(u["start"], 2), "end": round(u["end"], 2),
             "speaker": u["speaker"], "text": u["text"],
             "words": [{"start": round(x["start"], 2), "end": round(x["end"], 2),
                        "word": x["text"]} for x in u["words"]]}
            for u in utts
        ],
        "diarized": diar is not None,
    }


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("ASR_PORT", "8100")))
