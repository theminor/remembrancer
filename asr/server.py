"""remembrancer-asr: batch meeting transcription + speaker diarization.

A small FastAPI service for one machine you trust: audio in, diarized
transcript out. OpenAI-style endpoint shape (POST /v1/audio/transcriptions)
so any client can point at it, with a `segments`/speaker extension beyond
the OpenAI schema.

Design notes:
- Batch-oriented by intent: one 45-min meeting takes ~2-4 min on a Volta
  GPU; there is no streaming path (streaming upgrades belong in a
  WhisperLiveKit-shaped service later, not bolted on here).
- Worker mode (default, ASR_WORKERS=1): transcription and diarization run
  as sequential SUBPROCESSES, one model resident at a time. When the ASR
  must share a GPU with an LLM server, peak usage is max(whisper, pyannote)
  plus activations, never the sum - process exit returns every byte of
  VRAM. In-process mode (ASR_WORKERS=0) keeps both models hot for
  machines with a card to spare (with inter-phase cache release).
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
  DIAR_DEVICE        device for the pyannote diarizer: cuda | cpu
                     (default cuda; "cpu" runs diarization with zero VRAM,
                     slower but immune to a saturated GPU)
  ASR_PORT           listen port (default 8100)
  ASR_WORKDIR        temp dir for audio conversion (default ~/.cache/remembrancer-asr)
  ASR_WORKERS        "1" (default) sequential subprocesses; "0" resident models
"""
from __future__ import annotations

import gc
import json
import os
import re
import subprocess
import sys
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

MODEL_ID = os.environ.get("WHISPER_MODEL", "Systran/faster-whisper-large-v3")
# per-request model selection: alias -> CT2 repo. The alias arrives in the
# OpenAI-style `model` form field; empty/default keeps WHISPER_MODEL's value.
# A raw "org/repo" id also passes through (verified at load time).
MODEL_ALIASES = {
    "whisper-large-v3": "Systran/faster-whisper-large-v3",
    "large-v3": "Systran/faster-whisper-large-v3",
    "whisper-large-v3-turbo": "dropbox-dash/faster-whisper-large-v3-turbo",
    "large-v3-turbo": "dropbox-dash/faster-whisper-large-v3-turbo",
    "whisper-medium": "Systran/faster-whisper-medium",
    "medium": "Systran/faster-whisper-medium",
    # parakeet resolves to a marker id, not an HF repo: the worker routes
    # on the "parakeet" prefix and uses transcribe.cpp + local GGUF paths.
    # ultra = Moondream post-train of v3 with built-in VAD segmentation
    # (fixes v3's long-form drift/hallucination; CC BY 4.0; lower WER).
    "parakeet": "parakeet-ultra",
    "parakeet-ultra": "parakeet-ultra",
    "parakeet-tdt-0.6b-v3": "parakeet-tdt-0.6b-v3",
}


def _resolve_model(req: str) -> str:
    if not req or req in ("default", "whisper"):
        return MODEL_ID
    if req in MODEL_ALIASES:
        return MODEL_ALIASES[req]
    if re.fullmatch(r"[\w.-]+/[\w.-]+", req):   # explicit HF repo id
        return req
    raise HTTPException(400, f"unknown model '{req}'; "
                             f"choose {sorted(set(MODEL_ALIASES))} or an org/repo id")
COMPUTE_TYPE = os.environ.get("COMPUTE_TYPE", "int8_float16")
DIAR_ID = os.environ.get("DIARIZATION_MODEL", "pyannote/speaker-diarization-community-1")
# DIAR_BACKEND=sherpa switches speaker labeling to the open ONNX stack
# (pyannote-segmentation-3.0 + NeMo TitaNet embeddings, CPU, no HF token).
# Default stays pyannote-community/GPU until the bake-off is signed off.
DIAR_BACKEND = os.environ.get("DIAR_BACKEND", "pyannote")
DIAR_SEG = os.environ.get("DIAR_SEG_MODEL",
    str(Path.home() / "models/diar/sherpa-onnx-pyannote-segmentation-3-0/model.onnx"))
DIAR_EMB = os.environ.get("DIAR_EMB_MODEL",
    str(Path.home() / "models/diar/nemo_en_titanet_large.onnx"))
DIAR_CLUSTER_TH = float(os.environ.get("DIAR_CLUSTER_THRESHOLD", "0.5"))
WORKDIR = Path(os.environ.get("ASR_WORKDIR", str(Path.home() / ".cache" / "remembrancer-asr")))
USE_WORKERS = os.environ.get("ASR_WORKERS", "1") != "0"

WORKDIR.mkdir(parents=True, exist_ok=True)

# models stay lazy: heavy imports happen inside the loader so the HTTP
# process itself can run GPU-free in worker mode
_residents: dict = {}


def _free_gpu() -> None:
    """In-process mode: whisper (CTranslate2) and pyannote share one card's
    headroom; return transient activations between phases so repeated
    requests do not ratchet into OOM."""
    gc.collect()
    import torch

    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _whisper_words(wav: Path, language: str, prompt: str) -> list[dict]:
    from faster_whisper import WhisperModel

    model = _residents.get("whisper")
    if model is None:
        model = WhisperModel(MODEL_ID, device="cuda", compute_type=COMPUTE_TYPE)
        _residents["whisper"] = model
    seg_iter, _info = model.transcribe(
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
    return words


def _parakeet_words(wav: Path, language: str, prompt: str) -> list[dict]:
    """Parakeet TDT 0.6B v3 via transcribe.cpp. Runs on CPU by default:
    ~7-10x realtime on the Xeon and ZERO VRAM, so it can't collide with
    the GPU tenants. Hotwords map to --vocabulary-file (priority terms)."""
    cli = Path(os.environ.get(
        "PARAKEET_CLI", str(Path.home() / "transcribe.cpp/build/bin/transcribe-cli")))
    marker = os.environ.get("PARAKEET_MARKER", "parakeet-ultra")
    model_dir = Path(os.environ.get("PARAKEET_MODEL_DIR",
                                    str(Path.home() / "models/parakeet")))
    fname = ("parakeet-ultra-Q8_0.gguf" if marker == "parakeet-ultra"
             else "parakeet-tdt-0.6b-v3-Q8_0.gguf")
    model = os.environ.get("PARAKEET_MODEL", str(model_dir / fname))
    if not cli.exists():
        raise RuntimeError(f"parakeet cli missing: {cli}")
    cmd = [str(cli), "-m", model,
           "--backend", os.environ.get("PARAKEET_BACKEND", "cpu"),
           "--timestamps", "word", "-q"]
    if language and language not in ("auto", ""):
        cmd += ["-l", language]
    terms = [t.strip() for t in re.split(r"[,;]", prompt or "") if t.strip()]
    if terms:
        vf = wav.with_suffix(".voc.txt")
        vf.write_text("\n".join(terms) + "\n")
        cmd += ["--vocabulary-file", str(vf)]
    cmd.append(str(wav))
    r = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write((r.stderr or "")[-4000:])
        raise RuntimeError("parakeet rc=" + str(r.returncode))
    words: list[dict] = []
    for line in r.stdout.splitlines():
        m = re.match(r"\s*\[\s*([\d.]+)\s*->\s*([\d.]+)\]\s+(.*)", line)
        if not m:
            continue
        t0, t1, chunk = float(m[1]), float(m[2]), m[3].strip()
        toks = chunk.split()
        if not toks:
            continue
        span = (t1 - t0) / len(toks)
        for i, tok in enumerate(toks):
            # one timestamp line per word in practice; equal-split guards
            # the multi-token case so speaker binding keeps monotonic times
            # leading-space matches faster-whisper's word convention (the
            # segment builder concatenates `text` verbatim)
            words.append({"start": round(t0 + i * span, 3),
                          "end": round(t0 + (i + 1) * span, 3),
                          "text": (" " if words else "") + tok})
    if not words:
        raise RuntimeError("parakeet produced no timed words")
    return words


def _sherpa_diar_turns(wav: Path, num_speakers: int | None) -> list[list]:
    """EXPERIMENTAL (12-08 bake-off: FAILED, not the default). Open ONNX
    stack: segmentation (pyannote-3.0 ONNX) + TitaNet-large embeddings +
    fast clustering, CPU, zero VRAM, no HF token. VERDICT: fine on a clean
    2-party tape (344/344 label parity with prod) but catastrophic on the
    hard bilingual 3-speaker McCullough tape - auto mode fragmented speech
    into 102..15 'speakers' across thresholds 0.6/0.8/0.9 (speech minutes
    constant ~41.8: not audio loss, clustering failure). Production stays
    pyannote-community (DIAR_BACKEND unset). Keep for reference/research;
    do NOT enable as default without new evidence."""
    import array
    import wave
    import sherpa_onnx  # pyright: ignore[reportMissingImports] (rig-only venv)

    with wave.open(str(wav), "rb") as w:
        assert w.getnchannels() == 1 and w.getframerate() == 16000
        a = array.array("h")
        a.frombytes(w.readframes(w.getnframes()))
    audio = [s / 32768.0 for s in a]
    cfg = sherpa_onnx.OfflineSpeakerDiarizationConfig(
        segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
            pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                model=DIAR_SEG)),
        embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=DIAR_EMB),
        clustering=sherpa_onnx.FastClusteringConfig(
            num_clusters=int(num_speakers) if num_speakers else -1,
            threshold=DIAR_CLUSTER_TH),
        min_duration_on=0.3, min_duration_off=0.5)
    sd = _residents.get("sherpa-diar")
    if sd is None:
        sd = sherpa_onnx.OfflineSpeakerDiarization(cfg)
        _residents["sherpa-diar"] = sd
    res = sd.process(audio).sort_by_start_time()
    return [[round(r.start, 3), round(r.end, 3), f"SPEAKER_{int(r.speaker):02d}"]
            for r in res]


def _diar_turns(wav: Path, num_speakers: int | None) -> list[list]:
    if DIAR_BACKEND == "sherpa":
        return _sherpa_diar_turns(wav, num_speakers)
    import torch
    from pyannote.audio import Pipeline

    pipe = _residents.get("diar")
    if pipe is None:
        # pyannote 4.x reads HF_TOKEN from the environment; older
        # signatures want use_auth_token=
        try:
            pipe = Pipeline.from_pretrained(DIAR_ID)
        except TypeError:
            pipe = Pipeline.from_pretrained(
                DIAR_ID, use_auth_token=os.environ.get("HF_TOKEN") or None)
        if pipe is None:
            raise RuntimeError("pipeline could not be loaded (gated model? set HF_TOKEN)")
        pipe = pipe.to(torch.device(os.environ.get("DIAR_DEVICE", "cuda")))
        _residents["diar"] = pipe
    out = pipe(str(wav), num_speakers=num_speakers) if num_speakers else pipe(str(wav))
    ann = out
    if not hasattr(ann, "itertracks"):  # pyannote 4 DiarizeOutput wrapper
        ann = None
        for attr in ("speaker_diarization", "annotation",
                     "exclusive_speaker_diarization"):
            cand = getattr(out, attr, None)
            if cand is not None and hasattr(cand, "itertracks"):
                ann = cand
                break
        if ann is None:
            raise RuntimeError(f"unexpected diarization output type: {type(out)!r}")
    return [[seg.start, seg.end, str(lab)]
            for seg, _s, lab in ann.itertracks(yield_label=True)]


def _run_worker(kind: str, wav: Path, out_path: Path,
                language: str = "en", prompt: str = "",
                num_speakers: str = "", model: str = "") -> None:
    """Sequential GPU phase in a child process: VRAM fully returns on exit."""
    cmd = [sys.executable, str(Path(__file__).resolve()), "--worker", kind,
           "--in", str(wav), "--out", str(out_path)]
    if kind in ("whisper", "parakeet"):
        cmd += ["--language", language, "--prompt", prompt]
    if kind == "diar" and num_speakers:
        cmd += ["--num-speakers", num_speakers]
    env = os.environ
    if kind == "whisper" and model:
        env = {**os.environ, "WHISPER_MODEL": model}
    if kind == "parakeet" and model:
        env = {**os.environ, "PARAKEET_MARKER": model}
    # wall-clock cap: a wedged worker (or pathological audio) must NOT hold
    # a service thread forever (12-08: hour-long scan suspected wedged).
    # Generous: 4h of audio on CPU ultra peaks near 45 min.
    worker_timeout = float(os.environ.get("ASR_WORKER_TIMEOUT_S", "14400"))
    res = subprocess.run(cmd, check=False, env=env,
                         capture_output=True, text=True,
                         timeout=worker_timeout)
    if res.returncode != 0:
        err = res.stderr or ""
        sys.stderr.write(err[-4000:])           # keep the journal tail
        low = err.lower()
        if "out of memory" in low or "cuda error" in low:
            raise HTTPException(503, "ASR GPU busy: insufficient VRAM right "
                                     "now; retry shortly")
        tail = err.strip().splitlines()[-1][:300] if err.strip() else "see log"
        raise HTTPException(500, f"asr worker '{kind}' rc={res.returncode}: {tail}")


def _to_wav(src: Path) -> Path:
    """Normalize any input (m4a/webm/mp3/wav) to 16 kHz mono PCM."""
    dst = src.with_suffix(".r16.wav")
    subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
         "-i", str(src), "-ar", "16000", "-ac", "1", str(dst)],
        check=True, capture_output=True)
    return dst


def _speaker_for(span, turns, prev: str | None) -> str:
    """Speaker whose overlap with the word span is greatest; words falling
    in gaps between turns inherit the previous speaker (diarization turns
    leave silence unlabelled, words should not become '??')."""
    best, best_ov = None, 0.0
    for start, end, lab in turns:
        ov = min(end, span[1]) - max(start, span[0])
        if ov > best_ov:
            best, best_ov = lab, ov
    if best is not None:
        return best
    if prev is not None:
        return prev
    # before the first turn: nearest turn by time distance
    nearest = min(turns, key=lambda t: min(abs(span[0] - t[1]), abs(span[1] - t[0])))
    return nearest[2]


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


# ---------------------------------------------------------------------------
# HTTP surface
# ---------------------------------------------------------------------------

import anyio  # noqa: E402
from fastapi import FastAPI, File, Form, HTTPException, UploadFile  # noqa: E402

app = FastAPI(title="remembrancer-asr", version="0.2.0")


@app.get("/health")
def health() -> dict:
    return {
        "status": "ready",
        "whisper": MODEL_ID,
        "models": sorted(MODEL_ALIASES),
        "compute_type": COMPUTE_TYPE,
        "diarization": DIAR_ID,
        "mode": "workers" if USE_WORKERS else "resident",
    }


@app.get("/v1/models")
def models() -> dict:
    # user-facing canonical choices only (aliases above also resolve)
    data = [{"id": m, "object": "model"} for m in
            ("default", "parakeet-ultra", "parakeet-tdt-0.6b-v3",
             "whisper-large-v3", "whisper-large-v3-turbo", "whisper-medium")]
    return {"object": "list", "data": data}


@app.post("/v1/audio/transcriptions")
async def transcribe(
    file: UploadFile = File(...),
    diarize: bool = Form(True),
    language: str = Form("en"),
    prompt: str = Form(""),
    num_speakers: int = Form(0),
    model: str = Form(""),
):
    resolved = _resolve_model(model)
    if not USE_WORKERS and resolved != MODEL_ID:
        raise HTTPException(422, "resident mode serves one model "
                                 "(WHISPER_MODEL); run with ASR_WORKERS=1 "
                                 "for per-request selection")
    with tempfile.TemporaryDirectory(dir=WORKDIR) as td:
        root = Path(td)
        suffix = Path(file.filename or ".wav").suffix or ".bin"
        src = root / ("in" + suffix)
        src.write_bytes(await file.read())
        wav = await anyio.to_thread.run_sync(_to_wav, src)

        # phase 1: transcription (GPU worker owns the card alone)
        words_path = root / "words.json"
        if USE_WORKERS:
            wkind = "parakeet" if resolved.startswith("parakeet") else "whisper"
            await anyio.to_thread.run_sync(
                lambda: _run_worker(wkind, wav, words_path, language,
                                    prompt, model=resolved))
            words = json.loads(words_path.read_text())
        else:
            words = _whisper_words(wav, language, prompt)
            _free_gpu()
        if not words:
            raise HTTPException(422, "empty transcript (silent input?)")

        # phase 2: diarization (fresh card, whisper VRAM fully returned).
        # num_speakers semantics: 0 = pyannote auto-count (can under-detect on
        # few-turn clips); 1 = caller asserts a single voice -> skip the model
        # entirely (every word lands SPEAKER_00); 2..N = roster-constrained.
        turns, diar_error = None, None
        if diarize and num_speakers != 1:
            try:
                turns_path = root / "turns.json"
                if USE_WORKERS:
                    await anyio.to_thread.run_sync(
                        lambda: _run_worker("diar", wav, turns_path,
                                            num_speakers=str(num_speakers or "")))
                    turns = json.loads(turns_path.read_text())
                else:
                    turns = _diar_turns(wav, num_speakers or None)
                    _free_gpu()
            except Exception as e:
                # diarization degrades to one speaker; transcription must not
                turns, diar_error = None, str(e)[:200]

        if turns:
            prev = None
            for w in words:
                w["speaker"] = prev = _speaker_for((w["start"], w["end"]), turns, prev)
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
        "diarized": bool(turns),
        "diarization_error": diar_error,
    }


# ---------------------------------------------------------------------------
# worker entry (child processes; one GPU model each, exit frees VRAM)
# ---------------------------------------------------------------------------

def _worker_main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--worker", required=True,
                    choices=["whisper", "diar", "parakeet"])
    ap.add_argument("--in", dest="infile", required=True)
    ap.add_argument("--out", dest="outfile", required=True)
    ap.add_argument("--language", default="en")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--num-speakers", default="")
    a = ap.parse_args(argv)

    wav = Path(a.infile)
    if a.worker == "parakeet":
        data = _parakeet_words(wav, a.language, a.prompt)
    elif a.worker == "whisper":
        data = _whisper_words(wav, a.language, a.prompt)
    else:
        n = int(a.num_speakers) if a.num_speakers.strip() else None
        data = _diar_turns(wav, n)
    Path(a.outfile).write_text(json.dumps(data))
    return 0


if __name__ == "__main__":
    if "--worker" in sys.argv:
        raise SystemExit(_worker_main(sys.argv[1:]))
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("ASR_PORT", "8100")))
