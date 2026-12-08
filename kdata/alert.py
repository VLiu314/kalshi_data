"""Email alerts over plain SMTP (same settings as investr_data's 13f_tracker emailer).

    python -m kdata.alert "Subject" [body-file]

Environment: SMTP_HOST (e.g. smtp.gmail.com), SMTP_PORT (587 = STARTTLS, 465 = SSL), SMTP_USER, SMTP_PASSWORD,
EMAIL_TO (comma-separated), EMAIL_FROM (defaults to SMTP_USER). Without them it logs and exits 0, so a missing
email setup never turns a run red.
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path

log = logging.getLogger("alert")

REQUIRED = ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "EMAIL_TO")


def configured() -> bool:
    return all((os.environ.get(k) or "").strip() for k in REQUIRED)


def compose(subject: str, body: str, html: str | None = None) -> EmailMessage:
    """Plain-text message, with an HTML alternative when `html` is given."""
    msg = EmailMessage()
    msg["Subject"] = subject[:180]
    msg.set_content(body)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def send(msg: EmailMessage, smtp=smtplib) -> bool:
    if not configured():
        log.warning("email not configured (need %s); skipping", ", ".join(REQUIRED))
        return False
    host = os.environ["SMTP_HOST"].strip()
    port = int(os.environ.get("SMTP_PORT") or 587)
    user = os.environ["SMTP_USER"].strip()
    msg["From"] = (os.environ.get("EMAIL_FROM") or user).strip()
    msg["To"] = ", ".join(a.strip() for a in os.environ["EMAIL_TO"].split(",") if a.strip())
    ctx = ssl.create_default_context()
    if port == 465:
        with smtp.SMTP_SSL(host, port, context=ctx, timeout=60) as s:
            s.login(user, os.environ["SMTP_PASSWORD"])
            s.send_message(msg)
    else:
        with smtp.SMTP(host, port, timeout=60) as s:
            s.starttls(context=ctx)
            s.login(user, os.environ["SMTP_PASSWORD"])
            s.send_message(msg)
    log.info("alert email sent")
    return True


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        print(__doc__)
        return 2
    body = Path(argv[1]).read_text() if len(argv) > 1 and Path(argv[1]).exists() else ""
    send(compose(argv[0], body or argv[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
