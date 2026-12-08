"""Four-pass memo pipeline with deterministic guardrails.

Passes (names stable; used by --from-stage/--to-stage and checkpoints):
  clean    transcript cleanup, speaker merge, recap tagging
  extract  JSON fact extraction + verbatim-quote assignment verification
  draft    draft -> critique -> revise over one shared KV prefix
  deliver  DOCX on letterhead + email (pure Python; no LLM)

Design invariants ported from the production pipeline:
- Every stage's output is checkpointed as an atomic file in the job dir;
  resumed runs read prior artifacts and never re-spend earlier passes.
- Assignments without a word-for-word transcript quote are deleted before
  drafting; the draft may only use the verified list.
- The transcript is authoritative; extracted facts are an index.
- Pass 3 emits plain memo text; styling for Word happens in Python.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path

from . import prompts as P
from .config import stage_settings
from .llm import LLMClient

STAGES = ["clean", "extract", "draft", "deliver"]

# ---------------------------------------------------------------------------
# Pure helpers (ported verbatim from the production pipeline)
# ---------------------------------------------------------------------------


def parse_json(raw: str | None):
    if not raw:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.M)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(cleaned[start : end + 1])
        except Exception:
            return None
    return None


def merge_facts(a, b):
    """Deep-merge two extraction results; list items dedup by canonical JSON."""
    if a is None:
        return b
    if b is None:
        return a
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = merge_facts(out.get(k), v) if k in out else v
        return out
    if isinstance(a, list) and isinstance(b, list):

        def key(o):
            try:
                return json.dumps(o, sort_keys=True, ensure_ascii=False)
            except Exception:
                return str(o)

        out, seen = list(a), set()
        for o in out:
            seen.add(key(o))
        for item in b:
            if key(item) not in seen:
                seen.add(key(item))
                out.append(item)
        return out
    if a in (None, "", [], {}):
        return b
    return a if str(a) == str(b) else f"{a} | {b}"


def split_sections(text: str, size: int, overlap: int) -> list[str]:
    size = max(2000, size)
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    norm = []
    for b in blocks:
        while len(b) > size:
            norm.append(b[:size])
            b = b[size:]
        norm.append(b)
    sections, cur = [], ""
    for b in norm:
        if cur and len(cur) + len(b) + 2 > size:
            sections.append(cur)
            cur = cur[-overlap:] + "\n\n" + b
        else:
            cur = f"{cur}\n\n{b}".strip() if cur else b
    if cur:
        sections.append(cur)
    return sections


def cap_text(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.5)
    return (
        text[:head]
        + "\n\n[...middle omitted: input exceeds the pipeline safety cap...]\n\n"
        + text[len(text) - (limit - head) :]
    )


def norm_quote(text) -> str:
    """Aggressive folding (case, punctuation, unicode) for verbatim-quote
    checks, so a quote copied with different dash or quote characters still
    matches, while a paraphrase does not."""
    t = unicodedata.normalize("NFKC", str(text or "")).lower()
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def verify_assignments(facts, cleaned: str):
    """Keep only assignments whose verbatim_quote really appears in the
    transcript. Mutates facts['explicit_assignments'] and returns
    (kept, dropped)."""
    kept, dropped = [], []
    src = norm_quote(cleaned)
    for a in (facts or {}).get("explicit_assignments") or []:
        q = norm_quote(a.get("verbatim_quote") if isinstance(a, dict) else a)
        if len(q.split()) >= 4 and q in src:
            kept.append(a)
        else:
            dropped.append(a)
    if isinstance(facts, dict):
        facts["explicit_assignments"] = kept
    return kept, dropped


def plain(memo: str) -> str:
    """Undo markdown the drafting model sometimes emits ('## Heading',
    '**To:** ...') so downstream consumers see plain text; docx re-styles."""
    lines = []
    for line in (memo or "").splitlines():
        s = line.strip()
        s = re.sub(r"^#{1,6}\s+", "", s)
        s = re.sub(r"^#{1,6}\s*$", "", s)
        s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
        s = re.sub(r"(?<![A-Za-z0-9])__?(.+?)__?(?![A-Za-z0-9])", r"\1", s)
        lines.append(s)
    return "\n".join(lines)


def client_from_facts(facts):
    for a in (facts or {}).get("attendees") or []:
        if isinstance(a, dict) and "client" in str(a.get("role", "")).lower():
            nm = str(a.get("name", "")).strip().strip("*# ")
            if " " in nm:
                return nm
    return None


def add_present_line(memo: str, facts_json) -> str:
    """Insert a deterministic 'Present:' header line built straight from the
    extracted attendees array (no LLM in the path). Names keep whatever form
    the transcript supported; role annotations in parentheses are stripped."""
    if re.search(r"(?im)^present:", memo or ""):
        return memo
    try:
        data = json.loads(facts_json) if isinstance(facts_json, str) else facts_json
    except Exception:
        return memo
    names: list[str] = []
    for a in (data or {}).get("attendees") or []:
        nm = re.sub(r"\s*\([^)]*\)", "", str(a.get("name", "") if isinstance(a, dict) else a))
        nm = nm.strip().strip("*# ")
        if nm and nm.lower() not in {"attorney", "staff", "unknown", "n/a"} and nm not in names:
            names.append(nm)
    if not names:
        return memo
    lines = memo.split("\n")
    hdr = re.compile(r"^(To|From|Date|Re|Cc|Bcc|AI Disclaimer):", re.I)
    last = None
    for i, ln in enumerate(lines[:25]):
        if hdr.match(ln.strip()):
            last = i
    if last is None:
        return memo
    # place Present: just above the AI disclaimer when it closes the header
    idx = next((i for i in range(last, -1, -1)
                if lines[i].strip().lower().startswith("ai disclaimer")), last + 1)
    lines.insert(idx, "Present: " + ", ".join(names))
    return "\n".join(lines)


def memo_header_facts(memo: str):
    """(client full name, raw meeting date) from the memo header."""
    m = re.search(r"To:\s*File of\s+(.+)", memo or "")
    name = m.group(1).strip() if m else "the client"
    d = re.search(r"Re:.*?\bon\s+(\w+\s+\d{1,2},?\s+\d{4})", memo or "", re.S)
    if not d:
        d = re.search(r"Date:\s*(\d{4}-\d{2}-\d{2})", memo or "")
    return name, (d.group(1) if d else "")


def long_date(raw: str, today: str) -> str:
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%B %d %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).strftime("%B %-d, %Y")
        except Exception:
            pass
    return raw or today


def iso_date(raw: str, today: str) -> str:
    for fmt in ("%Y-%m-%d", "%B %d, %Y", "%B %d %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(raw.strip(), fmt).strftime("%Y-%m-%d")
        except Exception:
            pass
    return today


def memo_to_markdown(memo: str) -> str:
    """Plain memo text -> the Word builder's markdown. Short Title Case lines
    become **bold** lines; header fields are isolated into their own
    paragraphs; everything else is preserved verbatim."""
    out = []
    for line in (memo or "").splitlines():
        s = line.strip()
        if not s:
            out.append("")
            continue
        is_heading = (
            len(s) <= 48
            and not s.endswith((".", ",", ";", ":", ")"))
            and not re.match(r"^(To|From|Date|Re|Cc|Bcc|AI Disclaimer):", s)
            and re.fullmatch(r"[A-Z][A-Za-z'’&\- ]*", s)
            and all(w[0].isupper() for w in s.split() if w)
        )
        if is_heading:
            out.append(f"**{s}**")
            continue
        if re.match(r"^(To|From|Date|Re|Cc|Bcc|AI Disclaimer):", s):
            if out and out[-1] != "":
                out.append("")
            out.append(s)
            if out and out[-1] != "":
                out.append("")
            continue
        out.append(s)
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return re.sub(r"^\*\*Memorandum\*\*\n+", "", text)


# ---------------------------------------------------------------------------
# Job checkpoint store
# ---------------------------------------------------------------------------


class Job:
    """A run's directory: atomic stage artifacts under one folder."""

    ARTIFACTS = {
        "input": "0_input.txt",
        "clean": "1_cleaned.txt",
        "facts": "2_facts.json",
        "assignments_kept": "2_assignments_kept.json",
        "assignments_dropped": "2_assignments_dropped.json",
        "draft": "3_draft.md",
        "critique": "3_critique.md",
        "memo": "3_memo.md",
        "result": "4_result.txt",
    }

    def __init__(self, root: str | Path, job_id: str | None = None):
        self.root = Path(root).expanduser()
        self.id = job_id or date.today().strftime("%Y%m%d") + "-meeting"
        self.dir = self.root / self.id
        self.dir.mkdir(parents=True, exist_ok=True)

    def path(self, artifact: str) -> Path:
        return self.dir / self.ARTIFACTS[artifact]

    def write(self, artifact: str, text: str):
        p = self.path(artifact)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, p)

    def read(self, artifact: str) -> str:
        return self.path(artifact).read_text(encoding="utf-8")

    def has(self, artifact: str) -> bool:
        return self.path(artifact).is_file()


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------


class PipelineError(RuntimeError):
    pass


class Pipeline:
    def __init__(self, cfg: dict, status=None):
        self.cfg = cfg
        self.status = status or (lambda msg: None)
        t = cfg.get("tuning") or {}
        self.extract_char_limit = int(t.get("holistic_extract_char_limit", 220000))
        self.section_chars = int(t.get("section_chars", 8000))
        self.section_overlap = int(t.get("section_overlap", 800))
        self.transcript_char_cap = int(t.get("transcript_char_cap", 220000))
        self.enable_clean = bool(t.get("enable_clean", True))
        self.enable_critique = bool(t.get("enable_critique", True))
        a = cfg.get("authoring") or {}
        self.attorney_name = str(a.get("attorney_name") or "")
        self.prompts = P.PromptSet(a.get("prompts_dir") or None)
        self.memo_prompt = self._read_required(a.get("memo_prompt"), "authoring.memo_prompt")
        self.example_memo = self._read_optional(a.get("example_memo"))

    @staticmethod
    def _read_required(path, name):
        if not path:
            raise PipelineError(f"config missing {name}")
        p = Path(path).expanduser()
        if not p.is_file():
            raise PipelineError(f"{name} not found at {p}")
        text = p.read_text(encoding="utf-8").strip()
        if not text:
            raise PipelineError(f"{name} is empty")
        return text

    @staticmethod
    def _read_optional(path):
        if not path:
            return ""
        p = Path(path).expanduser()
        return p.read_text(encoding="utf-8").strip() if p.is_file() else ""

    def _llm(self, stage: str, system: str, user: str, json_mode=False) -> str:
        client = LLMClient(stage_settings(self.cfg, stage))
        return client.chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            json_mode=json_mode,
        )

    # ---- stages ---------------------------------------------------------------

    def stage_clean(self, job: Job, transcript: str, today: str) -> str:
        if self.enable_clean:
            self.status("Pass 1/4 - cleaning transcript, resolving speakers...")
            cleaned = self._llm("clean", P.SYS_CLEAN, self.prompts.clean_prompt(transcript, today, self.attorney_name))
        else:
            cleaned = transcript
        cleaned = cap_text(cleaned, self.transcript_char_cap)
        job.write("clean", cleaned)
        return cleaned

    def stage_extract(self, job: Job, cleaned: str):
        self.status("Pass 2/4 - extracting facts...")
        if len(cleaned) <= self.extract_char_limit:
            self.status("Pass 2/4 - full transcript, single pass...")
            merged = parse_json(
                self._llm(
                    "extract",
                    P.SYS_ANALYST,
                    self.prompts.keys_spec
                    + "\n\n"
                    + self.prompts.scope_block(cleaned)
                    + "\nCLEANED TRANSCRIPT:\n\n"
                    + cleaned,
                    json_mode=True,
                )
            )
        else:
            chunks = split_sections(cleaned, self.section_chars, self.section_overlap)
            merged = None
            for i, chunk in enumerate(chunks, 1):
                self.status(f"Pass 2/4 - section {i}/{len(chunks)}...")
                raw = self._llm(
                    "extract",
                    P.SYS_ANALYST,
                    self.prompts.keys_spec
                    + "\n\n"
                    + self.prompts.scope_block(cleaned)
                    + f"\nTRANSCRIPT SECTION ({i}/{len(chunks)}):\n\n"
                    + chunk,
                    json_mode=True,
                )
                merged = merge_facts(merged, parse_json(raw) or {"unparsed_sections": [raw]})
        kept, dropped = verify_assignments(merged, cleaned)
        job.write("facts", json.dumps(merged, indent=2, ensure_ascii=False))
        job.write("assignments_kept", json.dumps(kept, indent=2, ensure_ascii=False))
        job.write("assignments_dropped", json.dumps(dropped, indent=2, ensure_ascii=False))
        return merged, kept, dropped

    def stage_draft(self, job: Job, cleaned: str, merged: dict, kept: list, today: str) -> str:
        self.status("Pass 3/4 - drafting memorandum...")
        facts = json.dumps(merged, indent=2, ensure_ascii=False)
        sys_draft = (
            self.memo_prompt
            + self.prompts.style_block(self.example_memo)
            + self.prompts.draft_note()
        )
        # One shared prefix across draft/critique/revise so llama.cpp-family
        # prefix KV caches carry across all three calls.
        shared_prefix = (
            f"Today's date is {today}.\n\n"
            + self.prompts.scope_block(cleaned)
            + "\n"
            + self.prompts.assignments_block(kept)
            + f"\nEXTRACTED FACTS (JSON):\n{facts}\n\n"
            "CLEANED TRANSCRIPT (authoritative; facts are a convenience index):\n\n"
            + cleaned
        )
        draft = self._llm(
            "draft",
            sys_draft,
            shared_prefix + "\n\nTASK: write the memorandum now, following "
            "the required structure exactly.",
        )
        job.write("draft", draft)
        memo = draft
        if self.enable_critique:
            self.status("Pass 3/4 - auditing draft against transcript...")
            critique = self._llm("critique", sys_draft, shared_prefix + self.prompts.critique_tail(draft))
            job.write("critique", critique)
            if "no issues" not in critique.lower():
                self.status("Pass 3/4 - correcting memorandum...")
                memo = self._llm("revise", sys_draft, shared_prefix + self.prompts.revise_tail(draft, critique))
        memo = plain(memo)
        memo = add_present_line(memo, facts)
        job.write("memo", memo)
        return memo

    def stage_deliver(self, job: Job, memo: str, today: str, facts=None,
                      dry_run=False, email_to=None) -> dict:
        from .docx import build_docx
        from .mailer import send_memo

        d = self.cfg.get("delivery") or {}
        client, raw = memo_header_facts(memo)
        if client == "the client":
            client = client_from_facts(facts) or client
        m_date = long_date(raw, today)
        iso = iso_date(raw, today)
        surname = client.split()[-1] if " " in client and client != "the client" else "Client"
        prefix = str(d.get("doc_name_prefix") or "Meeting Memo").strip()
        out_name = f"{prefix} - {surname} - {iso}.docx"
        docx_path = job.dir / out_name
        self.status("Pass 4/4 - building the Word document...")
        build_docx(
            memo,
            str(d.get("docx_template") or ""),
            str(docx_path),
            title=f"{prefix} - {client}",
        )
        result = {"docx": str(docx_path), "client": client, "date": m_date, "sent": False}
        if dry_run:
            self.status("dry run: email skipped")
            return result
        self.status("Pass 4/4 - sending the email...")
        tx = None
        if bool(d.get("include_transcript")):
            cand = job.dir / "0_input.txt"
            if cand.is_file():
                tx = str(cand)
        result["sent"] = send_memo(
            self.cfg, memo_docx=str(docx_path), out_name=out_name,
            client=client, m_date=m_date, to_override=email_to,
            transcript_path=tx,
            transcript_name=f"Transcript - {surname} - {iso}.txt",
        )
        return result

    # ---- orchestration ----------------------------------------------------------

    def run(self, transcript: str, job: Job, today: str | None = None,
            from_stage: str = "clean", to_stage: str = "deliver",
            dry_run=False, email_to=None) -> dict:
        if from_stage not in STAGES or to_stage not in STAGES:
            raise PipelineError(f"stages are {STAGES}")
        if STAGES.index(from_stage) > STAGES.index(to_stage):
            raise PipelineError("--from-stage after --to-stage")
        today = today or date.today().isoformat()
        transcript = transcript.strip()
        if len(transcript) < 300:
            raise PipelineError(
                "transcript too short (<300 chars) - empty or unreadable input"
            )
        job.write("input", transcript)
        first = STAGES.index(from_stage)
        out: dict = {"job": str(job.dir)}

        if first <= STAGES.index("clean"):
            cleaned = self.stage_clean(job, transcript, today)
        else:
            cleaned = job.read("clean")

        if first <= STAGES.index("extract"):
            merged, kept, dropped = self.stage_extract(job, cleaned)
        else:
            merged = json.loads(job.read("facts"))
            kept = json.loads(job.read("assignments_kept"))
            dropped = json.loads(job.read("assignments_dropped"))
        out["dropped_assignments"] = len(dropped)

        if STAGES.index(to_stage) < STAGES.index("draft"):
            return out
        memo = (
            self.stage_draft(job, cleaned, merged, kept, today)
            if first <= STAGES.index("draft")
            else job.read("memo")
        )

        if STAGES.index(to_stage) < STAGES.index("deliver"):
            return out
        out.update(self.stage_deliver(job, memo, today, facts=merged,
                                      dry_run=dry_run, email_to=email_to))
        job.write(
            "result",
            json.dumps({k: v for k, v in out.items()}, indent=2, ensure_ascii=False),
        )
        return out
