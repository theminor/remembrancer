"""Watch a synced folder; auto-run the memo pipeline on meeting recordings.

Designed for the "phone recorder -> Resilio/Syncthing -> server" flow, but
any drop folder works. One scan processes everything ready, then exits
(schedule with cron + the built-in flock so runs never overlap).

Guarantees that matter:
- SOURCE FILES ARE NEVER MODIFIED OR MOVED. Deletion/rename in a synced
  folder propagates back to the phone; a ledger is kept instead, outside
  the shared tree, keyed by path+size+mtime.
- Partial syncs are ignored: a file must be older than `stable_secs`
  (default 120 - continuous sync keeps mtime fresh) before it is claimed.
- Resilio/Syncthing temp artifacts (.!RSLSCR*, .part, .tmp, dotfiles,
  hidden dirs) are skipped.
- A failure emails a plain-text notice (watch.notify_failure: true) and is
  recorded in the ledger; re-run with `rem watch --retry NAME` after a fix.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path

AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".opus", ".webm", ".3gp", ".mp4"}


def _is_candidate(name: str) -> bool:
    n = name.lower()
    if name.startswith(".") or n.startswith("!"):
        return False
    if "!rslscr" in n or n.endswith((".part", ".tmp", ".!sync", ".sync")):
        return False
    return Path(n).suffix in AUDIO_EXTS


def _key(path: Path, st: os.stat_result) -> str:
    raw = f"{path}|{st.st_size}|{int(st.st_mtime)}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def _slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", Path(name).stem).strip("-").lower()
    return (s or "meeting")[:48]


class Watcher:
    def __init__(self, cfg: dict, status=lambda m: None):
        w = cfg.get("watch") or {}
        self.cfg = cfg
        self.status = status
        self.folder = Path(os.path.expanduser(str(w.get("folder") or "")))
        self.stable_secs = float(w.get("stable_secs", 120))
        self.min_bytes = int(w.get("min_bytes", 2048))
        self.notify_failure = bool(w.get("notify_failure", True))
        self.hotwords = str(w.get("hotwords") or "") or None
        self.to_override = w.get("email_to") or None
        # processing gate: false = scan reports but never processes.
        # Useful while a first bulk sync of a pre-existing library lands.
        self.active = bool(w.get("active", True))
        # delete the synced source file after a successful run (the job dir
        # keeps its own copy subject to audio_retention_days). Failed files
        # are ALWAYS kept - they are needed for --retry.
        self.delete_after_process = bool(w.get("delete_after_process", False))
        self.retention_days = float((cfg.get("paths") or {}).get("audio_retention_days", 30))
        home = Path(os.path.expanduser("~/.remembrancer"))
        self.ledger_path = home / "watch_ledger.json"
        self.ledger: dict = {}
        if self.ledger_path.is_file():
            try:
                self.ledger = json.loads(self.ledger_path.read_text())
            except Exception:
                self.ledger = {}

    def baseline(self) -> int:
        """Mark every currently-stable candidate as seen-without-processing.
        Run once after a pre-existing recording library has finished
        syncing, so the backlog is acknowledged but never memoized."""
        now = datetime.now().timestamp()
        n = 0
        if self.folder.is_dir():
            for p in sorted(self.folder.iterdir()):
                if not p.is_file() or not _is_candidate(p.name):
                    continue
                st = p.stat()
                if st.st_size < self.min_bytes or now - st.st_mtime < self.stable_secs:
                    continue
                self.ledger[str(p)] = {
                    "size": st.st_size, "mtime": int(st.st_mtime),
                    "status": "baseline_skipped",
                    "seen": datetime.now().isoformat(timespec="seconds"),
                }
                n += 1
        self._save()
        return n

    def _save(self) -> None:
        tmp = self.ledger_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.ledger, indent=1))
        os.replace(tmp, self.ledger_path)

    def pending(self) -> list[Path]:
        now = datetime.now().timestamp()
        out = []
        if not self.folder.is_dir():
            return out
        for p in sorted(self.folder.iterdir()):
            if not p.is_file() or not _is_candidate(p.name):
                continue
            st = p.stat()
            if st.st_size < self.min_bytes or now - st.st_mtime < self.stable_secs:
                continue
            entry = self.ledger.get(str(p))
            if entry and entry.get("size") == st.st_size and entry.get("status") in ("done", "failed", "baseline_skipped"):
                continue
            out.append(p)
        return out

    def process(self, p: Path) -> dict:
        from .pipeline import Job, Pipeline
        from .asr_client import transcribe

        cfg = self.cfg
        asr = cfg.get("asr") or {}
        base = asr.get("base_url")
        if not base:
            raise RuntimeError("watch: asr.base_url is not configured")
        st = p.stat()
        # upload metadata sidecar (written by remembrancer-server before the
        # audio file became stable): custom job id, per-matter hotwords,
        # optional recipient override. Absent for plain folder drops.
        side = p.parent / (p.name + ".meta.json")
        meta: dict = {}
        if side.is_file():
            try:
                meta = json.loads(side.read_text())
            except Exception:
                self.status(f"watch: ignoring corrupt sidecar for {p.name}")
        job_id = str(meta.get("job_id") or
                     f"{_slug(p.name)}-{datetime.fromtimestamp(st.st_mtime):%Y%m%d-%H%M%S}")
        workdir = (cfg.get("paths") or {}).get("workdir") or "~/.remembrancer/jobs"
        job = Job(workdir, job_id)

        # stash the audio alongside the job for provenance (copy, never move)
        try:
            import shutil
            shutil.copy2(p, job.dir / f"source{p.suffix.lower()}")
        except Exception as e:
            self.status(f"watch: could not stash source audio ({e})")

        self.status(f"watch: transcribing {p.name} ...")
        transcript, _ = transcribe(
            p, base,
            diarize=bool(asr.get("diarize", True)),
            language=asr.get("language", "en"),
            model=str(asr.get("model") or "") or None,
            num_speakers=int(meta.get("num_speakers")
                             or asr.get("num_speakers", 0) or 0),
            prompt=str(meta.get("hotwords") or "") or self.hotwords
                     or asr.get("hotwords") or None,
            # long meetings on CPU Parakeet outran the old 3600s default
            # (12-08 meeting-132840); configurable, default 3h
            timeout=float(asr.get("timeout") or 10800),
        )
        pipe = Pipeline(cfg, status=self.status)
        result = pipe.run(transcript, job, dry_run=False,
                          email_to=str(meta.get("email_to") or "") or self.to_override)
        try:  # keep meeting memory current; never block the pipeline
            from . import memory
            memory.index(cfg)
        except Exception:
            self.status(f"watch: memory index refresh failed ({sys.exc_info()[1]})")
        return {"job": job_id, "job_id": job_id,
                "result": {k: str(v) for k, v in (result or {}).items()}}

    def reap_job_audio(self) -> int:
        """Delete stashed source audio inside job dirs older than
        audio_retention_days. Memos, transcripts and facts are kept forever;
        only the raw audio ages out (discovery/privilege hygiene)."""
        import time
        workdir = Path(os.path.expanduser(
            (self.cfg.get("paths") or {}).get("workdir") or "~/.remembrancer/jobs"))
        n, cutoff = 0, time.time() - self.retention_days * 86400
        if not workdir.is_dir():
            return 0
        for job in workdir.iterdir():
            for f in job.glob("source.*"):
                if f.is_file() and f.stat().st_mtime < cutoff:
                    try:
                        f.unlink()
                        n += 1
                    except OSError:
                        pass
        return n

    def scan_once(self) -> dict:
        # resurrection guard: a deleted-after-processing file that the phone
        # re-pushes is removed again without re-processing (ledger stays done)
        if self.delete_after_process:
            for path, entry in self.ledger.items():
                if entry.get("status") == "done" and entry.get("source_deleted"):
                    p = Path(path)
                    try:
                        if p.is_file() and p.stat().st_size == entry.get("size"):
                            p.unlink()
                            self.status(f"watch: re-removed resurrected {p.name}")
                    except OSError:
                        pass
        files = self.pending()
        summary = {"scanned_folder": str(self.folder), "ready": len(files),
                   "done": [], "failed": []}
        if not self.active:
            summary["note"] = "watch.active=false - reporting only, nothing processed"
            return summary
        for p in files:
            st = p.stat()
            prev = self.ledger.get(str(p)) or {}
            entry: dict = {"size": st.st_size, "mtime": int(st.st_mtime),
                           "seen": datetime.now().isoformat(timespec="seconds"),
                           # survive the fresh-dict reset: transient busy
                           # attempts must accumulate across scans
                           "asr_busy_tries": int(prev.get("asr_busy_tries") or 0)}
            from .asr_client import TransientASRError
            entry["status"] = "processing"
            self.ledger[str(p)] = entry
            self._save()   # visible to the status API during long ASR
            try:
                out = self.process(p)
                entry.update(status="done", **out)
                summary["done"].append({"file": p.name, "job": out["job"]})
                if self.delete_after_process:
                    try:
                        p.unlink()
                        entry["source_deleted"] = True
                        side_if = p.parent / (p.name + ".meta.json")
                        if side_if.is_file():
                            side_if.unlink()
                    except OSError as de:
                        self.status(f"watch: could not delete processed source {p.name}: {de}")
            except TransientASRError as te:
                # GPU busy: requeue quietly for the next cron tick; alert
                # only after the attempt cap (collision is normal on the
                # shared PCIe card, permanent busy is not)
                tries = int(entry.get("asr_busy_tries", 0)) + 1
                if tries <= 3:
                    entry.update(status="pending", asr_busy_tries=tries,
                                 error=str(te)[:300])
                    self.status(f"watch: {p.name}: GPU busy; requeued "
                                f"(transient try {tries}/3)")
                else:
                    entry.update(status="failed",
                                 error=f"gpu busy x{tries}: {te}"[:400])
                    summary["failed"].append(
                        {"file": p.name, "error": f"gpu busy x{tries}"})
                    if self.notify_failure:
                        self._notify(
                            p, RuntimeError(
                                f"ASR GPU stayed busy after {tries} attempts"))
            except Exception as e:
                entry.update(status="failed", error=str(e)[:400])
                summary["failed"].append({"file": p.name, "error": str(e)[:200]})
                if self.notify_failure:
                    self._notify(p, e)
            finally:
                self.ledger[str(p)] = entry
                self._save()
        return summary

    def _notify(self, p: Path, err: Exception) -> None:
        try:
            from .mailer import send_notice
            body = (
                f"A meeting recording could not be processed automatically.\n\n"
                f"File:     {p.name}\n"
                f"Folder:   {self.folder}\n"
                f"Size:     {p.stat().st_size} bytes\n"
                f"Error:    {str(err)[:500]}\n\n"
                f"Traceback (tail):\n{traceback.format_exc()[-800:]}\n\n"
                f"The source file was left untouched. After fixing the cause,\n"
                f"re-run manually:  rem run \"{p}\"   (or rem watch --retry)\n"
            )
            send_notice(self.cfg, f"Remembrancer: could not process {p.name}",
                        body, to_override=self.to_override)
        except Exception as e:
            self.status(f"watch: failure notice could not be sent: {e}")

    def retry(self, needle: str) -> dict:
        """Re-queue failed entries whose path contains `needle`."""
        requeued = []
        for path, entry in list(self.ledger.items()):
            if entry.get("status") == "failed" and needle in path:
                requeued.append(Path(path))
        out = {"requeued": [str(p) for p in requeued], "done": [], "failed": []}
        for p in requeued:
            st = p.stat() if p.is_file() else None
            if st is None:
                continue
            try:
                res = self.process(p)
                self.ledger[str(p)] = {"size": st.st_size, "mtime": int(st.st_mtime),
                                       "status": "done", **res}
                if self.delete_after_process:
                    try:
                        p.unlink()
                        self.ledger[str(p)]["source_deleted"] = True
                    except OSError:
                        pass
                out["done"].append(res)
            except Exception as e:
                self.ledger[str(p)] = {"size": st.st_size, "mtime": int(st.st_mtime),
                                       "status": "failed", "error": str(e)[:400]}
                out["failed"].append(str(e)[:200])
            self._save()
        return out


def acquire_lock(cfg: dict):
    """Non-blocking exclusive lock; returns an open fd or None if another
    scan is running. Keep the fd referenced for the process lifetime."""
    lock_path = Path(os.path.expanduser("~/.remembrancer/watch.lock"))
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = open(lock_path, "w")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fd.close()
        return None
    return fd
