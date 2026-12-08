"""Meeting memory: index every job's artifacts into SQLite FTS5 and answer
questions with citations. Read-only by construction: the only writes are
indexer refreshes; MCP/HTTP surfaces open the DB in ro mode.

Approved design 2026-12-08: index everything; `ask` uses the SAME
providers.default LLM the memos use; strictly meeting-derived (no Vault).
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings(
  job_id TEXT PRIMARY KEY, client TEXT, meeting_date TEXT,
  memo TEXT, facts TEXT, mtime REAL, indexed_at TEXT);
CREATE TABLE IF NOT EXISTS turns(
  id INTEGER PRIMARY KEY, job_id TEXT, ord INTEGER,
  speaker TEXT, quote TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5(
  quote, content='', tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS turn_map(
  fts_row INTEGER PRIMARY KEY, turn_id INTEGER);
"""

SPEAKER_RE = re.compile(r"^(SPEAKER_[^:]*|\[?\+?[A-Z][A-Za-z .']{0,24}\]?\+?):"
                        r"\s*(.*)$")


def _db(cfg: dict) -> sqlite3.Connection:
    p = Path((cfg.get("paths") or {}).get("memory_db")
             or "~/.remembrancer/memory.db").expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p))
    con.executescript(SCHEMA)
    return con


def _jobs_dir(cfg: dict) -> Path:
    return Path((cfg.get("paths") or {}).get("workdir")
                or "~/.remembrancer/jobs").expanduser()


def _parse_meeting(jd: Path) -> dict | None:
    tx = jd / "0_input.txt"
    if not tx.is_file():
        return None
    client = date = memo = None
    res = jd / "4_result.txt"
    if res.is_file():
        try:
            r = json.loads(res.read_text())
            client, date = r.get("client"), r.get("date")
        except Exception:
            pass
    mp = next(iter(sorted(jd.glob("3_memo.md"))), None)
    if mp:
        memo = mp.read_text(errors="replace")
    elif client is None:  # nothing to go on
        return None
    facts_p = jd / "2_facts.json"
    facts = facts_p.read_text(errors="replace") if facts_p.is_file() else None
    turns = []
    for i, line in enumerate(tx.read_text(errors="replace").splitlines()):
        m = SPEAKER_RE.match(line.strip())
        if m and m.group(2).strip():
            turns.append((i, m.group(1).strip(), m.group(2).strip()))
    if not turns and client is None:
        return None
    return {"job_id": jd.name,
            "client": client or jd.name.rsplit("-", 2)[0],
            "meeting_date": date or "",
            "memo": memo or "", "facts": facts or "",
            "mtime": tx.stat().st_mtime, "turns": turns}


def index(cfg: dict, all_: bool = True) -> dict:
    """Full rebuild. Corpus is tens of meetings (sub-second), and a
    rebuild sidesteps FTS5 contentless-table delete limitations entirely -
    no orphan rows are structurally possible."""
    con = _db(cfg)
    con.executescript("DROP TABLE IF EXISTS turns_fts; DROP TABLE IF EXISTS "
                      "turn_map; DELETE FROM meetings; DELETE FROM turns;")
    con.executescript(SCHEMA)
    jobs = _jobs_dir(cfg)
    done = skipped = 0
    for jd in sorted(jobs.iterdir()):
        if not jd.is_dir():
            continue
        mt = _parse_meeting(jd)
        if mt is None:
            continue
        con.execute("DELETE FROM meetings WHERE job_id=?", (jd.name,))
        con.execute("DELETE FROM turns WHERE job_id=?", (jd.name,))
        con.execute("INSERT INTO meetings VALUES(?,?,?,?,?,?,?)", (
            mt["job_id"], mt["client"], mt["meeting_date"], mt["memo"],
            mt["facts"], mt["mtime"],
            datetime.now(timezone.utc).isoformat(timespec="seconds")))
        for ord_, spk, quote in mt["turns"]:
            cur = con.execute(
                "INSERT INTO turns(job_id,ord,speaker,quote) VALUES(?,?,?,?)",
                (mt["job_id"], ord_, spk, quote))
            cur2 = con.execute(
                "INSERT INTO turns_fts(quote) VALUES(?)", (quote,))
            con.execute("INSERT INTO turn_map VALUES(?,?)",
                        (cur2.lastrowid, cur.lastrowid))
        done += 1
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM meetings").fetchone()[0]
    t = con.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
    con.close()
    return {"indexed": done, "skipped": skipped,
            "meetings_total": n, "turns_total": t}


STOP = set("""what when where who whom whose why how which does did do are was
were is this that these those they them their you your we our us it its he she
his her i me my mine our ours any all some more most other about for from into
of on at to in and or but not no yes can could would should will shall have
had has been being tell told say said says decide decided meeting talk talked
got get give gave given make made take took with without the a an""".split())


def _fts_variants(q: str) -> list[str]:
    """Single OR variant: FTS docs here are ONE speaker turn, so AND is a
    category error (client name + topic rarely co-occur in one utterance).
    Precision instead comes from the client-name boost in search()."""
    toks = [t for t in re.findall(r"[A-Za-z0-9'’]+", q.lower())
            if t not in STOP][:16]
    if not toks:
        toks = re.findall(r"[A-Za-z0-9'’]+", q.lower())[:8]
    return [" OR ".join(f'"{t}"' for t in toks)] if toks else ['""']


def search(cfg: dict, q: str, client: str | None = None,
           limit: int = 10) -> list[dict]:
    con = _db(cfg)
    rows: list = []
    for variant in _fts_variants(q):
        rows = con.execute(
            "SELECT tm.turn_id, bm25(turns_fts) r FROM turns_fts "
            "JOIN turn_map tm ON tm.fts_row = turns_fts.rowid "
            "WHERE turns_fts MATCH ? ORDER BY r LIMIT ?",
            (variant, max(limit * 4, 20))).fetchall()
        if rows:
            break
    # client-name boost: query tokens that hit a client's name float those
    # meetings' turns to the front (bm25 order preserved within each tier)
    qtoks = [t for t in re.findall(r"[a-z0-9]+", q.lower()) if len(t) > 2]
    out = []
    for turn_id, _ in rows:
        tr = con.execute(
            "SELECT t.job_id, t.speaker, t.quote, m.client, m.meeting_date "
            "FROM turns t JOIN meetings m ON m.job_id=t.job_id "
            "WHERE t.id=?", (turn_id,)).fetchone()
        if not tr:
            continue
        if client and client.lower() not in (tr[3] or "").lower():
            continue
        boost = any(t in (tr[3] or "").lower() for t in qtoks)
        out.append((0 if boost else 1, {"job_id": tr[0], "client": tr[3],
                                        "date": tr[4], "speaker": tr[1],
                                        "quote": tr[2]}))
    out.sort(key=lambda x: x[0])  # stable: keeps bm25 order inside tiers
    con.close()
    return [h for _, h in out][:limit]


def clients(cfg: dict) -> list[dict]:
    con = _db(cfg)
    rows = con.execute(
        "SELECT client, COUNT(*), MIN(meeting_date), MAX(meeting_date) "
        "FROM meetings GROUP BY client ORDER BY client").fetchall()
    con.close()
    return [{"client": c, "meetings": n, "first": a, "last": b}
            for c, n, a, b in rows]


def meeting(cfg: dict, ref: str) -> dict | None:
    con = _db(cfg)
    row = con.execute(
        "SELECT job_id, client, meeting_date, memo, facts FROM meetings "
        "WHERE job_id=? OR client LIKE ? ORDER BY meeting_date DESC LIMIT 1",
        (ref, f"%{ref}%")).fetchone()
    con.close()
    if not row:
        return None
    return {"job_id": row[0], "client": row[1], "date": row[2],
            "memo": row[3], "facts": json.loads(row[4] or "{}")
            if row[4] else {}}


ASK_SYSTEM = (
    "You answer questions about John Minor's recorded client meetings "
    "STRICTLY from the numbered context passages provided. Cite every "
    "factual sentence with its passage number like [3]. If the passages "
    "do not contain the answer, say exactly what is missing - never "
    "invent names, dates, numbers or agreements. Quote Spanish verbatim.")


def ask(cfg: dict, question: str, client: str | None = None,
        k: int = 12) -> dict:
    from .llm import LLMClient
    hits = search(cfg, question, client=client, limit=k)
    if not hits:
        return {"answer": "No indexed meeting content matches this "
                          "question (try search_meetings with fewer "
                          "words).", "citations": []}
    ctx = "\n".join(f"[{i+1}] ({h['client']}, {h['date']}, {h['speaker']}) "
                    f"{h['quote']}" for i, h in enumerate(hits))
    llm = LLMClient((cfg.get("providers") or {}).get("default") or {})
    ans = llm.chat([{"role": "system", "content": ASK_SYSTEM},
                    {"role": "user",
                     "content": f"Context passages:\n{ctx}\n\n"
                                f"Question: {question}"}])
    return {"answer": ans,
            "citations": [{"n": i + 1, **h} for i, h in enumerate(hits)]}
