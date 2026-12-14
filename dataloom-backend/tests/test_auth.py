"""Tests for authentication: signup, signin, logout, protected routes, and password reset."""

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from app import models
from app.services.auth_service import create_user, verify_password
from tests.conftest import TEST_USER_PASSWORD


def _signup(client, email, password="Testpassword@123"):
    """Helper: post a signup request."""
    return client.post("/auth/signup", json={"email": email, "password": password})


def _upload(client, name="A's project"):
    """Helper: upload a tiny CSV project and return its id."""
    response = client.post(
        "/projects/upload",
        files={"file": ("test.csv", b"name,age\nAlice,30\n", "text/csv")},
        data={"projectName": name, "projectDescription": "test"},
    )
    assert response.status_code == 200, response.text
    return response.json()["project_id"]


class TestSignup:
    def test_signup_success_sets_cookie(self, anon_client):
        resp = _signup(anon_client, "newuser@test.com")
        assert resp.status_code == 201
        assert "access_token" in resp.headers.get("set-cookie", "")
        body = resp.json()
        assert body["email"] == "newuser@test.com"
        assert "password_hash" not in body

    def test_signup_duplicate_email_returns_409(self, anon_client):
        _signup(anon_client, "dup@test.com")
        resp = _signup(anon_client, "dup@test.com")
        assert resp.status_code == 409

    def test_signup_invalid_email_returns_422(self, anon_client):
        resp = _signup(anon_client, "not-an-email")
        assert resp.status_code == 422

    def test_signup_short_password_returns_422(self, anon_client):
        resp = _signup(anon_client, "shortpw@test.com", password="abc")
        assert resp.status_code == 422

    def test_signup_long_password_returns_422(self, anon_client):
        resp = _signup(anon_client, "longpw@test.com", password="a" * 73)
        assert resp.status_code == 422


class TestSignin:
    def test_signin_success(self, anon_client):
        _signup(anon_client, "signin@test.com", password="MyPassword@123")
        anon_client.cookies.clear()
        resp = anon_client.post("/auth/signin", json={"email": "signin@test.com", "password": "MyPassword@123"})
        assert resp.status_code == 200
        assert "access_token" in resp.headers.get("set-cookie", "")

    def test_signin_wrong_password_returns_401(self, anon_client):
        _signup(anon_client, "wrongpw@test.com", password="correctpw1")
        resp = anon_client.post("/auth/signin", json={"email": "wrongpw@test.com", "password": "badpassword"})
        assert resp.status_code == 401

    def test_signin_unknown_email_returns_401(self, anon_client):
        resp = anon_client.post("/auth/signin", json={"email": "nobody@test.com", "password": "whatever1"})
        assert resp.status_code == 401


class TestCurrentUser:
    def test_me_with_cookie_returns_user(self, client, test_user):
        resp = client.get("/auth/me")
        assert resp.status_code == 200
        body = resp.json()
        assert body["email"] == test_user.email
        assert body["id"] == str(test_user.id)

    def test_me_without_cookie_returns_401(self, anon_client):
        resp = anon_client.get("/auth/me")
        assert resp.status_code == 401

    def test_me_with_garbage_cookie_returns_401(self, anon_client):
        resp = anon_client.get("/auth/me", headers={"Cookie": "access_token=not-a-real-token"})
        assert resp.status_code == 401


class TestProfileManagement:
    def test_update_email_success(self, client, test_user):
        """Should update the authenticated user's email."""
        response = client.patch("/auth/me/email", json={"email": "updated@test.com"})

        assert response.status_code == 200
        body = response.json()
        assert body["email"] == "updated@test.com"
        assert body["id"] == str(test_user.id)

    def test_update_email_requires_auth(self, anon_client):
        """Should reject email updates without authentication."""
        response = anon_client.patch("/auth/me/email", json={"email": "updated@test.com"})

        assert response.status_code == 401

    def test_update_email_duplicate_returns_409(self, client, db):
        """Should reject email updates when another account already uses the email."""
        create_user(db, "existing@test.com", "password123")

        response = client.patch("/auth/me/email", json={"email": "existing@test.com"})

        assert response.status_code == 409

    def test_update_email_invalid_returns_422(self, client):
        """Should reject invalid email format."""
        response = client.patch("/auth/me/email", json={"email": "not-an-email"})

        assert response.status_code == 422

    def test_update_email_normalizes_case(self, client, anon_client):
        """Should store the email lowercase so signin, which lowercases, still finds the account."""
        response = client.patch("/auth/me/email", json={"email": "Updated.User@Test.com"})

        assert response.status_code == 200
        assert response.json()["email"] == "updated.user@test.com"

        signin = anon_client.post(
            "/auth/signin", json={"email": "Updated.User@Test.com", "password": TEST_USER_PASSWORD}
        )
        assert signin.status_code == 200

    def test_update_email_duplicate_differing_in_case_returns_409(self, client, db):
        """Should reject an email that only differs in case from another account's."""
        create_user(db, "existing@test.com", "password123")

        response = client.patch("/auth/me/email", json={"email": "Existing@Test.com"})

        assert response.status_code == 409

    def test_change_password_success(self, client, test_user, db):
        """Should change password when current password is valid."""
        response = client.patch(
            "/auth/me/password",
            json={
                "current_password": "testpassword",
                "new_password": "Newpassword@123",
            },
        )

        assert response.status_code == 200
        assert response.json()["message"] == "Password changed successfully"

        db.refresh(test_user)
        assert verify_password("Newpassword@123", test_user.password_hash)

    def test_change_password_requires_auth(self, anon_client):
        """Should reject password changes without authentication."""
        response = anon_client.patch(
            "/auth/me/password",
            json={
                "current_password": "testpassword",
                "new_password": "Newpassword@123",
            },
        )

        assert response.status_code == 401

    def test_change_password_wrong_current_password_returns_400(self, client):
        """Should reject password change when current password is incorrect."""
        response = client.patch(
            "/auth/me/password",
            json={
                "current_password": "wrongpassword",
                "new_password": "Newpassword@123",
            },
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "Current password is incorrect"

    def test_change_password_too_short_returns_422(self, client):
        """Should reject new passwords shorter than 8 characters."""
        response = client.patch(
            "/auth/me/password",
            json={
                "current_password": "testpassword",
                "new_password": "short",
            },
        )

        assert response.status_code == 422

    def test_change_password_long_password_returns_422(self, client):
        """Should reject new passwords longer than bcrypt's 72-byte limit with a clean 422."""
        response = client.patch(
            "/auth/me/password",
            json={
                "current_password": "testpassword",
                "new_password": "a" * 73,
            },
        )

        assert response.status_code == 422

    def test_delete_account_success(self, client, test_user, db):
        response = client.request(
            "DELETE",
            "/auth/me",
            json={"password": "testpassword"},
        )

        assert response.status_code == 200
        assert response.json()["message"] == "Account deleted successfully"

        deleted_user = db.query(models.User).filter(models.User.id == test_user.id).first()
        assert deleted_user is None

    def test_delete_account_with_projects(self, client, test_user, db):
        """Regression: deleting the user tried to null owner_id on project rows
        that had already been deleted, and the whole deletion failed."""
        upload = client.post(
            "/projects/upload",
            files={"file": ("p.csv", b"a,b\n1,2\n", "text/csv")},
            data={"projectName": "owned", "projectDescription": "x"},
        )
        assert upload.status_code == 200

        response = client.request("DELETE", "/auth/me", json={"password": "testpassword"})

        assert response.status_code == 200, response.text
        assert db.query(models.User).filter(models.User.id == test_user.id).first() is None
        assert db.query(models.Project).count() == 0

    def test_delete_account_removes_project_inventory_files(self, client, test_user, db):
        """Deleting an account must remove ProjectFile rows and stored inventory files on disk."""
        project_id = _upload(client)
        add_resp = client.post(
            f"/projects/{project_id}/files",
            files={"file": ("extra.csv", b"name,age\nBob,25\n", "text/csv")},
        )
        assert add_resp.status_code == 200, add_resp.text

        project_file = db.query(models.ProjectFile).filter_by(project_id=uuid.UUID(project_id)).one()
        stored_path = Path(project_file.file_path)
        assert stored_path.exists()

        response = client.request("DELETE", "/auth/me", json={"password": "testpassword"})

        assert response.status_code == 200, response.text
        assert db.query(models.User).filter(models.User.id == test_user.id).first() is None
        assert db.query(models.Project).count() == 0
        assert db.query(models.ProjectFile).filter_by(project_id=uuid.UUID(project_id)).count() == 0
        assert not stored_path.exists()

    def test_delete_account_requires_auth(self, anon_client):
        response = anon_client.request(
            "DELETE",
            "/auth/me",
            json={"password": "testpassword"},
        )

        assert response.status_code == 401

    def test_delete_account_wrong_password_returns_400(self, client):
        response = client.request(
            "DELETE",
            "/auth/me",
            json={"password": "wrongpassword"},
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "Incorrect password"


class TestLogout:
    def test_logout_clears_cookie(self, anon_client):
        _signup(anon_client, "logout@test.com")
        resp = anon_client.post("/auth/logout")
        assert resp.status_code == 200
        assert "access_token" in resp.headers.get("set-cookie", "")


class TestProtectedRoutes:
    def test_recent_requires_auth(self, anon_client):
        resp = anon_client.get("/projects/recent")
        assert resp.status_code == 401

    def test_recent_with_auth_returns_200(self, client):
        resp = client.get("/projects/recent")
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)


class TestOwnership:
    def test_other_users_project_returns_404(self, client, anon_client):
        project_id = _upload(client)
        _signup(anon_client, "intruder@test.com")
        resp = anon_client.get(f"/projects/get/{project_id}")
        assert resp.status_code == 404

    def test_recent_is_owner_scoped(self, client, anon_client):
        _upload(client)
        assert len(client.get("/projects/recent").json()) >= 1
        _signup(anon_client, "freshuser@test.com")
        assert anon_client.get("/projects/recent").json() == []


class TestPasswordReset:
    def test_forgot_password_unknown_email_returns_success(self, anon_client):
        """Should return success even for unknown emails to prevent enumeration."""
        with patch("app.services.auth_service.send_reset_email"):
            response = anon_client.post("/auth/forgot-password", json={"email": "unknown@example.com"})
        assert response.status_code == 200
        assert "reset link" in response.json()["message"]

    def test_forgot_password_known_email_creates_token(self, anon_client, db):
        """Should create a reset token for a known email."""
        create_user(db, "test@example.com", "Password@123")

        with patch("app.services.auth_service.send_reset_email") as mock_send:
            response = anon_client.post("/auth/forgot-password", json={"email": "test@example.com"})

        assert response.status_code == 200
        mock_send.assert_called_once()
        token = db.query(models.PasswordResetToken).first()
        assert token is not None
        assert token.used is False

    def test_forgot_password_mixed_case_email_creates_token(self, anon_client, db):
        """Should find the account however the email's case is typed, as signin does."""
        user = create_user(db, "mixedcase@example.com", "Password@123")

        with patch("app.services.auth_service.send_reset_email") as mock_send:
            response = anon_client.post("/auth/forgot-password", json={"email": "MixedCase@Example.com"})

        assert response.status_code == 200
        mock_send.assert_called_once()
        assert mock_send.call_args.args[0] == "mixedcase@example.com"
        token = db.query(models.PasswordResetToken).filter(models.PasswordResetToken.user_id == user.id).first()
        assert token is not None

    def test_reset_password_valid_token(self, anon_client, db):
        """Should reset password with a valid token."""
        user = create_user(db, "reset@example.com", "Password@123")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        reset_token = models.PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        db.add(reset_token)
        db.commit()

        response = anon_client.post(
            "/auth/reset-password", json={"token": raw_token, "new_password": "Newpassword@123"}
        )
        assert response.status_code == 200

        db.refresh(user)
        assert verify_password("Newpassword@123", user.password_hash)

        db.refresh(reset_token)
        assert reset_token.used is True

    def test_reset_password_invalid_token(self, anon_client):
        """Should reject invalid tokens."""
        response = anon_client.post(
            "/auth/reset-password",
            json={"token": "invalidtoken", "new_password": "Newpassword@123"},
        )
        assert response.status_code == 400

    def test_reset_password_expired_token(self, anon_client, db):
        """Should reject expired tokens."""
        user = create_user(db, "expired@example.com", "oldpassword123")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        reset_token = models.PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) - timedelta(hours=1),
        )
        db.add(reset_token)
        db.commit()

        response = anon_client.post(
            "/auth/reset-password",
            json={"token": raw_token, "new_password": "Newpassword@123"},
        )
        assert response.status_code == 400

    def test_reset_password_used_token(self, anon_client, db):
        """Should reject already used tokens."""
        user = create_user(db, "used@example.com", "oldpassword123")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        reset_token = models.PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            used=True,
        )
        db.add(reset_token)
        db.commit()

        response = anon_client.post(
            "/auth/reset-password",
            json={"token": raw_token, "new_password": "Newpassword@123"},
        )
        assert response.status_code == 400

    def test_reset_password_too_short(self, anon_client, db):
        """Should reject passwords shorter than 8 characters."""
        user = create_user(db, "short@example.com", "oldpassword123")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        reset_token = models.PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        db.add(reset_token)
        db.commit()

        response = anon_client.post(
            "/auth/reset-password",
            json={"token": raw_token, "new_password": "short"},
        )
        assert response.status_code == 422

    def test_reset_password_long_password(self, anon_client, db):
        """Should reject passwords longer than bcrypt's 72-byte limit with a clean 422."""
        user = create_user(db, "long@example.com", "oldpassword123")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        reset_token = models.PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        db.add(reset_token)
        db.commit()

        response = anon_client.post(
            "/auth/reset-password",
            json={"token": raw_token, "new_password": "a" * 73},
        )
        assert response.status_code == 422

    def test_reset_password_weak_password_does_not_consume_token(self, anon_client, db):
        """Should reject a weak password without consuming the reset token."""
        user = create_user(db, "weak@example.com", "oldpassword123")

        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        reset_token = models.PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        db.add(reset_token)
        db.commit()

        response = anon_client.post(
            "/auth/reset-password",
            json={
                "token": raw_token,
                "new_password": "password123",
            },
        )

        assert response.status_code == 422

        db.refresh(reset_token)
        assert reset_token.used is False

        db.refresh(user)
        assert verify_password("oldpassword123", user.password_hash)

    def test_reset_password_stale_token_object_cannot_reuse_consumed_token(self, db):
        """A second caller holding a pre-validated used=False token object is rejected."""
        from app.services.auth_service import reset_user_password, validate_reset_token

        user = create_user(db, "race@example.com", "Oldpassword@123")
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        db.add(
            models.PasswordResetToken(
                user_id=user.id,
                token_hash=token_hash,
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        db.commit()

        first_token = validate_reset_token(db, raw_token)
        # Snapshot an un-refreshed token representing a concurrent caller that
        # already passed validate_reset_token before the first reset committed.
        stale_token = models.PasswordResetToken(
            id=first_token.id,
            user_id=first_token.user_id,
            token_hash=first_token.token_hash,
            expires_at=first_token.expires_at,
            used=False,
        )

        reset_user_password(db, first_token, "Firstpass@123")

        with pytest.raises(ValueError, match="Invalid or expired reset token"):
            reset_user_password(db, stale_token, "Secondpass@123")

        db.refresh(user)
        assert verify_password("Firstpass@123", user.password_hash)
        assert not verify_password("Secondpass@123", user.password_hash)

    def test_reset_password_raced_token_consumed_before_reset_returns_400(self, anon_client, db, monkeypatch):
        """POST /auth/reset-password returns 400 if the token is consumed between validate and reset."""
        from sqlmodel import Session

        from app.services import auth_service

        user = create_user(db, "httprace@example.com", "Oldpassword@123")
        raw_token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
        db.add(
            models.PasswordResetToken(
                user_id=user.id,
                token_hash=token_hash,
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        db.commit()

        real_validate = auth_service.validate_reset_token
        raced = {"done": False}

        def _validate_then_race(session, token_str):
            token_obj = real_validate(session, token_str)
            if not raced["done"]:
                raced["done"] = True
                # Simulate another concurrent request consuming the token right
                # after this request passed validate_reset_token.
                with Session(db.get_bind()) as winner_db:
                    winner_token = real_validate(winner_db, token_str)
                    auth_service.reset_user_password(winner_db, winner_token, "Winnerpass@123")
            return token_obj

        monkeypatch.setattr(auth_service, "validate_reset_token", _validate_then_race)

        response = anon_client.post(
            "/auth/reset-password",
            json={"token": raw_token, "new_password": "Loserpass@123"},
        )

        assert response.status_code == 400
        db.refresh(user)
        assert verify_password("Winnerpass@123", user.password_hash)
        assert not verify_password("Loserpass@123", user.password_hash)


def test_rate_limit_http_429(anon_client, monkeypatch):
    from app.api import dependencies as deps
    from app.config import get_settings
    from app.utils.rate_limiter import RateLimiter

    settings = get_settings()
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    fake_limiter = RateLimiter(max_requests=2, window_seconds=60)
    monkeypatch.setattr(deps, "_limiter", fake_limiter)

    r1 = anon_client.post("/auth/signup", json={"email": "rl-one@test.com", "password": "testpassword"})
    assert r1.status_code != 429

    r2 = anon_client.post("/auth/signup", json={"email": "rl-two@test.com", "password": "testpassword"})
    assert r2.status_code != 429

    r3 = anon_client.post("/auth/signup", json={"email": "rl-three@test.com", "password": "testpassword"})
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers
    retry_after = int(r3.headers["Retry-After"])
    assert retry_after > 0


def test_signup_race_returns_409_not_500(anon_client, db, monkeypatch):
    """A signup that loses the TOCTOU race gets 409, not 500.

    Simulates the race deterministically: the existence check misses a user
    that a concurrent request has already committed, so the insert hits the
    unique constraint. Real threads can't do this here, because every test
    request shares one Session and one SQLite connection.
    """
    from app.services import auth_service

    payload = {"email": "race-toc@example.com", "password": "Str0ngPass!123"}
    assert anon_client.post("/auth/signup", json=payload).status_code == 201

    monkeypatch.setattr(auth_service, "get_user_by_email", lambda *_: None)
    response = anon_client.post("/auth/signup", json=payload)

    assert response.status_code == 409
    assert db.query(models.User).filter(models.User.email == payload["email"]).count() == 1
