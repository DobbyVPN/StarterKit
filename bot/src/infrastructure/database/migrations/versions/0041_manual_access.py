from alembic import op

revision = "0041"
down_revision = "0040"


def upgrade() -> None:
    op.execute("""CREATE UNIQUE INDEX uq_manual_user_name ON users (lower(name))
        WHERE auth_type='manual'""")
    op.execute("""CREATE TABLE manual_access (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        revision BIGINT NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('pending','granted','denied','revoked')),
        decided_by BIGINT,
        changed_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )""")


def downgrade() -> None:
    op.execute("DROP INDEX uq_manual_user_name")
    op.execute("DROP TABLE manual_access")
