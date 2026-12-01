"""Account schemas: signup, signin, password reset and account changes."""

import datetime
import re
import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, field_validator


class SignupRequest(BaseModel):
    """Request body for user signup."""

    email: EmailStr
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        byte_len = len(v.encode("utf-8"))
        if byte_len < 8:
            raise ValueError("password must be at least 8 characters")
        if byte_len > 72:
            raise ValueError("password must be at most 72 bytes")

        score = sum(
            [
                bool(re.search(r"[a-z]", v)),
                bool(re.search(r"[A-Z]", v)),
                bool(re.search(r"\d", v)),
                bool(re.search(r"[^A-Za-z0-9]", v)),
            ]
        )

        if score < 3:
            raise ValueError("password must contain at least 3 of: lowercase, uppercase, digit, special character")

        return v


class SigninRequest(BaseModel):
    """Request body for user signin."""

    email: str
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.strip().lower()


class UserResponse(BaseModel):
    """Public representation of a user; never exposes the password hash."""

    id: uuid.UUID
    email: str
    created_at: datetime.datetime

    model_config = ConfigDict(from_attributes=True)


class ForgotPasswordRequest(BaseModel):
    """Request body for password reset email."""

    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()


class ResetPasswordRequest(BaseModel):
    """Request body for resetting password with token."""

    token: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        byte_len = len(v.encode("utf-8"))
        if byte_len < 8:
            raise ValueError("password must be at least 8 characters")
        if byte_len > 72:
            raise ValueError("password must be at most 72 bytes")

        score = sum(
            [
                bool(re.search(r"[a-z]", v)),
                bool(re.search(r"[A-Z]", v)),
                bool(re.search(r"\d", v)),
                bool(re.search(r"[^A-Za-z0-9]", v)),
            ]
        )

        if score < 3:
            raise ValueError("password must contain at least 3 of: lowercase, uppercase, digit, special character")

        return v


class UpdateEmailRequest(BaseModel):
    """Request body for updating the authenticated user's email."""

    email: EmailStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.lower()


class ChangePasswordRequest(BaseModel):
    """Request body for changing the authenticated user's password."""

    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        byte_len = len(v.encode("utf-8"))

        if byte_len < 8:
            raise ValueError("password must be at least 8 characters")

        if byte_len > 72:
            raise ValueError("password must be at most 72 bytes")

        score = sum(
            [
                bool(re.search(r"[a-z]", v)),
                bool(re.search(r"[A-Z]", v)),
                bool(re.search(r"\d", v)),
                bool(re.search(r"[^A-Za-z0-9]", v)),
            ]
        )

        if score < 3:
            raise ValueError("password must contain at least 3 of: lowercase, uppercase, digit, special character")

        return v


class DeleteAccountRequest(BaseModel):
    """Request body for deleting the authenticated user's account."""

    password: str
