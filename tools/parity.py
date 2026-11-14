#!/usr/bin/env python3
"""Golden-recording parity harness.

Runs the pipeline over fixture directories and reports structural fidelity
against a previously-accepted memo. Fixtures live OUTSIDE this repo (they
contain confidential meeting data): each fixture dir holds input.txt and
expected_memo.md. Nothing written here copies fixture content into the repo.

Metrics per pair:
  fact_recall    % of numbers and recurring proper nouns from the expected
                 memo that also appear in the generated memo
  checklist      bullet/line counts of to-do sections (expected vs actual)
  contamination  forbidden tokens present in the generated memo (want none)
  dropped        assignments removed by the quote verifier

Usage:
  python tools/parity.py --fixtures ~/.remembrancer/fixtures/golden \
      [--only slug,slug] [--forbid forbidden_tokens.txt] [--out report.json]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from remembrancer.config import load_config          # noqa: E402
from remembrancer.pipeline import Job, Pipeline      # noqa: E402

NUM = re.compile(
    r"\$\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|billion|thousand))?|\b\d+(?:\.\d+)?\s?%|\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d[\d,]{2,}\b"
)
PROP = re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,}){0,3}\b")
STOP = {
    "Key Drafting Data", "Open Items", "Meeting Summary", "Memorandum",
    "AI Disclaimer", "This Memorandum", "The Memorandum", "Meeting With",
    "Power Of Attorney", "Health Care", "Social Security", "Internal Revenue",
    # sentence-initial function words that PROP miscounts as proper nouns
    "She", "For", "Client", "Clients", "The Client", "The Clients",
    "His", "Her", "Their", "Our", "We", "They", "This Meeting",
}


def expected_tokens(memo: str):
    # NUM can capture sentence punctuation glued to the number ("$1,800,");
    # strip it so substring matching against our memo is fair
    nums = {n.rstrip(".,;:") for n in NUM.findall(memo)}
    props = {}
    for m in PROP.findall(memo):
        t = re.sub(r"\s+", " ", m).strip()
        if t in STOP:
            continue
        props[t] = props.get(t, 0) + 1
    # recurring proper nouns only (2+ mentions) - one-off header phrases are noisy
    prop_set = {t for t, c in props.items() if c >= 2}
    return nums, prop_set


def checklist_lines(memo: str):
    out, in_list = [], False
    for line in memo.splitlines():
        s = line.strip()
        if s.lower().startswith(("open items", "client homework", "next steps", "action items")):
            in_list = True
            continue
        if s.startswith(("#", "**")) and in_list and not s.strip("*# ").lower().startswith(("open", "client", "next", "action")):
            in_list = False
        if in_list and re.match(r"^[-\u2022\[\] xX]\s+\S", s):
            out.append(s)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixtures", required=True)
    ap.add_argument("--config", default=None)
    ap.add_argument("--only", default="", help="comma-separated slugs")
    ap.add_argument("--forbid", default=None, help="file of forbidden tokens, one/line")
    ap.add_argument("--out", default=None, help="write JSON report here")
    a = ap.parse_args()

    cfg = load_config(a.config)
    forbid = []
    if a.forbid:
        forbid = [t.strip() for t in Path(a.forbid).read_text().splitlines() if t.strip()]
    only = {s.strip() for s in a.only.split(",") if s.strip()}

    report = []
    for d in sorted(Path(a.fixtures).expanduser().iterdir()):
        if not (d / "input.txt").is_file() or not (d / "expected_memo.md").is_file():
            continue
        if only and d.name not in only:
            continue
        transcript = (d / "input.txt").read_text(encoding="utf-8", errors="replace")
        expected = (d / "expected_memo.md").read_text(encoding="utf-8", errors="replace")
        # backfilled fixtures: use the ORIGINAL run date as "today" so memo
        # dates match the accepted memo (v7 dated memos by run date)
        run_date = None
        mp = d / "meta.json"
        if mp.is_file():
            try:
                run_date = str(json.loads(mp.read_text()).get("created", ""))[:10] or None
            except Exception:
                pass
        job = Job(Path.home() / ".remembrancer/jobs/parity", job_id=d.name)
        pipe = Pipeline(cfg, status=lambda m: print(m, file=sys.stderr))
        try:
            result = pipe.run(transcript, job, dry_run=True, today=run_date)
            actual = job.read("memo")
        except Exception as e:
            print(f"[{d.name}] ERROR {e}", file=sys.stderr)
            report.append({"slug": d.name, "error": str(e)})
            continue
        nums, props = expected_tokens(expected)
        num_hit = {n for n in nums if n.replace(" ", "") in actual.replace(" ", "")}
        prop_hit = {p for p in props if p in actual}
        banned = [t for t in forbid if t in actual]
        row = {
            "slug": d.name,
            "transcript_chars": len(transcript),
            "num_recall": f"{len(num_hit)}/{len(nums)}",
            "missing_nums": sorted(nums - num_hit),
            "prop_recall": f"{len(prop_hit)}/{len(props)}",
            "missing_props": sorted(props - prop_hit),
            "checklist_expected": len(checklist_lines(expected)),
            "checklist_actual": len(checklist_lines(actual)),
            "dropped_assignments": result.get("dropped_assignments"),
            "contamination": banned,
        }
        report.append(row)
        print(json.dumps(row, ensure_ascii=False))
    if a.out:
        Path(a.out).write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
