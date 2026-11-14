"""Config loading for the memo pipeline.

YAML file (~/.remembrancer/config.yaml or $REMEMBRANCER_CONFIG). Secret values use
${ENV_VAR} expansion so API keys never live in the file (and therefore
never in git). `stage_settings` merges the default provider with any
per-stage provider and stage overrides, which is what keeps engines
swappable: changing inference servers or models is a config edit, never
a code change.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_ENV_RE = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-([^}]*))?\}")

# keys a stage override may set on a provider connection
_STAGE_KEYS = (
    "base_url",
    "api_key",
    "model",
    "temperature",
    "thinking",
    "timeout",
)


def _expand(value):
    if isinstance(value, str):
        def sub(m):
            name, default = m.group(1), m.group(2)
            v = os.environ.get(name)
            if v is None:
                if default is None:
                    raise KeyError(
                        "config references ${" + name + "} but the environment "
                        "variable is not set (give it a default like ${" + name + ":-})"
                    )
                return default
            return v

        return _ENV_RE.sub(sub, value)
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand(v) for v in value]
    return value


def _load_envfile():
    """Source ~/.remembrancer/env (KEY=VALUE lines, optional 'export ' prefix,
    '#' comments) into os.environ via setdefault, so a plain `rem run` works
    without shell exports. Keep that file chmod 600."""
    p = Path.home() / ".remembrancer" / "env"
    if not p.is_file():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        k, sep, v = line.partition("=")
        k = k.strip()
        if k and sep:
            os.environ.setdefault(k, v.strip().strip('"').strip("'"))


def load_config(path: str | os.PathLike | None = None) -> dict:
    import yaml

    _load_envfile()

    p = Path(
        path
        or os.environ.get(
            "REMEMBRANCER_CONFIG", str(Path.home() / ".remembrancer" / "config.yaml")
        )
    )
    if not p.is_file():
        raise FileNotFoundError(
            f"remembrancer config not found at {p}; copy "
            f"config/remembrancer.example.yaml to ~/.remembrancer/config.yaml "
            f"(or set $REMEMBRANCER_CONFIG)"
        )
    raw = yaml.safe_load(p.read_text()) or {}
    return _expand(raw)


def stage_settings(cfg: dict, stage: str | None = None) -> dict:
    """Resolve the effective provider connection for a pipeline stage.

    Precedence (low -> high): providers.default < providers.<stage> <
    stages.<stage>. Unknown stage names fall back to the default provider.
    """
    prov = dict((cfg.get("providers") or {}).get("default") or {})
    if stage:
        prov.update(
            {
                k: v
                for k, v in ((cfg.get("providers") or {}).get(stage) or {}).items()
                if v is not None
            }
        )
        over = (cfg.get("stages") or {}).get(stage) or {}
        prov.update({k: v for k, v in over.items() if k in _STAGE_KEYS})
    if "base_url" not in prov:
        raise KeyError("config missing providers.default.base_url")
    return prov
