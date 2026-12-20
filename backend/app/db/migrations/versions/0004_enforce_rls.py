"""Make the tenant RLS policies actually enforce.

Migration 0003 enabled row-level security, but it was never applied in practice:

* Postgres skips RLS for the table owner unless the table is FORCEd, and the app
  connects as the owner (the role that ran the migrations).
* Superusers and BYPASSRLS roles skip RLS even when FORCEd, and the bundled docker
  compose connects as the `postgres` superuser.
* `current_setting('app.user_id', true)::uuid` raises "invalid input syntax for type
  uuid" on a pooled connection where a previous transaction had set the value locally
  (it reverts to '' rather than NULL), so enforcing the old policies would break
  any session without a user context instead of just hiding rows.

This migration rewrites the policies with NULL-safe expressions, FORCEs RLS so a
non-superuser owner is bound by them, and creates the NOLOGIN role `docchat_app`
that privileged connections switch to at runtime (see app/db/session.py).
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0004_enforce_rls"
down_revision: Union[str, None] = "0003_rls_refresh_families"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APP_ROLE = "docchat_app"

_USER = "NULLIF(current_setting('app.user_id', true), '')::uuid"
_WORKER = "current_setting('app.worker_mode', true) = 'true'"


def _workspace_member(workspace_column: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM workspace_members wm WHERE wm.workspace_id = {workspace_column} "
        f"AND wm.user_id = {_USER})"
    )


POLICIES = {
    "documents": _workspace_member("documents.workspace_id"),
    "chunks": _workspace_member("chunks.workspace_id"),
    "conversations": _workspace_member("conversations.workspace_id"),
    "query_traces": _workspace_member("query_traces.workspace_id"),
    "usage_events": _workspace_member("usage_events.workspace_id"),
    "eval_runs": _workspace_member("eval_runs.workspace_id"),
    "messages": (
        "EXISTS (SELECT 1 FROM conversations c JOIN workspace_members wm "
        "ON wm.workspace_id = c.workspace_id "
        f"WHERE c.id = messages.conversation_id AND wm.user_id = {_USER})"
    ),
    "message_citations": (
        "EXISTS (SELECT 1 FROM messages m JOIN conversations c "
        "ON c.id = m.conversation_id JOIN workspace_members wm "
        "ON wm.workspace_id = c.workspace_id "
        f"WHERE m.id = message_citations.message_id AND wm.user_id = {_USER})"
    ),
    "eval_questions": (
        "EXISTS (SELECT 1 FROM eval_runs er JOIN workspace_members wm "
        "ON wm.workspace_id = er.workspace_id "
        f"WHERE er.id = eval_questions.run_id AND wm.user_id = {_USER})"
    ),
    "eval_results": (
        "EXISTS (SELECT 1 FROM eval_runs er JOIN workspace_members wm "
        "ON wm.workspace_id = er.workspace_id "
        f"WHERE er.id = eval_results.run_id AND wm.user_id = {_USER})"
    ),
}

# Role creation and grants need privileges a managed database may not give the
# migration user. Each step is attempted on its own and skipped with a NOTICE if
# it is not allowed; the app then logs whether RLS is enforced when it connects.
_CREATE_ROLE = f"""
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
        CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'Cannot create role {APP_ROLE}; RLS relies on FORCE for a non-superuser owner';
END
$$;
"""

_GRANTS = f"""
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
        EXECUTE format('GRANT USAGE ON SCHEMA %I TO {APP_ROLE}', current_schema());
        EXECUTE format(
            'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA %I TO {APP_ROLE}',
            current_schema()
        );
        EXECUTE format(
            'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA %I TO {APP_ROLE}', current_schema()
        );
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I '
            'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {APP_ROLE}',
            current_schema()
        );
        EXECUTE format(
            'ALTER DEFAULT PRIVILEGES IN SCHEMA %I GRANT USAGE, SELECT ON SEQUENCES TO {APP_ROLE}',
            current_schema()
        );
        BEGIN
            EXECUTE format('GRANT {APP_ROLE} TO %I', current_user);
        EXCEPTION WHEN insufficient_privilege OR invalid_grant_operation THEN
            RAISE NOTICE 'Cannot grant {APP_ROLE} to %', current_user;
        END;
    END IF;
EXCEPTION WHEN insufficient_privilege THEN
    RAISE NOTICE 'Cannot grant privileges to {APP_ROLE}';
END
$$;
"""


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    for table, member_check in POLICIES.items():
        expression = f"{_WORKER} OR {member_check}"
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_access ON {table}")
        op.execute(
            f"CREATE POLICY {table}_tenant_access ON {table} "
            f"USING ({expression}) WITH CHECK ({expression})"
        )
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    op.execute(_CREATE_ROLE)
    op.execute(_GRANTS)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # The NULL-safe policies and the cluster-wide role are kept: the policies are
    # strictly safer than 0003's and the role may serve other databases.
    for table in POLICIES:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
