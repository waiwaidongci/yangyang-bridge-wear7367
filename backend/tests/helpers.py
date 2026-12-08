"""Shared helpers for building principals and authenticated calls."""
from uuid import uuid4

from src.database import pool
from src.enums import Role
from src.security import issue_token, password_digest


PASSWORD = "Local-bridge-2026!"


def make_user(role: Role):
    user_id = uuid4()
    with pool.connection() as conn:
        conn.execute(
            "INSERT INTO users(id,username,role,password_hash) VALUES (%s,%s,%s,%s)",
            (user_id, f"{role.value}_t", role.value, password_digest(PASSWORD)),
        )
    return {"id": user_id, "username": f"{role.value}_t", "role": role.value}


def auth_headers(user):
    return {"Authorization": f"Bearer {issue_token(str(user['id']))}"}


def token_for(user):
    return issue_token(str(user["id"]))
