"""Plain-text mail over SMTP (stdlib). Only password reset sends mail."""

import asyncio
import smtplib
import ssl
from email.message import EmailMessage

from .config import settings


def _send(to: str, subject: str, body: str) -> None:
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = settings.SMTP_FROM, to, subject
    message.set_content(body)
    context = ssl.create_default_context()
    if settings.SMTP_PORT == 465:
        smtp: smtplib.SMTP = smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30, context=context)
    else:
        smtp = smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=30)
    with smtp:
        if settings.SMTP_PORT != 465:
            smtp.starttls(context=context)
        smtp.login(settings.SMTP_USER, settings.SMTP_PASSWORD.get_secret_value())
        smtp.send_message(message)


async def send_email(to: str, subject: str, body: str) -> None:
    await asyncio.to_thread(_send, to, subject, body)
