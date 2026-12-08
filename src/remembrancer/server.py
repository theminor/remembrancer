"""remembrancer-server: HTTP API for capture clients (Android app, web page).

Thin, stateless-ish front over the existing pipeline: uploads land in the
watch folder with a sidecar ``<audio>.meta.json`` that carries the manifest
(job id, client, hotwords, recipients, markers); the proven watcher cron
does the actual processing unchanged. Statuses are DERIVED, never tracked -
from the job dir's checkpoint artifacts and the watch ledger - so there is
no state for the API to corrupt.

Endpoints (bind to the Tailscale interface; the tailnet is the auth):

  GET  /health
  POST /api/upload            multipart: segments=<file>[s], manifest=<json>
        manifest: {recorded_at: epoch, client?: str, hotwords?: str,
                   email_to?: "a@b,c@d", auto_send?: bool, grace_s?: int,
                   markers?: [sec...], title?: str}
        -> {job_id}   (client may poll /api/jobs/<job_id>)
  GET  /api/jobs[?limit=N]    newest-first status list
  GET  /api/jobs/{job_id}     one job, full stage timeline
  GET  /api/jobs/{job_id}/docx    the delivered memo
  GET  /api/jobs/{job_id}/transcript
  POST /api/jobs/{job_id}/rerun   re-queue the source audio as a fresh job

Stage names surface as: queued -> transcribing -> cleaning -> extracting
-> drafting -> delivering -> sent | failed.

Config (config.yaml):
  server: {bind: "100.x.y.z", port: 8401}
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from .config import load_config
from .watcher import Watcher, _slug

STAGES = [
    ("0_input.txt", "transcribing"),   # written when the run begins post-ASR
    ("1_cleaned.txt", "cleaning"),
    ("2_facts.json", "extracting"),
    ("3_memo.md", "drafting"),
    ("4_result.txt", "delivering"),
]

# What GET/POST /api/settings may read/write. Deliberately narrow: the config
# file also holds SMTP + API-key material that must never cross this endpoint.
# Full dotted paths -> validator kind; ints carry (min, max); "nonempty_str"
# rejects blanks (model ids); "emails" is a list of address strings.
SETTINGS_SPEC = {
    "delivery.email_to":          "emails",
    "delivery.include_transcript": "bool",
    "delivery.failure_email_to":  "emails_opt",
    "delivery.sender_name":       "str",
    "watch.delete_after_process": "bool",
    "watch.hotwords":             "str",
    "asr.diarize":                "bool",
    "asr.num_speakers":           (int, 0, 12),
    "asr.model":                  "nonempty_str",
    "providers.default.model":    "nonempty_str",
    "paths.audio_retention_days": (int, 0, 365),
}


def _dig(cfg2: dict, dotted: str):
    node = cfg2
    for part in dotted.split(".")[:-1]:
        node = node.get(part) or {}
    return (node.get(dotted.split(".")[-1])
            if isinstance(node, dict) else None)


def _put(cfg2: dict, dotted: str, val) -> None:
    parts = dotted.split(".")
    node = cfg2
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = val


def _settings_view(cfg2: dict) -> dict:
    out: dict = {}
    for dotted in SETTINGS_SPEC:
        parts = dotted.split(".")
        node = out
        for part in parts[:-2]:
            node = node.setdefault(part, {})
        node.setdefault(parts[-2], {})[parts[-1]] = _dig(cfg2, dotted)
    return out


def _coerce(val, rule):
    """Validate + normalize one setting against its rule."""
    import re as _re

    if rule == "bool":
        if not isinstance(val, bool):
            raise HTTPException(422, "expected true/false")
        return val
    if rule == "str":
        if not isinstance(val, str):
            raise HTTPException(422, "expected a string")
        return val.strip()
    if rule == "nonempty_str":
        if not isinstance(val, str) or not val.strip():
            raise HTTPException(422, "expected a non-empty string")
        return val.strip()
    if rule in ("emails", "emails_opt"):
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise HTTPException(422, "expected a list of addresses")
        v = [x.strip() for x in val if x.strip()]
        bad = [x for x in v
               if not _re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", x)]
        if bad:
            raise HTTPException(422, f"invalid addresses: {bad}")
        if not v and rule == "emails":
            raise HTTPException(422, "needs at least one address")
        return v   # emails_opt: empty list = fall back to email_to
    typ, lo, hi = rule  # (type=int, min, max)
    if isinstance(val, bool) or not isinstance(val, int):
        raise HTTPException(422, "expected a whole number")
    if not (lo <= val <= hi):
        raise HTTPException(422, f"must be between {lo} and {hi}")
    return val


def _paths(cfg: dict):
    watch = Path(os.path.expanduser(
        (cfg.get("watch") or {}).get("folder") or "~/Meeting Recordings"))
    jobs = Path(os.path.expanduser(
        (cfg.get("paths") or {}).get("workdir") or "~/.remembrancer/jobs"))
    incoming = jobs.parent / "incoming"
    return watch, jobs, incoming


def _job_status(jobs: Path, watch: Path, job_id: str) -> dict:
    jd = jobs / job_id
    info: dict = {"job_id": job_id, "status": "queued", "stages": {},
                  "has_docx": False, "error": None}
    # ledger verdict wins: the watcher KNOWS a job failed even when its
    # (checkpoint-less) job dir would otherwise render as "transcribing".
    # Match on job_id OR audio-path stem: FAILED entries never carry job_id
    # (only done updates include it), so stem-match is mandatory (12-08).
    try:
        for _path, entry in Watcher(load_config()).ledger.items():
            if entry.get("job_id") == job_id or job_id in Path(_path).stem:
                if entry.get("status") == "failed":
                    info["status"] = "failed"
                    info["error"] = str(entry.get("error"))[:300]
                    return info
                break
    except Exception:
        pass
    if jd.is_dir():
        for fname, stage in STAGES:
            f = jd / fname
            if f.is_file():
                info["stages"][stage] = datetime.fromtimestamp(
                    f.stat().st_mtime).isoformat(timespec="seconds")
        docs = list(jd.glob("AI Meeting Memo*.docx"))
        info["has_docx"] = bool(docs)
        result = jd / "4_result.txt"
        if result.is_file():
            try:
                r = json.loads(result.read_text())
                sent = r.get("sent")
                if isinstance(sent, dict) and sent.get("to"):
                    info["status"] = "sent"
                    info["sent_to"] = sent["to"]
                elif r.get("error"):
                    info["status"] = "failed"
                    info["error"] = str(r["error"])[:300]
                else:
                    info["status"] = "delivering"
            except Exception:
                info["status"] = "delivering"
            if docs:
                info["docx"] = docs[0].name
        elif (jd / "3_memo.md").is_file():
            info["status"] = "delivering" if docs else "drafting"
        elif (jd / "2_facts.json").is_file():
            info["status"] = "extracting"
        elif (jd / "1_cleaned.txt").is_file():
            info["status"] = "cleaning"
        elif (jd / "0_input.txt").is_file():
            info["status"] = "transcribed"
        else:
            info["status"] = "transcribing"
        # interrupted long ago? intermediate + cold job dir = stale, NOT in flight
        if info["status"] not in ("sent", "failed"):
            newest = max((f.stat().st_mtime for f in jd.rglob("*")
                          if f.is_file()), default=0.0)
            if newest and time.time() - newest > 2 * 3600:
                info["status"] = "stale"
                info["note"] = "interrupted run from the past; not processing"
            else:
                info["progress"] = _stage_progress(info, jd, watch, job_id)
    else:
        # look for a failure recorded against this job's audio path
        w = Watcher(load_config())
        for path, entry in w.ledger.items():
            if entry.get("job_id") == job_id or job_id in Path(path).stem:
                if entry.get("status") == "failed":
                    info["status"] = "failed"
                    info["error"] = str(entry.get("error"))[:300]
                    break
        else:
            if not (watch / f"{job_id}.m4a").is_file() and not (jobs / job_id).is_dir():
                info["status"] = "gone"  # deleted after delivery is normal
                if any(Path(path).name.startswith(job_id)
                       for path in Watcher(load_config()).ledger):
                    info["status"] = "sent"
    return info


def _stage_progress(info: dict, jd: Path, watch: Path, job_id: str) -> dict:
    """Elapsed seconds for the in-flight stage, plus an ESTIMATED percentage
    for the longest one (transcribing). The ASR service reports no partial
    progress, but audio length (client sends audio_sec in the manifest,
    stored on the sidecar; ffprobe as fallback) against the rig's observed
    ~10x realtime throughput makes an honest approximation - and it is
    labeled pct_approx so the UI says so too."""
    stage_order = [s for _, s in STAGES]
    cur = info["status"]
    if cur not in stage_order:
        return {}
    prog: dict = {"stage": cur}
    i = stage_order.index(cur)
    prev_t = next((info["stages"][stage_order[j]] for j in range(i - 1, -1, -1)
                   if stage_order[j] in info["stages"]), None)
    try:
        t0 = (datetime.fromisoformat(prev_t) if prev_t
              else datetime.fromtimestamp(jd.stat().st_ctime))
        prog["elapsed_s"] = int((datetime.now() - t0).total_seconds())
    except Exception:
        return prog
    if cur == "transcribing":
        audio_sec = None
        side = watch / f"{job_id}.m4a.meta.json"
        if side.is_file():
            try:
                audio_sec = (float(json.loads(side.read_text())
                                   .get("audio_sec") or 0) or None)
            except Exception:
                audio_sec = None
        if audio_sec is None:
            cand = next(iter(watch.glob(f"{job_id}.*")), None)
            if cand and cand.suffix in (".m4a", ".mp3", ".wav", ".aac", ".3gp"):
                try:
                    out = subprocess.run(
                        ["ffprobe", "-v", "error", "-show_entries",
                         "format=duration", "-of", "csv=p=0", str(cand)],
                        capture_output=True, text=True, timeout=10)
                    audio_sec = float(out.stdout.strip()) or None
                except Exception:
                    audio_sec = None
        if audio_sec and prog.get("elapsed_s") is not None:
            try:
                speed = float((load_config().get("asr") or {})
                              .get("est_speed") or 10.0)
            except Exception:
                speed = 10.0
            denom = max(audio_sec / max(speed, 0.5), 1.0)
            prog["pct_approx"] = max(1, min(95, int(prog["elapsed_s"]
                                                    / denom * 100)))
    return prog


def create_app(cfg: dict | None = None) -> FastAPI:
    app = FastAPI(title="remembrancer-server", version="0.1.0")

    @app.middleware("http")
    async def _normalize_double_slash(request, call_next):
        # clients that save a base URL with a trailing slash produce
        # "//api/..."; route those as single-slash instead of 404-ing
        path = request.scope.get("path", "")
        while path.startswith("//"):
            request.scope["path"] = path[1:]
            path = request.scope["path"]
        return await call_next(request)

    @app.get("/health")
    def health():
        cfg2 = load_config()
        watch, jobs, _ = _paths(cfg2)
        return {"status": "ready", "watch_folder": str(watch),
                "watch_active": bool((cfg2.get("watch") or {}).get("active", True)),
                "jobs": jobs.is_dir()}

    @app.post("/api/upload")
    async def upload(segments: list[UploadFile] = File(...), manifest: str = Form("{}")):
        cfg2 = load_config()
        watch, jobs, incoming = _paths(cfg2)
        watch.mkdir(parents=True, exist_ok=True)
        try:
            m = json.loads(manifest or "{}")
        except json.JSONDecodeError:
            raise HTTPException(422, "manifest is not valid JSON")
        if not segments:
            raise HTTPException(422, "no segments uploaded")

        recorded = float(m.get("recorded_at") or time.time())
        stamp = datetime.fromtimestamp(recorded)
        client = str(m.get("client") or "").strip()
        job_id = f"{_slug(client or (m.get('title') or 'meeting'))}-" \
                 f"{stamp:%Y%m%d-%H%M%S}"
        uid = uuid.uuid4().hex[:8]
        tmp = incoming / uid
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            saved: list[Path] = []
            for i, seg in enumerate(segments):
                suffix = Path(seg.filename or f"seg{i}.m4a").suffix or ".m4a"
                dst = tmp / f"seg{i:03d}{suffix}"
                dst.write_bytes(await seg.read())
                if dst.stat().st_size < 512:
                    raise HTTPException(422, f"segment {i} too small/corrupt")
                saved.append(dst)
            audio = watch / f"{job_id}.m4a"
            if len(saved) == 1:
                shutil.move(saved[0], audio)
            else:
                listing = tmp / "concat.txt"
                listing.write_text("".join(f"file '{s}'\n" for s in saved))
                subprocess.run(
                    ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                     "-f", "concat", "-safe", "0", "-i", str(listing),
                     "-c", "copy", str(audio)],
                    check=True, capture_output=True)
        except subprocess.CalledProcessError as e:
            shutil.rmtree(tmp, ignore_errors=True)
            raise HTTPException(422, f"could not concat segments: "
                                     f"{(e.stderr or b'')[:200]!r}")
        # sidecar FIRST, then relax the audio's timestamps? no: sidecar must
        # exist before the watcher sees a stable audio file; mtime-based
        # stability (stable_secs) guarantees ordering as long as the sidecar
        # is written before the final touch of the audio.
        sidecar = watch / (audio.name + ".meta.json")
        meta = {k: v for k, v in m.items() if k != "segments"}
        meta.update({"job_id": job_id, "source": "app",
                     "uploaded_at": datetime.now().isoformat(timespec="seconds")})
        sidecar.write_text(json.dumps(meta, indent=1))
        os.utime(audio, (time.time(), time.time()))
        shutil.rmtree(tmp, ignore_errors=True)
        return {"job_id": job_id}

    @app.get("/api/settings")
    def get_settings():
        """Whitelisted, secret-free view of server settings (the phone app
        edits these; everything else stays config-file only)."""
        return _settings_view(load_config())

    @app.post("/api/settings")
    async def put_settings(body: dict):
        """Patch whitelisted settings onto config.yaml: flat dotted keys
        ({"delivery.email_to": [...], "asr.diarize": false}). Validated,
        backed up, atomic. The watcher cron and this server re-read config
        per run, so changes are live without any restart."""
        import yaml

        cfg_path = Path(os.path.expanduser(
            os.environ.get("REMEMBRANCER_CONFIG") or "~/.remembrancer/config.yaml"))
        if not cfg_path.is_file():
            raise HTTPException(500, f"config file not found: {cfg_path}")
        try:
            cfg2 = yaml.safe_load(cfg_path.read_text()) or {}
        except Exception as e:
            raise HTTPException(500, f"config unreadable: {e}")

        for dotted, val in body.items():
            rule = SETTINGS_SPEC.get(dotted)
            if rule is None:
                raise HTTPException(422, f"setting {dotted} is not editable")
            _put(cfg2, dotted, _coerce(val, rule))
        shutil.copy2(cfg_path, cfg_path.with_suffix(".yaml.bak"))
        tmp = cfg_path.with_suffix(".yaml.tmp")
        tmp.write_text(yaml.safe_dump(cfg2, sort_keys=False))
        tmp.replace(cfg_path)
        return _settings_view(cfg2)

    @app.post("/api/test-email")
    def test_email():
        """Send a plain-text notice to the current recipients - proves SMTP,
        credentials, and the address list without waiting for a memo."""
        from .mailer import send_notice
        cfg2 = load_config()
        try:
            res = send_notice(cfg2, "Remembrancer: test email",
                              "If you can read this, memo delivery works end "
                              "to end (SMTP + recipient list).\n- Remembrancer")
            return {"ok": True, "detail": str(res)[:200]}
        except Exception as e:
            raise HTTPException(502, f"test email failed: {e}")

    @app.get("/api/status")
    def status():
        """Read-only infrastructure snapshot for the phone. Checks the same
        endpoints the pipeline actually uses; nothing here mutates."""
        import urllib.request

        cfg2 = load_config()
        out: dict = {}

        def probe(url: str, headers: dict | None = None) -> dict:
            try:
                req = urllib.request.Request(url, headers=headers or {})
                with urllib.request.urlopen(req, timeout=5) as r:
                    return {"ok": 200 <= r.status < 400, "code": r.status}
            except Exception as e:
                return {"ok": False, "error": str(e)[:120]}

        asr_base = str((cfg2.get("asr") or {}).get("base_url") or "")
        # health lives at the service root; base_url carries a /v1 suffix
        asr_root = asr_base.rstrip("/").removesuffix("/v1")
        out["asr"] = probe(asr_root + "/health") if asr_root \
            else {"ok": False, "error": "not configured"}
        prov = ((cfg2.get("providers") or {}).get("default") or {})
        llm_base = str(prov.get("base_url") or "")
        if llm_base:
            hdr = {}
            key = str(prov.get("api_key") or "")
            if key:
                hdr["Authorization"] = f"Bearer {key}"
            out["llm"] = probe(llm_base.rstrip("/") + "/models", hdr)
        else:
            out["llm"] = {"ok": False, "error": "not configured"}
        watch = cfg2.get("watch") or {}
        wf = Path(os.path.expanduser(str(watch.get("folder") or "~")))
        out["watch"] = {"active": bool(watch.get("active", True)),
                        "folder_exists": wf.is_dir()}
        workdir = Path(os.path.expanduser(
            str((cfg2.get("paths") or {}).get("workdir") or "~")))
        try:
            free = shutil.disk_usage(str(workdir)).free
            out["disk_free_gb"] = round(free / 1e9, 1)
        except OSError:
            out["disk_free_gb"] = None
        return out

    @app.get("/api/models")
    def list_models():
        """Live pick-lists for the phone: LLM ids from the configured
        provider, ASR aliases from the transcription service."""
        import urllib.request

        cfg2 = load_config()
        out: dict = {"llm": [], "asr": []}
        prov = ((cfg2.get("providers") or {}).get("default") or {})
        base = str(prov.get("base_url") or "")
        if base:
            try:
                req = urllib.request.Request(
                    base.rstrip("/") + "/models",
                    headers={"Authorization":
                             f"Bearer {prov.get('api_key') or ''}"})
                with urllib.request.urlopen(req, timeout=8) as r:
                    out["llm"] = [m.get("id", "") for m
                                  in json.load(r).get("data", [])]
            except Exception as e:
                out["llm_error"] = str(e)[:140]
        asr_base = str((cfg2.get("asr") or {}).get("base_url") or "")
        if asr_base:
            root = asr_base.rstrip("/").removesuffix("/v1")
            try:
                with urllib.request.urlopen(root + "/v1/models",
                                            timeout=8) as r:
                    out["asr"] = [m.get("id", "") for m
                                  in json.load(r).get("data", [])]
            except Exception as e:
                out["asr_error"] = str(e)[:140]
        return out

    @app.get("/api/jobs")
    def list_jobs(limit: int = 25):
        cfg2 = load_config()
        watch, jobs, _ = _paths(cfg2)
        ids: dict[str, float] = {}
        if jobs.is_dir():
            for jd in jobs.iterdir():
                if jd.is_dir():
                    ids[jd.name] = jd.stat().st_mtime
        if watch.is_dir():
            for sc in watch.glob("*.meta.json"):
                # authoritative id is the sidecar's job_id (the file stem may
                # still carry the .m4a extension)
                try:
                    sid = json.loads(sc.read_text()).get("job_id")
                except Exception:
                    sid = None
                if not sid:
                    sid = Path(sc.name[: -len(".meta.json")]).stem
                ids.setdefault(sid, sc.stat().st_mtime)
        out = []
        for job_id in sorted(ids, key=ids.get, reverse=True)[:limit]:
            out.append(_job_status(jobs, watch, job_id))
        return {"jobs": out}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        cfg2 = load_config()
        watch, jobs, _ = _paths(cfg2)
        return _job_status(jobs, watch, job_id)

    @app.get("/api/jobs/{job_id}/docx")
    def get_docx(job_id: str):
        _, jobs, _ = _paths(load_config())
        jd = jobs / job_id
        docs = list(jd.glob("AI Meeting Memo*.docx")) if jd.is_dir() else []
        if not docs:
            raise HTTPException(404, "no memo document for this job")
        return FileResponse(docs[0], filename=docs[0].name)

    @app.get("/api/jobs/{job_id}/transcript")
    def get_transcript(job_id: str):
        _, jobs, _ = _paths(load_config())
        for name in ("0_input.txt", "1_cleaned.txt"):
            f = jobs / job_id / name
            if f.is_file():
                return FileResponse(f, filename=f"{job_id}-{name}")
        raise HTTPException(404, "no transcript for this job")

    @app.post("/api/jobs/{job_id}/rerun")
    def rerun(job_id: str):
        cfg2 = load_config()
        watch, jobs, _ = _paths(cfg2)
        jd = jobs / job_id
        audio = next(iter(jd.glob("source.*")), None) if jd.is_dir() else None
        if audio is None:
            audio = watch / f"{job_id}.m4a"
            if not audio.is_file():
                raise HTTPException(404, "no source audio left to re-run")
        # fresh identity: copies let the original ledger entry stand; the
        # watcher's resurrection guard never touches *_rerun_* names.
        new_id = f"{job_id}-rerun{uuid.uuid4().hex[:4]}"
        dst = watch / f"{new_id}{audio.suffix}"
        shutil.copy2(audio, dst)
        old_meta = watch / (f"{job_id}.m4a.meta.json")
        meta = {}
        if old_meta.is_file():
            try:
                meta = json.loads(old_meta.read_text())
            except Exception:
                meta = {}
        meta.update({"job_id": new_id, "source": "rerun",
                     "rerun_of": job_id,
                     "uploaded_at": datetime.now().isoformat(timespec="seconds")})
        (watch / (dst.name + ".meta.json")).write_text(json.dumps(meta, indent=1))
        os.utime(dst, (time.time(), time.time()))
        return {"job_id": new_id, "rerun_of": job_id}

    return app


def main() -> None:
    import uvicorn

    cfg = load_config()
    srv = cfg.get("server") or {}
    uvicorn.run(create_app(cfg),
                host=str(srv.get("bind") or "127.0.0.1"),
                port=int(srv.get("port") or 8401))


if __name__ == "__main__":
    main()
