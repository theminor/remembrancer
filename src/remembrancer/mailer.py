"""Memo email delivery (pure Python; mirrors the production guarantee that
an email without a verified attachment cannot happen).

SMTP + recipients come from config (delivery.*); the password is expanded
from the environment. The attachment is embedded from bytes read back off
disk after the docx builder's own validity check.
"""
from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate


def send_memo(cfg: dict, memo_docx: str, out_name: str, client: str,
              m_date: str, to_override: str | None = None,
              transcript_path: str | None = None,
              transcript_name: str | None = None) -> dict:
    d = cfg.get("delivery") or {}
    smtp = d.get("smtp") or {}
    host = str(smtp.get("host") or "")
    port = int(smtp.get("port") or 587)
    user = str(smtp.get("user") or "")
    password = str(smtp.get("password") or "")
    to = (to_override or ",".join(d.get("email_to") or [])).strip()
    if not to:
        raise RuntimeError("no recipients configured (delivery.email_to) and none given")
    if not (host and user and password):
        raise RuntimeError(
            "delivery.smtp incomplete - host/user/password required "
            "(password via ${REM_SMTP_PASSWORD})"
        )
    if not os.path.isfile(memo_docx):
        raise RuntimeError(f"attachment vanished: {memo_docx}")
    with open(memo_docx, "rb") as fh:
        data = fh.read()
    if len(data) < 4000 or not data.startswith(b"PK\x03\x04"):
        raise RuntimeError(f"attachment is not a valid .docx ({len(data)} bytes)")

    msg = EmailMessage()
    sender_name = str(d.get("sender_name") or "Remembrancer")
    msg["From"] = f"{sender_name} <{user}>"
    msg["To"] = to
    subject = str(d.get("email_subject") or "{surname} - Meeting Memo - {m_date}")
    surname = client.split()[-1] if " " in client and client != "the client" else "Client"
    msg["Subject"] = subject.replace("{surname}", surname).replace(
        "{client}", client
    ).replace("{m_date}", m_date)
    msg["Date"] = formatdate(localtime=True)
    body = str(
        d.get("email_body")
        or "Please find attached the meeting memo for {client} dated {m_date}."
    )
    msg.set_content(body.replace("{client}", client).replace("{m_date}", m_date))
    msg.add_attachment(
        data,
        maintype="application",
        subtype="vnd.openxmlformats-officedocument.wordprocessingml.document",
        filename=out_name,
    )
    # optional plain-text second attachment (delivery.include_transcript):
    # the speaker-tagged transcript exactly as the pipeline saved it
    if transcript_path:
        with open(transcript_path, "r", encoding="utf-8", errors="replace") as fh:
            tx = fh.read()
        if tx.strip():
            msg.add_attachment(tx.encode("utf-8"), maintype="text",
                               subtype="plain",
                               filename=transcript_name or "transcript.txt")
    with smtplib.SMTP(host, port, timeout=120) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(user, password)
        refused = s.send_message(msg)
    if refused:
        raise RuntimeError(f"SMTP refused recipient(s) {refused}; document at {memo_docx}")
    return {"to": to, "subject": msg["Subject"], "attachment": out_name}


def send_notice(cfg: dict, subject: str, body: str,
                to_override: str | None = None) -> dict:
    """Plain-text operational notice (watcher failures etc.) on the same
    SMTP config as memo delivery."""
    d = cfg.get("delivery") or {}
    smtp = d.get("smtp") or {}
    host = str(smtp.get("host") or "")
    port = int(smtp.get("port") or 587)
    user = str(smtp.get("user") or "")
    password = str(smtp.get("password") or "")
    to = (to_override
          or ",".join(x for x in ((cfg.get("delivery") or {})
                                  .get("failure_email_to") or []) if x)
          or ",".join((cfg.get("delivery") or {}).get("email_to") or [])).strip()
    if not to or not (host and user and password):
        raise RuntimeError("send_notice: recipients or delivery.smtp incomplete")
    msg = EmailMessage()
    sender_name = str(d.get("sender_name") or "Remembrancer")
    msg["From"] = f"{sender_name} <{user}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg.set_content(body)
    with smtplib.SMTP(host, port, timeout=120) as s:
        s.starttls(context=ssl.create_default_context())
        s.login(user, password)
        refused = s.send_message(msg)
    if refused:
        raise RuntimeError(f"SMTP refused notice recipient(s) {refused}")
    return {"to": to, "subject": subject}
