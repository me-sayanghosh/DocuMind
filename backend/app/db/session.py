from typing import Any, AsyncGenerator, Dict

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session

from app.core.config import settings

is_sqlite = settings.DATABASE_URL.startswith("sqlite")

engine_kwargs: Dict[str, Any] = {"echo": False}
if not is_sqlite:
    engine_kwargs.update(
        {
            "pool_size": 10,
            "max_overflow": 10,
            "pool_pre_ping": True,
        }
    )

engine = create_async_engine(settings.DATABASE_URL, **engine_kwargs)

async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

# Keys stored in Session.info to carry the Postgres RLS context across transactions.
_RLS_USER_KEY = "rls_user_id"
_RLS_WORKER_KEY = "rls_worker_mode"


def _apply_rls_context(session: Session, connection: Any) -> None:
    """Apply the session's RLS context to the current transaction.

    Postgres `SET` does not accept bind parameters, so `set_config()` is used instead.
    The third argument (`true`) makes the setting transaction-local, so it never leaks
    to the next user of a pooled connection. Because it is transaction-local it must be
    re-applied at the start of every transaction (sessions commit several times per request).
    """
    user_id = session.info.get(_RLS_USER_KEY)
    worker_mode = session.info.get(_RLS_WORKER_KEY)
    if user_id:
        connection.execute(
            text("SELECT set_config('app.user_id', :user_id, true)"),
            {"user_id": str(user_id)},
        )
    if worker_mode:
        connection.execute(text("SELECT set_config('app.worker_mode', 'true', true)"))


if not is_sqlite:

    @event.listens_for(Session, "after_begin")
    def _on_after_begin(session: Session, transaction: Any, connection: Any) -> None:
        if session.info.get(_RLS_USER_KEY) or session.info.get(_RLS_WORKER_KEY):
            _apply_rls_context(session, connection)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_factory() as session:
        try:
            yield session
        finally:
            await session.close()


async def set_db_user_context(session: AsyncSession, user_id: str) -> None:
    """Set app.user_id for Postgres RLS defense in depth (applied to every transaction)."""
    session.sync_session.info[_RLS_USER_KEY] = str(user_id)
    if not is_sqlite and session.in_transaction():
        conn = await session.connection()
        await conn.run_sync(lambda sync_conn: _apply_rls_context(session.sync_session, sync_conn))


async def set_db_worker_context(session: AsyncSession) -> None:
    """Allow the trusted ingestion/eval worker to access queued tenant records."""
    session.sync_session.info[_RLS_WORKER_KEY] = True
    if not is_sqlite and session.in_transaction():
        conn = await session.connection()
        await conn.run_sync(lambda sync_conn: _apply_rls_context(session.sync_session, sync_conn))
