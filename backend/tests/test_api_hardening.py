import uuid

import pytest
from httpx import AsyncClient

from app.api.v1.documents import _content_disposition


def test_content_disposition_is_header_safe_for_any_filename():
    header = _content_disposition('Résumé "final"\r\nX-Injected: 1.pdf')
    header.encode("latin-1")  # must not raise (Starlette encodes headers as latin-1)
    assert "\r" not in header and "\n" not in header
    assert "filename*=UTF-8''R%C3%A9sum%C3%A9" in header


@pytest.mark.asyncio
async def test_readyz_reports_ok(client: AsyncClient):
    resp = await client.get("/api/v1/readyz")
    assert resp.status_code == 200
    assert resp.json()["database"] == "ok"


@pytest.mark.asyncio
async def test_blank_message_and_unknown_mode_are_rejected(client: AsyncClient):
    email = f"hardening-{uuid.uuid4().hex[:8]}@example.com"
    password = "super-secure-password"
    await client.post("/api/v1/auth/register", json={"email": email, "password": password})
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    url = f"/api/v1/conversations/{uuid.uuid4()}/messages"

    blank = await client.post(url, json={"content": "   "}, headers=headers)
    assert blank.status_code == 422
    bad_mode = await client.post(url, json={"content": "hi", "mode": "nope"}, headers=headers)
    assert bad_mode.status_code == 422
    # Valid body but unknown conversation is a clean 404, not a broken stream
    missing = await client.post(url, json={"content": "hi"}, headers=headers)
    assert missing.status_code == 404


def test_hosted_postgres_urls_are_normalised_for_asyncpg():
    from app.core.config import Settings

    assert (
        Settings(DATABASE_URL="postgres://u:p@db:5432/x").DATABASE_URL
        == "postgresql+asyncpg://u:p@db:5432/x"
    )
    assert (
        Settings(DATABASE_URL="postgresql://u:p@db/x?sslmode=require").DATABASE_URL
        == "postgresql+asyncpg://u:p@db/x?ssl=require"
    )


@pytest.mark.asyncio
async def test_origin_secret_blocks_requests_that_bypass_the_proxy(client: AsyncClient, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ORIGIN_SECRET", "s3cret-value")
    assert (await client.get("/api/v1/auth/me")).status_code == 403
    wrong = await client.get("/api/v1/auth/me", headers={"X-Origin-Secret": "nope"})
    assert wrong.status_code == 403
    assert wrong.json()["code"] == "FORBIDDEN"
    # Through the proxy the request reaches the app (401: no login token).
    ok = await client.get("/api/v1/auth/me", headers={"X-Origin-Secret": "s3cret-value"})
    assert ok.status_code == 401
    # Health checks stay open for the platform's probes.
    assert (await client.get("/healthz")).status_code == 200
