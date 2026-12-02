"""
services/email_service.py
-------------------------
Envía los resúmenes semanales por correo (SMTP). Con Gmail usa una
"contraseña de aplicación" (ver README), no tu contraseña normal.
"""

import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from config import settings


def send_email(subject: str, html: str, text: str = "", to: str | None = None) -> str:
    """Envía un correo (HTML + texto) por SMTP con tu misma contraseña de aplicación.
    Devuelve "" si salió bien o el mensaje de error."""
    to = to or settings.REPORT_EMAIL_TO or settings.EMAIL_ADDRESS
    if not (settings.EMAIL_ADDRESS and settings.EMAIL_APP_PASSWORD and to):
        return "Correo no configurado (EMAIL_ADDRESS / EMAIL_APP_PASSWORD)."
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{settings.ASSISTANT_NAME} <{settings.EMAIL_ADDRESS}>"
    msg["To"] = to
    msg.attach(MIMEText(text or "Abre este correo en un cliente con HTML.", "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))
    try:
        ctx = ssl.create_default_context()
        if settings.SMTP_PORT == 587:
            with smtplib.SMTP(settings.SMTP_SERVER, 587, timeout=20) as s:
                s.starttls(context=ctx)
                s.login(settings.EMAIL_ADDRESS, settings.EMAIL_APP_PASSWORD)
                s.sendmail(settings.EMAIL_ADDRESS, [to], msg.as_string())
        else:
            with smtplib.SMTP_SSL(settings.SMTP_SERVER, settings.SMTP_PORT,
                                  context=ctx, timeout=20) as s:
                s.login(settings.EMAIL_ADDRESS, settings.EMAIL_APP_PASSWORD)
                s.sendmail(settings.EMAIL_ADDRESS, [to], msg.as_string())
        return ""
    except Exception as e:
        return f"No pude enviar el correo: {e}"
