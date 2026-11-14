"""Compat shim for torchaudio 2.11.0+cu126 + torchcodec with pyannote.audio 3.3.

torchaudio's cu126 build line (the last one shipping Volta/sm_70-friendly
binaries) delegates audio I/O to torchcodec and drops the legacy
`torchaudio.info`, `list_audio_backends`, `AudioMetaData` surface and the
`backend=` kwarg that pyannote.audio 3.x uses at import/call time.
Importing this module once before pyannote restores exactly that surface;
it is applied (not monkey-patched around) explicitly at the top of
server.py so the dependency is visible.
"""
import torchaudio as _ta

if not hasattr(_ta, "AudioMetaData"):
    from dataclasses import dataclass

    @dataclass
    class AudioMetaData:
        sample_rate: int = 0
        num_frames: int = 0
        num_channels: int = 0
        bits_per_sample: int = 16
        encoding: str = "PCM_S"

    _ta.AudioMetaData = AudioMetaData

_orig_load = _ta.load


def _load_compat(uri, *args, backend=None, **kw):
    return _orig_load(uri, *args, **kw)


def _info_compat(uri, *args, backend=None, **kw):
    wav, sr = _orig_load(uri)
    return _ta.AudioMetaData(sample_rate=int(sr), num_frames=int(wav.shape[-1]),
                             num_channels=int(wav.shape[0]))


_ta.load = _load_compat
_ta.info = _info_compat
if not hasattr(_ta, "list_audio_backends"):
    _ta.list_audio_backends = lambda: ["torchcodec"]

# Same story on the hub side: pyannote 3.3 calls hf_hub_download with the
# removed use_auth_token= kwarg. Translate it to token= (and let
# huggingface_hub read HF_TOKEN from the environment on its own).
import huggingface_hub as _hf

if not getattr(_hf.hf_hub_download, "_rem_compat", False):
    _orig_hf_download = _hf.hf_hub_download

    def _hf_download_compat(*args, use_auth_token=None, **kwargs):
        if use_auth_token and "token" not in kwargs:
            kwargs["token"] = use_auth_token
        return _orig_hf_download(*args, **kwargs)

    _hf_download_compat._rem_compat = True
    _hf.hf_hub_download = _hf_download_compat
    try:  # rebind names already imported elsewhere
        import huggingface_hub.file_download as _hfd
        _hfd.hf_hub_download = _hf_download_compat
    except Exception:
        pass
