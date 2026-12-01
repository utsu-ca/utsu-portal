"""Optional HTTP email service."""

from .models import Base, EmailRecord, EmailRequest, EmailResponse, EmailStatus, EmailStatusResponse
from .service import MailModule, create_mail_app

__all__ = ["Base", "EmailRecord", "EmailRequest", "EmailResponse", "EmailStatus",
           "EmailStatusResponse", "MailModule", "create_mail_app"]
