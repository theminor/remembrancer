"""Letterhead DOCX builder (pure Python, no LLM).

Opens the user's letterhead template with python-docx, appends the memo,
and re-styles the plain memo text the way the production pipeline's Word
step did: short Title Case heading lines arrive as **bold** lines from
pipeline.memo_to_markdown and render as bold paragraphs; '- ' bullets map
to the List Bullet style when the template defines it, otherwise stay as
plain lines; inline **bold** spans become bold runs.

The template is user data (config delivery.docx_template); nothing ships
in the repo.
"""
from __future__ import annotations

import os
import re

from docx import Document

_BOLD_SPAN = re.compile(r"\*\*(.+?)\*\*")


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
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if s.startswith("- ") and bullet:
            p = doc.add_paragraph(style=bullet)
            _add_runs(p, s[2:].strip())
            continue
        p = doc.add_paragraph()
        _add_runs(p, s)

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
