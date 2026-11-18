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
SETTINGS_WHITELIST = {
    "delivery": ["email_to"],
}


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


def create_app(cfg: dict | None = None) -> FastAPI:
    app = FastAPI(title="remembrancer-server", version="0.1.0")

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
        cfg2 = load_config()
        out = {}
        for section, keys in SETTINGS_WHITELIST.items():
            sec = cfg2.get(section) or {}
            out[section] = {k: sec.get(k) for k in keys}
        return out

    @app.post("/api/settings")
    async def put_settings(body: dict):
        """Patch whitelisted settings onto config.yaml. Validated, backed up,
        atomic. The watcher cron and this server re-read config per run, so
        changes are live without any restart."""
        import re as _re
        import yaml

        cfg_path = Path(os.path.expanduser(
            os.environ.get("REMEMBRANCER_CONFIG") or "~/.remembrancer/config.yaml"))
        if not cfg_path.is_file():
            raise HTTPException(500, f"config file not found: {cfg_path}")
        try:
            cfg2 = yaml.safe_load(cfg_path.read_text()) or {}
        except Exception as e:
            raise HTTPException(500, f"config unreadable: {e}")

        for section, keys in SETTINGS_WHITELIST.items():
            patch = body.get(section) or {}
            for k, v in patch.items():
                if k not in keys:
                    raise HTTPException(422, f"setting {section}.{k} is not editable")
                if section == "delivery" and k == "email_to":
                    if not isinstance(v, list) or not all(
                            isinstance(x, str) for x in v):
                        raise HTTPException(422, "email_to must be a list of strings")
                    v = [x.strip() for x in v if x.strip()]
                    bad = [x for x in v
                           if not _re.fullmatch(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", x)]
                    if bad:
                        raise HTTPException(422, f"invalid addresses: {bad}")
                    if not v:
                        raise HTTPException(422, "email_to needs at least one address")
                    cfg2.setdefault("delivery", {})["email_to"] = v
        shutil.copy2(cfg_path, cfg_path.with_suffix(".yaml.bak"))
        tmp = cfg_path.with_suffix(".yaml.tmp")
        tmp.write_text(yaml.safe_dump(cfg2, sort_keys=False))
        tmp.replace(cfg_path)
        out = {}
        for section, keys in SETTINGS_WHITELIST.items():
            sec = cfg2.get(section) or {}
            out[section] = {k: sec.get(k) for k in keys}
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
