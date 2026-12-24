from alembic import op

revision = "0045"
down_revision = "0044"


def upgrade() -> None:
    op.execute("""CREATE TABLE key_delays (
        subscription_id integer PRIMARY KEY REFERENCES subscriptions(id) ON DELETE CASCADE,
        warned_at timestamptz,
        promised_at timestamptz,
        credited_at timestamptz
    )""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM key_delays) THEN
            RAISE EXCEPTION 'Cannot discard key delay history';
        END IF;
    END $$""")
    op.execute("DROP TABLE key_delays")
