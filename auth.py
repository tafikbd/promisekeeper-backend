import hashlib, hmac, json, secrets
from datetime import datetime, timezone, timedelta
from urllib.parse import parse_qsl
from fastapi import Header, HTTPException, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.config import settings
from app.db import get_db
from app.models import User, Session

def verify_init_data(raw: str) -> dict:
    try:
        values = dict(parse_qsl(raw, keep_blank_values=True))
        received_hash = values.pop("hash")
        auth_date = int(values["auth_date"])
    except Exception:
        raise HTTPException(401, "invalid_telegram_init_data")
    if datetime.now(timezone.utc).timestamp() - auth_date > settings.max_init_data_age:
        raise HTTPException(401, "telegram_init_data_expired")
    check = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
    secret = hmac.new(b"WebAppData", settings.bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        raise HTTPException(401, "invalid_telegram_signature")
    try:
        return json.loads(values["user"])
    except Exception:
        raise HTTPException(401, "invalid_telegram_user")

async def current_user(x_session_token: str | None = Header(default=None), db: AsyncSession = Depends(get_db)):
    if not x_session_token:
        raise HTTPException(401, "session_required")
    token_hash = hashlib.sha256(x_session_token.encode()).hexdigest()
    row = await db.scalar(select(Session).where(Session.token_hash == token_hash, Session.revoked_at.is_(None), Session.expires_at > datetime.now(timezone.utc)))
    if not row:
        raise HTTPException(401, "invalid_or_expired_session")
    user = await db.get(User, row.user_id)
    if not user or user.deleted_at:
        raise HTTPException(401, "user_unavailable")
    return user

async def exchange_init_data(raw: str, db: AsyncSession):
    tg = verify_init_data(raw)
    user = await db.scalar(select(User).where(User.telegram_id == int(tg["id"])))
    if not user:
        user = User(telegram_id=int(tg["id"]), username=tg.get("username"), first_name=tg.get("first_name", ""))
        db.add(user)
        await db.flush()
    else:
        user.username = tg.get("username")
        user.first_name = tg.get("first_name", user.first_name)
    token = secrets.token_urlsafe(32)
    db.add(Session(token_hash=hashlib.sha256(token.encode()).hexdigest(), user_id=user.id,
                   expires_at=datetime.now(timezone.utc) + timedelta(days=settings.session_ttl_days)))
    await db.commit()
    return {"session_token": token, "expires_in": settings.session_ttl_days * 86400,
            "user": {"id": user.id, "first_name": user.first_name, "username": user.username, "language": user.language}}
