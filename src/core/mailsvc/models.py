"""Persistence and request models for the standalone mail service."""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, EmailStr, Field, field_validator
from sqlalchemy import Column, String, Integer, DateTime, Enum as SQLEnum
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class EmailStatus(str, Enum):
    """Existing stored states; DEFERRED and FAILED must not be automatically retried."""
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    BOUNCED = "bounced"
    DEFERRED = "deferred"


class EmailRecord(Base):
    """Database record for email tracking and audit."""
    __tablename__ = "emails"

    id = Column(String(36), primary_key=True)
    recipient = Column(String(255), nullable=False, index=True)
    subject = Column(String(255), nullable=False)
    body = Column(String(8192), nullable=False)
    status = Column(SQLEnum(EmailStatus), default=EmailStatus.PENDING, index=True)
    attempt_count = Column(Integer, default=0)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    sent_at = Column(DateTime, nullable=True)
    last_error = Column(String(512), nullable=True)
    context_user_id = Column(String(36), nullable=True, index=True)


class EmailRequest(BaseModel):
    """Request to queue an email."""
    to: EmailStr
    subject: str = Field(max_length=255)
    body: str = Field(max_length=8192)
    template_id: Optional[str] = Field(default=None, max_length=64)
    template_vars: dict[str, str] = Field(default_factory=dict, max_length=20)
    priority: int = Field(default=0, ge=0, le=10)

    @field_validator("template_vars")
    @classmethod
    def limit_template_vars(cls, values: dict[str, str]) -> dict[str, str]:
        if any(len(key) > 64 or len(value) > 1024 for key, value in values.items()):
            raise ValueError("template variable names and values are too long")
        return values


class EmailResponse(BaseModel):
    """Response after queueing an email."""
    email_id: str
    status: EmailStatus
    scheduled_at: datetime


class EmailStatusResponse(BaseModel):
    """Query email delivery status."""
    email_id: str
    status: EmailStatus
    created_at: datetime
    sent_at: Optional[datetime]
    attempt_count: int
