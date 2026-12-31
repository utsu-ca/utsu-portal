"""Shared credential names and sign-in flow for local test runners."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

DEV_DOMAIN = "dev-local.test"
DEV_ADMIN_EMAIL = f"devadmin@{DEV_DOMAIN}"
OTP_RE = re.compile(r"\bcode is (\d{6})\b")

T = TypeVar("T")


@dataclass(frozen=True)
class DevCredentialNames:
    domain: str = DEV_DOMAIN

    @property
    def admin_email(self) -> str:
        return f"devadmin@{self.domain}"

    def role_email(self, role: str) -> str:
        role = role.strip().lower()
        if not role or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", role):
            raise ValueError("role must contain only lowercase letters, digits, underscores, or hyphens")
        return f"{role}@{self.domain}"

    def applicant_email(self, number: int) -> str:
        if not 1 <= number <= 3:
            raise ValueError("development applicant number must be from 1 to 3")
        return f"applicant+{number}@{self.domain}"


class CredentialHandler:
    """Transport-neutral email-code sign-in shared by test runners."""

    def __init__(self, names: DevCredentialNames | None = None) -> None:
        self.names = names or DevCredentialNames()

    def sign_in(
        self,
        email: str,
        request_code: Callable[[str], None],
        read_code: Callable[[str], str],
        exchange_code: Callable[[str, str], T],
    ) -> T:
        if not email or "@" not in email:
            raise ValueError("email must be a non-empty address")
        request_code(email)
        code = read_code(email)
        if not re.fullmatch(r"\d{6}", code):
            raise ValueError("sign-in code must contain exactly six digits")
        return exchange_code(email, code)


def otp_from_text(text: str) -> str | None:
    match = OTP_RE.search(text)
    return match.group(1) if match else None
