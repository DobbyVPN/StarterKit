from alembic import op

revision = "0043"
down_revision = "0042"


def upgrade() -> None:
    op.execute("""CREATE TABLE release_channels (
        channel TEXT PRIMARY KEY, version INTEGER[] NOT NULL,
        announce BOOLEAN NOT NULL, published TIMESTAMPTZ NOT NULL,
        notes TEXT NOT NULL, assets TEXT[] NOT NULL
    )""")
    op.execute("""CREATE TABLE release_recipients (
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
        channel TEXT NOT NULL, enabled BOOLEAN NOT NULL DEFAULT true,
        version INTEGER[] NOT NULL DEFAULT '{}',
        PRIMARY KEY (user_id, channel)
    )""")


def downgrade() -> None:
    op.execute("DROP TABLE release_recipients")
    op.execute("DROP TABLE release_channels")
