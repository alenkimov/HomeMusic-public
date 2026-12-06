"""Storage and ownership rules for the Hub's service credentials."""

from datetime import datetime

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.models.accounts import User
from app.models.base import utcnow
from app.models.imports import Import
from app.models.integrations import IntegrationAuthAttempt, IntegrationConnection, IntegrationCredential
from app.outbound import use_account
from app.security import decrypt, encrypt

SHAREABLE = frozenset({"yandex", "spotify"})


async def credential(s: AsyncSession, connection_id: int) -> str | None:
    """The account's secret. The requests that follow in this task are made with it (`app.outbound.use_account`):
    they go through its proxy and are journaled as its."""

    row = await s.get(IntegrationCredential, connection_id)
    if row is not None:
        use_account(connection_id)
    return decrypt(row.encrypted) if row else None


async def save(s: AsyncSession, *, provider: str, owner_id: int | None, secret: str,
               subject: str | None = None, account: str | None = None, plan: str | None = None,
               shared: bool | None = None, retained: bool = True) -> IntegrationConnection:
    now = utcnow()
    visible = provider == "lastfm" or (bool(shared) and provider in SHAREABLE)
    statement = insert(IntegrationConnection).values(
        provider=provider, owner_user_id=owner_id, subject=subject, account=account, shared=visible,
        retained=retained, state="connected", plan=plan, connected_at=now, checked_at=now if retained else None)
    changes = {"account": account, "state": "connected", "plan": plan, "checked_at": now, "retained": True}
    if shared is not None:
        changes["shared"] = visible
    if provider == "lastfm":
        statement = statement.on_conflict_do_update(index_elements=["provider"],
                                                    index_where=IntegrationConnection.provider == "lastfm",
                                                    set_=changes)
    elif subject and retained:
        statement = statement.on_conflict_do_update(index_elements=["provider", "owner_user_id", "subject"],
                                                    set_=changes)
    row = (await s.execute(statement.returning(IntegrationConnection),
                           execution_options={"populate_existing": True})).scalar_one()
    enc = encrypt(secret)
    await s.execute(insert(IntegrationCredential).values(connection_id=row.id, encrypted=enc)
                    .on_conflict_do_update(index_elements=["connection_id"], set_={"encrypted": enc}))
    return row


async def set_import_credential(s: AsyncSession, imp: Import, secret: str) -> None:
    connection = await save(s, provider=imp.source, owner_id=imp.user_id, secret=secret, retained=False)
    imp.connection_id = connection.id


async def import_connection(s: AsyncSession, imp: Import) -> IntegrationConnection | None:
    if imp.connection_id is None:
        return None
    row = await s.get(IntegrationConnection, imp.connection_id)
    return row if row and row.owner_user_id == imp.user_id and row.provider == imp.source else None


async def release_import(s: AsyncSession, imp: Import) -> None:
    row = await import_connection(s, imp)
    imp.connection_id = None
    if row and not row.retained:
        await s.delete(row)


async def retain_import(s: AsyncSession, imp: Import) -> None:
    row = await import_connection(s, imp)
    if row is None or row.retained:
        return
    subject = (imp.options_json or {}).get("account_subject")
    secret = await credential(s, row.id) if subject else None
    if not secret:
        row.retained = True
        return
    retained = await save(s, provider=row.provider, owner_id=imp.user_id, subject=subject,
                          account=row.account, plan=row.plan, secret=secret)
    imp.connection_id = retained.id
    await s.delete(row)


async def lastfm_connection(s: AsyncSession) -> IntegrationConnection | None:
    return await s.scalar(select(IntegrationConnection).where(IntegrationConnection.provider == "lastfm"))


async def latest_owned(s: AsyncSession, owner_id: int, provider: str) -> IntegrationConnection | None:
    return await s.scalar(select(IntegrationConnection).where(
        IntegrationConnection.owner_user_id == owner_id, IntegrationConnection.provider == provider,
        IntegrationConnection.retained.is_(True),
    ).order_by(IntegrationConnection.id.desc()).limit(1))


async def shared_search_connection(s: AsyncSession, provider: str) -> IntegrationConnection | None:
    """The account its owner shared for the public catalogue queries of everybody: the one checked last."""
    if provider not in SHAREABLE:
        return None
    return await s.scalar(select(IntegrationConnection).where(
        IntegrationConnection.provider == provider, IntegrationConnection.owner_user_id.is_not(None),
        IntegrationConnection.shared.is_(True), IntegrationConnection.retained.is_(True),
        IntegrationConnection.state == "connected",
    ).order_by(IntegrationConnection.checked_at.desc(), IntegrationConnection.id.desc()).limit(1))


async def shared_search_credential(provider: str) -> str | None:
    """Only public catalogue queries may use accounts shared by their owners."""
    async with session_scope() as s:
        row = await shared_search_connection(s, provider)
        return await credential(s, row.id) if row else None


async def lastfm_key() -> str | None:
    async with session_scope() as s:
        row = await lastfm_connection(s)
        return await credential(s, row.id) if row else None


async def remove(s: AsyncSession, connection: IntegrationConnection) -> None:
    await s.execute(delete(IntegrationConnection).where(IntegrationConnection.id == connection.id))


async def retained(s: AsyncSession, user: User, source: str) -> list[IntegrationConnection]:
    """The sign-ins to `source` the user kept for the next transfer, still good, the latest first."""
    return list((await s.scalars(select(IntegrationConnection).where(
        IntegrationConnection.provider == source, IntegrationConnection.owner_user_id == user.id,
        IntegrationConnection.retained.is_(True), IntegrationConnection.state != "reauth",
    ).order_by(IntegrationConnection.id.desc()))).all())


async def visible(s: AsyncSession, user: User) -> list[tuple[IntegrationConnection, str | None]]:
    """The kept sign-ins a user sees (their own, and the ones shared with everybody; VK's are a transfer's own),
    with their owners' names."""
    row = IntegrationConnection
    return [(c, owner) for c, owner in (await s.execute(
        select(row, User.nd_username).outerjoin(User, User.id == row.owner_user_id)
        .where(row.retained.is_(True), row.provider != "vk",
               or_(row.owner_user_id == user.id, row.shared.is_(True)))
        .order_by(row.provider, row.connected_at.desc(), row.id.desc())
    )).all()]


async def forget_attempts(s: AsyncSession, user: User, provider: str, now: datetime) -> None:
    """The sign-ins under way that expired, and the user's earlier one to this provider."""
    await s.execute(delete(IntegrationAuthAttempt).where(or_(
        IntegrationAuthAttempt.expires_at <= now,
        (IntegrationAuthAttempt.owner_user_id == user.id) & (IntegrationAuthAttempt.provider == provider),
    )))


async def advance(s: AsyncSession, row: IntegrationAuthAttempt, before: str, after: str) -> bool:
    """The sign-in moves from `before` to `after`, unless another request moved it first or it expired."""
    result = await s.execute(update(IntegrationAuthAttempt).where(
        IntegrationAuthAttempt.digest == row.digest, IntegrationAuthAttempt.stage == before,
        IntegrationAuthAttempt.expires_at > utcnow(),
    ).values(stage=after))
    await s.commit()
    return result.rowcount == 1


async def pending_result(s: AsyncSession, digest: str) -> IntegrationAuthAttempt | None:
    # The user may have started a fresh sign-in while the network request was in flight.
    return await s.scalar(select(IntegrationAuthAttempt).where(
        IntegrationAuthAttempt.digest == digest, IntegrationAuthAttempt.stage == "validating",
        IntegrationAuthAttempt.expires_at > utcnow(),
    ).execution_options(populate_existing=True))
