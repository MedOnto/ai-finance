"""试用模式：演示账号拦截与 AI 写开关。"""
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api.auth import DEMO_USERNAMES, router as auth_router
from models.config import settings
from models.database import get_db


def test_demo_usernames_cover_seed_users():
    assert "admin" in DEMO_USERNAMES
    assert "finance_bp_chen" in DEMO_USERNAMES
    assert "trial_business" not in DEMO_USERNAMES


async def test_trial_mode_blocks_demo_login(monkeypatch):
    monkeypatch.setattr(settings, "DEPLOYMENT_MODE", "trial")

    async def db_override():
        yield None

    app = FastAPI()
    app.include_router(auth_router, prefix="/api")
    app.dependency_overrides[get_db] = db_override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "admin123"},
        )
        assert resp.status_code == 403
        assert "演示账号" in resp.json()["detail"]
