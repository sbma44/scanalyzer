"""
Email notifications via SMTP (works with Gmail app passwords).
Uses Python's built-in smtplib — no external mail daemon required.
"""
from __future__ import annotations

import logging
import smtplib
import textwrap
from email.mime.text import MIMEText

from .config import settings

log = logging.getLogger(__name__)


def send_failure_email(
    filename: str,
    retry_count: int,
    max_retries: int,
    error_message: str,
    doc_id: int,
) -> None:
    """
    Send a failure notification email.  Silently skips if email is not
    configured (smtp_user / smtp_password / notify_email not set).
    """
    subject = f"[scanalyzer] Failed to process '{filename}'"

    if retry_count >= max_retries:
        header = f"Document processing has permanently FAILED after {retry_count} attempt(s)."
        footer = "Manual intervention required — check the error folder."
    else:
        header = (
            f"Document processing failed (attempt {retry_count} of {max_retries}).\n"
            f"It will be retried automatically."
        )
        footer = "No action needed unless this keeps recurring."

    body = textwrap.dedent(f"""
        {header}

        File:        {filename}
        Database ID: {doc_id}
        Attempts:    {retry_count} / {max_retries}

        Error:
        {error_message}

        {footer}
    """).strip()

    _send(subject, body, log_level=logging.WARNING)


def send_success_summary(
    filename: str,
    output_filename: str,
    category: str,
    description: str,
    detected_date: str | None,
    family_members: list[str],
) -> None:
    """Send a success notification, or log to console if email is not configured."""
    subject = f"[scanalyzer] Processed '{filename}'"
    members_str = ", ".join(family_members) if family_members else "—"

    body = textwrap.dedent(f"""
        Document successfully processed.

        Original:   {filename}
        Output:     {output_filename}
        Category:   {category}
        Description:{description}
        Date:       {detected_date or '(not detected)'}
        Members:    {members_str}
    """).strip()

    _send(subject, body, log_level=logging.INFO)


def _send(subject: str, body: str, log_level: int = logging.INFO) -> None:
    if not settings.email_enabled:
        log.log(log_level, "[notification] %s\n%s", subject, body)
        return

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = settings.smtp_user
    msg["To"] = settings.notify_email

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.sendmail(settings.smtp_user, [settings.notify_email], msg.as_string())
        log.info("Notification email sent to %s: %s", settings.notify_email, subject)
    except Exception as exc:
        # Never let email failure crash the main processing loop
        log.error("Failed to send notification email: %s", exc)
