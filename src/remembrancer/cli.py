"""`rem` command line (Remembrancer).

Implemented in this commit (Phase 0 foundation):
  rem llm-test     verify the configured OpenAI-compatible endpoint answers

Subsequent Phase 0 commits add (ported from the production predecessor):
  rem clean | extract | draft | run   (passes 1-3 + deterministic delivery)
"""
from __future__ import annotations

import argparse
import sys

from . import __version__
from .config import load_config, stage_settings
from .llm import LLMClient


def cmd_llm_test(args) -> int:
    cfg = load_config(args.config)
    prov = stage_settings(cfg, args.stage)
    client = LLMClient(prov)
    out = client.chat(
        [
            {"role": "system", "content": "You are a terse test assistant."},
            {"role": "user", "content": "Reply with exactly the two words: ENDPOINT OK"},
        ]
    )
    print(
        f"endpoint OK  base_url={prov['base_url']}  model={prov.get('model')}  "
        f"reply={out.strip()[:80]!r}"
    )
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="rem",
        description="Remembrancer: legal meeting-memo pipeline (transcript or audio in, quote-verified memo out)",
    )
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("llm-test", help="ping the configured LLM endpoint")
    p.add_argument("--config", help="path to config yaml (default ~/.remembrancer/config.yaml)")
    p.add_argument("--stage", default=None, help="stage name for provider override")
    p.set_defaults(fn=cmd_llm_test)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
