# remembrancer-asr

Self-hosted batch transcription + speaker diarization for meeting audio.
One FastAPI service, two models, no cloud:

- **faster-whisper** (CTranslate2) with word timestamps and Silero VAD
- **pyannote** diarization (community pipeline; gated on Hugging Face -
  accept the model terms with your own token)

Audio in (`m4a`, `webm`, `mp3`, `wav`), diarized transcript out:

```
POST /v1/audio/transcriptions   multipart: file=<audio>
  form: diarize=true|false, language=en, prompt="<hotwords/agenda sentence>"
  -> { "text": "SPEAKER_00: ...", "segments": [ {start,end,speaker,text,words} ] }
GET  /health
```

## Install (Linux, NVIDIA GPU)

```bash
python3.12 -m venv .venv
.venv/bin/pip install "torch==2.14.1" --index-url https://download.pytorch.org/whl/cu126
.venv/bin/pip install "ctranslate2>=4.5,<5" faster-whisper "pyannote.audio==3.3.2" \
    fastapi "uvicorn[standard]" python-multipart soundfile huggingface_hub
.venv/bin/pip install "torchcodec==0.17.0+cu126" --index-url https://download.pytorch.org/whl/cu126
```

> Volta (V100) note: pin torch to the last cu126 wheel line (`==2.14.1`);
> newer CUDA wheels drop `sm_70` kernels and fail at inference time with
> "no kernel image is available". The cu126 torchaudio (2.11.0) dropped
> the legacy `info`/`AudioMetaData`/`backend=` surface pyannote 3.3
> needs - `compat_torchaudio.py` restores it; server.py imports it for
> you. Let pip's resolver keep pyannote off the newest torchaudio:
> plain `pip install pyannote.audio` pulls a CUDA-13 torchaudio that
> cannot load beside cu126 torch.

`env` file (referenced by the systemd unit):

```
HF_TOKEN=hf_xxx              # only needed for gated pyannote models
WHISPER_MODEL=Systran/faster-whisper-large-v3
COMPUTE_TYPE=int8_float16    # fits beside an LLM server on a 32 GiB card
CUDA_VISIBLE_DEVICES=0
ASR_PORT=8100
```

Then `python server.py` (first start downloads weights) or install
`remembrancer-asr.service` (user unit; edit `%USER%`).

## VRAM budget

`int8_float16` large-v3 peaks ~2.5-3.2 GiB plus ~0.6 GiB for diarization
while it runs - plan against `nvidia-smi` free space on the chosen card.
`float16` (full precision) roughly doubles it; use it when a card is free.

## Why batch, not streaming

The pipeline's product is the post-meeting memo; word-level speaker
binding (every Whisper word assigned to the diarization turn with maximal
overlap, then merged) benefits from having the whole file and the whole
diarization at once. Streaming is a separate architecture (see
WhisperLiveKit) and can be adopted later without changing this API.
