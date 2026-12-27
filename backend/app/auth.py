# Authenticates passwords and resolves short-lived opaque bearer tokens.

import asyncio
import hashlib
import secrets
from collections import deque
from dataclasses import dataclass, field
from time import monotonic, time

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .audit import append_audit
from .db import Database
from .models import AuthSession, Department, User
from .settings import Settings

password_hasher = PasswordHasher()


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: str
    tenant_id: str
    department_id: str
    token_hash: str
    # Current department and identity remain valid when a user's admin role changes.
    is_admin: bool = field(default=False, compare=False)


def now() -> int:
    """Return a UTC Unix timestamp for session and job comparisons."""
    return int(time())


def unauthorized() -> HTTPException:
    """Return the same response for invalid credentials and expired sessions."""
    return HTTPException(401, "invalid_credentials_or_token", headers={"WWW-Authenticate": "Bearer"})


def hash_token(token: str) -> str:
    """Store only a digest of the randomly generated bearer token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def resolve_principal(session: AsyncSession, token_hash: str, tenant_id: str) -> Principal | None:
    """Resolve a live token and confirm the account still belongs to the configured tenant."""
    row = (
        await session.execute(
            select(User.id, User.tenant_id, User.department_id, User.is_admin)
            .join(AuthSession, AuthSession.user_id == User.id)
            .join(Department, Department.id == User.department_id)
            .where(
                AuthSession.token_hash == token_hash,
                AuthSession.expires_at > now(),
                User.active.is_(True),
                User.tenant_id == tenant_id,
                Department.tenant_id == tenant_id,
            )
        )
    ).one_or_none()
    if row is None:
        return None
    return Principal(row.id, row.tenant_id, row.department_id, token_hash, row.is_admin)


def require_admin(principal: Principal) -> None:
    """Authorize an administrator using the role resolved from the live SQL account."""
    if not principal.is_admin:
        raise HTTPException(403, "admin_required")


class AuthService:
    """Issue bearer tokens after rate-limited Argon2id password checks."""

    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings
        self.attempts: deque[float] = deque()
        self.dummy_hash = password_hasher.hash(secrets.token_urlsafe(32))

    async def login(self, username: str, password: str) -> tuple[str, int]:
        """Authenticate a local account and persist its expiring token digest."""
        timestamp = monotonic()
        while self.attempts and self.attempts[0] <= timestamp - 60:
            self.attempts.popleft()
        if len(self.attempts) >= self.settings.login_attempts_per_minute:
            retry_after = max(1, int(self.attempts[0] + 61 - timestamp))
            async with self.db.sessions.begin() as session:
                append_audit(session, tenant_id=self.settings.tenant_id, department_id=None, actor_id=None,
                             action="login", target_type="local_account", target_id=None, result="rate_limited")
            raise HTTPException(429, "login_rate_limited", headers={"Retry-After": str(retry_after)})
        self.attempts.append(timestamp)

        async with self.db.sessions() as session:
            user = await session.scalar(
                select(User).join(Department, Department.id == User.department_id).where(
                    User.username == username,
                    User.tenant_id == self.settings.tenant_id,
                    Department.tenant_id == self.settings.tenant_id,
                )
            )
        stored_hash = user.password_hash if user else self.dummy_hash
        try:
            valid = await asyncio.to_thread(password_hasher.verify, stored_hash, password)
        except (VerificationError, InvalidHashError):
            valid = False
        if user is None or not valid or not user.active:
            async with self.db.sessions.begin() as session:
                append_audit(session, tenant_id=self.settings.tenant_id, department_id=user.department_id if user else None,
                             actor_id=user.id if user else None, action="login", target_type="local_account",
                             target_id=user.id if user else None, result="invalid_credentials")
            raise unauthorized()

        token = secrets.token_urlsafe(32)
        expires = now() + self.settings.auth_ttl_seconds
        async with self.db.sessions.begin() as session:
            await session.execute(text("BEGIN IMMEDIATE"))
            current = await session.scalar(select(User).where(User.id == user.id, User.active.is_(True)))
            if current is None or current.password_hash != stored_hash:
                raise unauthorized()
            await session.execute(delete(AuthSession).where(AuthSession.expires_at <= now()))
            session.add(AuthSession(token_hash=hash_token(token), user_id=user.id, expires_at=expires))
            append_audit(session, tenant_id=current.tenant_id, department_id=current.department_id, actor_id=current.id,
                         action="login", target_type="local_account", target_id=current.id)
        return token, self.settings.auth_ttl_seconds
