"""The sign-in gate: nothing but the open paths answers without a session."""
import asyncio
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

import app.database as database
from app import auth
from app.config import settings

ADMIN = ("owner@example.test", "a-long-admin-password")


def fresh_client() -> TestClient:
    database.DB_FILE = Path(tempfile.mkdtemp()) / "auth.db"
    settings.admin_email, settings.admin_password = ADMIN
    auth._failures.clear()
    asyncio.run(database.init_db())
    asyncio.run(auth.init_auth())
    from app.main import app
    # No "with": the lifespan would start the scheduler, which sends mail and reads the network.
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def sign_in(client: TestClient, email=ADMIN[0], password=ADMIN[1]):
    return client.post("/api/auth/login", json={"email": email, "password": password})


def test_everything_is_closed_without_a_session():
    client = fresh_client()
    assert client.get("/health").status_code == 200
    assert client.get("/login").status_code == 200
    page = client.get("/")
    assert page.status_code == 303 and page.headers["location"] == "/login"
    assert client.get("/static/index.html").status_code == 303
    assert client.get("/docs").status_code == 303
    for path in ("/api/settings", "/api/leads", "/api/inboxes", "/api/campaigns", "/api/stats", "/api/users"):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/settings", json={"anthropic_api_key": "stolen"}).status_code == 401
    assert client.post("/mcp", json={}).status_code == 401
    # The webhook is open to the gate and closed by its own token.
    assert client.post("/api/cloudflare/inbound-webhook", json={"from_email": "a@b.test", "to_email": "c@d.test"}).status_code == 401


def test_command_endpoints_are_off_by_default():
    client = fresh_client()
    assert sign_in(client).status_code == 200
    assert client.post("/api/cli/run-command", json={"command": ["id"]}).status_code == 404


def test_sign_in_and_out():
    client = fresh_client()
    assert sign_in(client, password="wrong-password-here").status_code == 401
    assert sign_in(client, email="nobody@example.test").status_code == 401
    res = sign_in(client)
    assert res.status_code == 200 and res.json()["role"] == "admin"
    cookie = res.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" in cookie
    assert client.get("/").status_code == 200
    assert client.get("/api/auth/me").json()["email"] == ADMIN[0]
    assert client.get("/api/settings").status_code == 200
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/settings").status_code == 401


def test_a_stolen_cookie_value_is_not_in_the_database():
    client = fresh_client()
    token = sign_in(client).cookies[auth.COOKIE]

    async def stored():
        conn = await database.get_db_connection()
        try:
            cur = await conn.execute("SELECT token_hash FROM sessions")
            return [r["token_hash"] for r in await cur.fetchall()]
        finally:
            await conn.close()

    assert asyncio.run(stored()) == [auth._token_hash(token)] and token not in asyncio.run(stored())


def test_repeated_failures_lock_sign_in():
    client = fresh_client()
    for _ in range(auth.MAX_FAILURES):
        assert sign_in(client, password="wrong-password-here").status_code == 401
    assert sign_in(client).status_code == 429  # the right password is refused too while locked


def test_a_write_from_another_site_is_refused():
    client = fresh_client()
    assert sign_in(client).status_code == 200
    evil = client.post("/api/settings", json={"postal_address": "x"}, headers={"Origin": "https://evil.test"})
    assert evil.status_code == 403
    same = client.post("/api/settings", json={"postal_address": "x"}, headers={"Origin": "https://testserver"})
    assert same.status_code == 200


def test_only_an_admin_manages_accounts():
    client = fresh_client()
    assert sign_in(client).status_code == 200
    assert client.post("/api/users", json={"email": "m@example.test", "password": "short"}).status_code == 400
    made = client.post("/api/users", json={"email": "M@Example.test", "password": "member-password-1"})
    assert made.status_code == 200 and made.json()["email"] == "m@example.test"
    assert client.post("/api/users", json={"email": "m@example.test", "password": "member-password-1"}).status_code == 409
    listed = client.get("/api/users").json()
    assert [u["email"] for u in listed] == [ADMIN[0], "m@example.test"] and "password_hash" not in listed[0]
    assert client.delete(f"/api/users/{listed[0]['id']}").status_code == 400  # not your own account

    member = TestClient(client.app, base_url="https://testserver", follow_redirects=False)
    assert sign_in(member, "m@example.test", "member-password-1").json()["role"] == "member"
    assert member.get("/api/campaigns").status_code == 200
    assert member.get("/api/users").status_code == 403
    assert member.post("/api/users", json={"email": "x@example.test", "password": "another-password-1"}).status_code == 403

    # A new password signs the other devices out.
    second = TestClient(client.app, base_url="https://testserver", follow_redirects=False)
    assert sign_in(second, "m@example.test", "member-password-1").status_code == 200
    changed = member.post("/api/auth/password", json={"current_password": "member-password-1", "new_password": "member-password-2"})
    assert changed.status_code == 200
    assert member.get("/api/auth/me").status_code == 200 and second.get("/api/auth/me").status_code == 401

    assert client.delete(f"/api/users/{made.json()['id']}").status_code == 200
    assert member.get("/api/auth/me").status_code == 401  # the account is gone, and its session with it


def test_no_account_is_made_without_a_good_admin_password():
    database.DB_FILE = Path(tempfile.mkdtemp()) / "auth.db"
    settings.admin_email, settings.admin_password = "owner@example.test", "short"
    asyncio.run(database.init_db())
    asyncio.run(auth.init_auth())

    async def count():
        conn = await database.get_db_connection()
        try:
            return (await (await conn.execute("SELECT COUNT(*) AS n FROM users")).fetchone())["n"]
        finally:
            await conn.close()

    assert asyncio.run(count()) == 0
