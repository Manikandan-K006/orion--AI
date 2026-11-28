"""Unit and API tests for authentication, password hashing, and role guards."""

from unittest.mock import MagicMock

from fastapi.testclient import TestClient

from backend.database import queries
from backend.database.db import get_db
from backend.main import app
from backend.security import (
    create_access_token,
    decode_token,
    hash_password,
    verify_password,
)


def _override_db():
    yield MagicMock()


class TestPasswordAndTokens:
    def test_hash_and_verify_roundtrip(self):
        pw_hash = hash_password("StrongPass123!")
        assert ":" in pw_hash
        assert verify_password("StrongPass123!", pw_hash) is True
        assert verify_password("WrongPass123!", pw_hash) is False

    def test_verify_password_handles_malformed_hashes(self):
        assert verify_password("any", "") is False
        assert verify_password("any", "no_colon_here") is False
        assert verify_password("any", "zzzz:yyyy") is False

    def test_jwt_create_and_decode(self):
        token = create_access_token({"sub": "42", "role": "student"})
        payload = decode_token(token)
        assert payload["sub"] == "42"
        assert payload["role"] == "student"


class TestAuthEndpoints:
    def setup_method(self):
        app.dependency_overrides[get_db] = _override_db
        self.client = TestClient(app)

    def teardown_method(self):
        app.dependency_overrides.clear()

    def test_register_forces_student_role(self, monkeypatch):
        captured = {}

        monkeypatch.setattr(queries, "get_user_by_email", lambda conn, email: None)

        def fake_create_user(conn, name, email, pw_hash, role, register_number=""):
            captured["role"] = role
            return 101

        monkeypatch.setattr(queries, "create_user", fake_create_user)
        monkeypatch.setattr(queries, "create_student_profile", lambda *args, **kwargs: 1)

        resp = self.client.post(
            "/register",
            json={
                "name": "Test Student",
                "email": "student@example.com",
                "password": "Password123!",
                "role": "admin",
            },
        )
        assert resp.status_code == 201
        assert captured["role"] == "student"
        assert resp.json()["role"] == "student"

    def test_list_users_requires_admin(self, monkeypatch):
        student_token = create_access_token({"sub": "7", "role": "student"})
        admin_token = create_access_token({"sub": "1", "role": "admin"})

        def fake_get_user_by_id(conn, uid):
            if uid == 7:
                return {"id": 7, "name": "Stu", "email": "s@example.com", "role": "student"}
            if uid == 1:
                return {"id": 1, "name": "Adm", "email": "a@example.com", "role": "admin"}
            return None

        monkeypatch.setattr(queries, "get_user_by_id", fake_get_user_by_id)
        monkeypatch.setattr(queries, "list_all_users", lambda conn: [{"id": 7, "name": "Stu", "register_number": "101"}])

        res_student = self.client.get("/users", headers={"Authorization": f"Bearer {student_token}"})
        assert res_student.status_code == 403

        res_admin = self.client.get("/users", headers={"Authorization": f"Bearer {admin_token}"})
        assert res_admin.status_code == 200
        assert len(res_admin.json()) == 1

    def test_login_and_profile_flow(self, monkeypatch):
        pw_hash = hash_password("Secret123!")
        monkeypatch.setattr(
            queries,
            "get_user_by_email",
            lambda conn, email: {
                "id": 9,
                "name": "Alice",
                "email": email,
                "role": "student",
                "register_number": "911724205099",
                "password_hash": pw_hash,
            },
        )
        monkeypatch.setattr(
            queries,
            "get_user_by_id",
            lambda conn, uid: {
                "id": 9,
                "name": "Alice",
                "email": "alice@example.com",
                "role": "student",
                "register_number": "911724205099",
            }
            if uid == 9
            else None,
        )

        bad_login = self.client.post("/login", json={"email": "alice@example.com", "password": "wrong"})
        assert bad_login.status_code == 401

        ok_login = self.client.post("/login", json={"email": "alice@example.com", "password": "Secret123!"})
        assert ok_login.status_code == 200
        token = ok_login.json()["access_token"]

        profile_res = self.client.get("/profile", headers={"Authorization": f"Bearer {token}"})
        assert profile_res.status_code == 200
        assert profile_res.json()["email"] == "alice@example.com"

        unauth_res = self.client.get("/profile")
        assert unauth_res.status_code == 401
