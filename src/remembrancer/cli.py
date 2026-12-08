"""`rem` command line (Remembrancer).

Commands:
  rem run INPUT      transcript .txt OR audio file (m4a/mp3/wav/...) ->
                     memo docx + email; audio goes through the
                     remembrancer-asr service configured at asr.base_url
  rem status JOB     show a job's checkpoint artifacts
  rem llm-test       verify the configured OpenAI-compatible endpoint answers
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .config import load_config, stage_settings
from .llm import LLMClient


def cmd_mcp(args):
    from .mcp_memory import serve
    serve()
    return 0


def cmd_memory(args):
    cfg = load_config(getattr(args, "config", None))
    from . import memory
    if args.action == "index":
        print(json.dumps(memory.index(cfg), indent=1))
    elif args.action == "search":
        print(json.dumps(memory.search(cfg, args.arg, client=args.client),
                         indent=1))
    elif args.action == "ask":
        print(json.dumps(memory.ask(cfg, args.arg, client=args.client),
                         indent=1))
    elif args.action == "clients":
        print(json.dumps(memory.clients(cfg), indent=1))
    else:  # stats
        p = Path(os.path.expanduser((cfg.get("paths") or {}).get("memory_db")
                                    or "~/.remembrancer/memory.db"))
        print(p, p.stat().st_size if p.is_file() else "not built yet")
    return 0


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


def cmd_run(args) -> int:
    from .pipeline import Job, Pipeline, PipelineError

    cfg = load_config(args.config)
    if args.input == "-":
        transcript = sys.stdin.read()
    else:
        p = Path(args.input).expanduser()
        if not p.is_file():
            print(f"input not found: {p}", file=sys.stderr)
            return 2
        if p.suffix.lower() in {".m4a", ".mp3", ".wav", ".opus", ".ogg",
                                ".aac", ".webm", ".mp4", ".3gp"}:
            asr_cfg = cfg.get("asr") or {}
            base = asr_cfg.get("base_url")
            if not base:
                print("audio input needs asr.base_url in config "
                      "(remembrancer-asr service)", file=sys.stderr)
                return 2
            from .asr_client import transcribe

            print(f"transcribing {p.name} via {base} ...", file=sys.stderr)
            transcript, _segments = transcribe(
                p, base,
                diarize=bool(asr_cfg.get("diarize", True)),
                language=asr_cfg.get("language", "en"),
                # model+timeout parity with watcher (12-08): rem run was
                # silently defaulting to the GPU whisper model + 3600s
                model=str(asr_cfg.get("model") or "") or None,
                timeout=float(asr_cfg.get("timeout") or 10800),
                prompt=args.prompt or asr_cfg.get("hotwords") or None,
                api_key=(asr_cfg.get("api_key") or None),
                num_speakers=int(asr_cfg.get("num_speakers", 0) or 0),
            )
            print(f"transcript: {len(transcript)} chars", file=sys.stderr)
        else:
            transcript = p.read_text(encoding="utf-8", errors="replace")

    workdir = (cfg.get("paths") or {}).get("workdir") or "~/.remembrancer/jobs"
    job_id = args.job or (datetime.now().strftime("%Y%m%d-%H%M%S") + "-meeting")
    job = Job(workdir, job_id)
    pipe = Pipeline(cfg, status=lambda m: print(m, file=sys.stderr))
    try:
        result = pipe.run(
            transcript,
            job,
            today=args.today,
            from_stage=args.from_stage,
            to_stage=args.to_stage,
            dry_run=args.dry_run,
            email_to=args.to,
        )
    except PipelineError as e:
        print(f"pipeline error: {e}", file=sys.stderr)
        return 1
    for k, v in result.items():
        print(f"{k}: {v}")
    return 0


def cmd_status(args) -> int:
    from .pipeline import Job

    cfg = load_config(args.config)
    workdir = (cfg.get("paths") or {}).get("workdir") or "~/.remembrancer/jobs"
    job = Job(workdir, args.job)
    if not job.dir.is_dir():
        print(f"job dir not found: {job.dir}", file=sys.stderr)
        return 2
    print(f"job: {job.dir}")
    for name, fname in Job.ARTIFACTS.items():
        f = job.dir / fname
        if f.is_file():
            print(f"  [{name}] {f.name} ({f.stat().st_size} bytes)")
        else:
            print(f"  [{name}] -")
    return 0


def cmd_watch(args) -> int:
    from .watcher import Watcher, acquire_lock

    cfg = load_config(args.config)
    if args.status:
        w = Watcher(cfg)
        ledger = w.ledger
        by_status: dict = {}
        for path, e in ledger.items():
            by_status.setdefault(e.get("status", "?"), []).append((path, e))
        for st, rows in sorted(by_status.items()):
            print(f"{st}: {len(rows)}")
            if args.status == "verbose":
                for path, e in sorted(rows)[-20:]:
                    err = ("  err: " + str(e.get("error", ""))[:100]) if e.get("error") else ""
                    print(f"  {Path(path).name}  [{e.get('seen', e.get('mtime', ''))}]{err}")
        return 0

    if args.folder:
        cfg.setdefault("watch", {})["folder"] = args.folder
    if args.min_stable is not None:
        cfg.setdefault("watch", {})["stable_secs"] = args.min_stable
    if getattr(args, "enable", False):
        cfg.setdefault("watch", {})["active"] = True
    if getattr(args, "to", None):
        cfg.setdefault("watch", {})["email_to"] = args.to

    lock = acquire_lock(cfg)
    if lock is None:
        print("watch: another scan is running; skipping", file=sys.stderr)
        return 0
    w = Watcher(cfg, status=lambda m: print(m, file=sys.stderr))
    if args.baseline:
        n = w.baseline()
        print(f"baseline: {n} existing recordings marked as seen-without-processing")
        return 0
    if args.retry:
        import json
        print(json.dumps(w.retry(args.retry), indent=1))
        return 0
    if not w.folder.is_dir():
        print(f"watch folder missing: {w.folder}", file=sys.stderr)
        return 2
    summary = w.scan_once()
    import json
    reaped = w.reap_job_audio()
    if reaped:
        summary["job_audio_reaped"] = reaped
    print(json.dumps(summary, indent=1))
    return 0


def cmd_serve(args) -> int:
    import uvicorn

    from .server import create_app

    cfg = load_config(args.config)
    srv = cfg.get("server") or {}
    host = args.bind or str(srv.get("bind") or "127.0.0.1")
    port = int(args.port or srv.get("port") or 8401)
    uvicorn.run(create_app(cfg), host=host, port=port)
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

    p = sub.add_parser("run", help="transcript file -> memo docx + email")
    p.add_argument("input", help="transcript .txt path, or - for stdin")
    p.add_argument("--config")
    p.add_argument("--job", help="job id (default timestamped)")
    p.add_argument("--today", help="override meeting date (YYYY-MM-DD)")
    p.add_argument("--from-stage", default="clean",
                   choices=["clean", "extract", "draft", "deliver"],
                   help="resume from a stage, reusing earlier checkpoints")
    p.add_argument("--to-stage", default="deliver",
                   choices=["clean", "extract", "draft", "deliver"],
                   help="stop after this stage")
    p.add_argument("--dry-run", action="store_true",
                   help="build the docx but send no email")
    p.add_argument("--to", help="override recipients (comma-separated)")
    p.add_argument("--prompt", help="ASR hotword sentence for audio input "
                   "(names/roster/agenda; overrides asr.hotwords)")
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("memory", help="meeting memory: index/search/ask/"
                                      "clients/stats")
    p.add_argument("action", choices=["index", "search", "ask", "clients",
                                      "stats"])
    p.add_argument("arg", nargs="?", default="")
    p.add_argument("--client", default=None)
    p.add_argument("--config")
    p.set_defaults(fn=cmd_memory)

    p = sub.add_parser("mcp", help="run the read-only meeting-memory MCP "
                                   "server (stdio) for MCP clients")
    p.add_argument("--config")
    p.set_defaults(fn=cmd_mcp)

    p = sub.add_parser("status", help="show a job's checkpoint artifacts")
    p.add_argument("job")
    p.add_argument("--config")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("watch", help="process new recordings in the synced "
                       "watch folder (design for cron: one scan per run)")
    p.add_argument("--config")
    p.add_argument("--folder", help="override watch.folder")
    p.add_argument("--min-stable", type=float, default=None,
                   help="override watch.stable_secs")
    p.add_argument("--to", help="override recipients for this test run")
    p.add_argument("--retry", metavar="NAME", help="re-run failed entries matching NAME")
    p.add_argument("--baseline", action="store_true",
                   help="mark all existing stable recordings as seen, without "
                        "processing them (run once after importing a library)")
    p.add_argument("--enable", action="store_true",
                   help="process this run even when watch.active=false "
                        "(supervised one-off; does not change the config)")
    p.add_argument("--status", nargs="?", const="brief", choices=["brief", "verbose"],
                   help="show the watch ledger instead of scanning")
    p.set_defaults(fn=cmd_watch)

    p = sub.add_parser("serve", help="run the remembrancer-server HTTP API "
                       "(uploads + job status for the mobile app)")
    p.add_argument("--config")
    p.add_argument("--bind", help="host to bind (default server.bind; use "
                   "the Tailscale IP to reach it from phones)")
    p.add_argument("--port", type=int)
    p.set_defaults(fn=cmd_serve)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
