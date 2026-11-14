"""Letterhead DOCX builder (pure Python, no LLM).

Opens the user's letterhead template with python-docx, appends the memo,
and applies deterministic typography (per the attorney's house style):

- a leading "Memorandum" line renders as a centered bold title;
- short Title Case heading lines (Key Drafting Data, Meeting Summary,
  Open Items, Contact Information, ...) render bold with generous space
  before and none of the justification of body text;
- body paragraphs are fully justified;
- '- ' bullets map to the List Bullet style when the template defines
  it, otherwise stay as plain lines; inline **bold** spans become bold
  runs.

The template is user data (config delivery.docx_template); nothing ships
in the repo.
"""
from __future__ import annotations

import os
import re

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt

_BOLD_SPAN = re.compile(r"\*\*(.+?)\*\*")

# lines that are structurally headers of the memo header block, not sections
_META_LINE = re.compile(
    r"^(To|From|Date|Re|Cc|Bcc|Present|AI Disclaimer):", re.IGNORECASE)
# short all-Title-Case line with no sentence punctuation -> section heading
_HEADING = re.compile(r"^(?:[A-Z][A-Za-z'&]*(?:\s+[A-Z][A-Za-z'&]*){0,4})$")
# fallback: known section names even if casing drifts
_KNOWN_SECTIONS = {
    "key drafting data", "meeting summary", "open items", "client homework",
    "next steps", "action items", "contact information", "discussion",
    "background", "recommendations",
}


def _is_section_heading(s: str) -> bool:
    if _META_LINE.match(s) or len(s) > 50 or s.endswith((".", ":", ",", ";")):
        return False
    return s.lower() in _KNOWN_SECTIONS or bool(_HEADING.match(s))


def _add_runs(paragraph, text: str):
    pos = 0
    for m in _BOLD_SPAN.finditer(text):
        if m.start() > pos:
            paragraph.add_run(text[pos : m.start()])
        paragraph.add_run(m.group(1)).bold = True
        pos = m.end()
    if pos < len(text):
        paragraph.add_run(text[pos:])


def _has_style(doc: Document, name: str) -> bool:
    try:
        return any(s.name == name for s in doc.styles)
    except Exception:
        return False


def build_docx(memo_markdown: str, template_path: str, out_path: str,
               title: str | None = None) -> str:
    if not template_path or not os.path.isfile(template_path):
        raise FileNotFoundError(
            f"letterhead template not found at {template_path!r}; set "
            f"delivery.docx_template in your config (~/.remembrancer/config.yaml)"
        )
    doc = Document(template_path)
    bullet = "List Bullet" if _has_style(doc, "List Bullet") else None

    lines = memo_markdown.splitlines()
    placed_title = False
    prev_blank = True  # document start counts as a break
    section = ""        # lowercase text of the last heading seen
    for line in lines:
        s = line.strip()
        if not s:
            prev_blank = True
            continue

        # one centered bold title at the very top of the memo
        if not placed_title and s.lower() == "memorandum":
            p = doc.add_paragraph()
            run = p.add_run("MEMORANDUM" if s.isupper() else s)
            run.bold = True
            run.font.size = Pt(14)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_after = Pt(12)
            placed_title = True
            prev_blank = False
            continue

        # memo header block: bold label + tab to a fixed stop so the values
        # form a clean column (hanging indent keeps wrapped lines aligned)
        mm = _META_LINE.match(s)
        if mm and placed_title:
            label = mm.group(1) + ":"
            rest = s[mm.end():].strip()
            p = doc.add_paragraph()
            pf = p.paragraph_format
            pf.left_indent = Inches(1.9)
            pf.first_line_indent = Inches(-1.9)
            pf.tab_stops.add_tab_stop(Inches(1.9))
            p.add_run(label).bold = True
            p.add_run("\t")
            _add_runs(p, rest)
            prev_blank = False
            continue

        if s.startswith("- ") and bullet:
            p = doc.add_paragraph(style=bullet)
            _add_runs(p, s[2:].strip())
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            prev_blank = False
            continue

        if _is_section_heading(s) and (prev_blank or placed_title):
            p = doc.add_paragraph()
            run = p.add_run(s)
            run.bold = True
            p.paragraph_format.space_before = Pt(14)
            p.paragraph_format.space_after = Pt(4)
            p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            section = s.lower()
            prev_blank = False
            continue

        p = doc.add_paragraph()
        _add_runs(p, s)
        # house style: full justification for everything but the title;
        # single-line paragraphs are visually unaffected
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        # the prose section gets real paragraph spacing (the template's
        # Normal style carries none); other sections stay tight by design
        if section == "meeting summary":
            p.paragraph_format.space_after = Pt(11)
        prev_blank = False

    if title:
        doc.core_properties.title = title
    os.makedirs(os.path.dirname(str(out_path)) or ".", exist_ok=True)
    doc.save(out_path)
    with open(out_path, "rb") as fh:
        head = fh.read(4)
        size = os.path.getsize(out_path)
    if size < 4096 or not head.startswith(b"PK\x03\x04"):
        raise RuntimeError(f"generated file is not a valid .docx ({size} bytes)")
    return out_path
