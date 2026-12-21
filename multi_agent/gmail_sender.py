"""
multi_agent/gmail_sender.py
----------------------------
Sends the DQR completion report via Gmail using the Anthropic MCP
Gmail connector. The recipient is read from RECIPIENT_EMAIL in .env.

Uses the OpenAI-compatible API with the gmail MCP server injected,
following the same pattern as the rest of the agent stack.
"""

from __future__ import annotations

import json
import httpx

from config import get_logger, settings, get_model

logger = get_logger(__name__)

GMAIL_MCP_URL = "https://gmailmcp.googleapis.com/mcp/v1"
RECIPIENT_EMAIL = settings.recipient_email


def send_report_email(
    subject: str,
    html_body: str,
    plain_body: str,
) -> bool:
    """
    Send the DQR report email via Gmail MCP.

    Returns True if sent successfully, False otherwise.
    """
    logger.info("Sending DQR report email to %s", RECIPIENT_EMAIL)

    prompt = (
        f"Please send an email with the following details:\n"
        f"To: {RECIPIENT_EMAIL}\n"
        f"Subject: {subject}\n"
        f"Body (HTML):\n{html_body}\n\n"
        f"Plain text alternative:\n{plain_body}"
    )

    try:
        response = httpx.post(
            "https://api.openai.com/v1/messages"
            if not settings.openai_api_base
            else f"{settings.openai_api_base.rstrip('/')}/messages",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {settings.openai_api_key}",
            },
            json={
                "model": get_model(settings),
                "max_tokens": 1024,
                "messages": [
                    {"role": "user", "content": prompt}
                ],
                "mcp_servers": [
                    {
                        "type": "url",
                        "url": GMAIL_MCP_URL,
                        "name": "gmail-mcp",
                    }
                ],
            },
            timeout=60.0,
        )

        if response.status_code == 200:
            logger.info("Email sent successfully")
            return True
        else:
            logger.error(
                "Email send failed: status=%d body=%s",
                response.status_code,
                response.text[:300],
            )
            return False

    except Exception as exc:
        logger.exception("Email send raised exception: %s", exc)
        return False


def build_email_subject(job_id: str, activity_name: str, verdict: str) -> str:
    verdict_prefix = {
        "PASS": "✅ PASS",
        "NEEDS_REVISION": "⚠️ NEEDS REVIEW",
        "MAX_ITERATIONS": "🔴 ACTION REQUIRED",
    }.get(verdict, "DQR Complete")

    return f"[DQR Agent] {verdict_prefix} — {activity_name} ({job_id[:8]})"
