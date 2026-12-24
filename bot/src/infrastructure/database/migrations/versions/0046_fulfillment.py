from alembic import op

revision = "0046"
down_revision = "0045"


def upgrade() -> None:
    op.execute("ALTER TABLE transactions ADD COLUMN awaiting_access_at timestamptz")
    op.execute("""CREATE INDEX transactions_awaiting_access ON transactions(awaiting_access_at)
                   WHERE awaiting_access_at IS NOT NULL""")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM transactions WHERE awaiting_access_at IS NOT NULL) THEN
            RAISE EXCEPTION 'Reconcile outstanding payments before downgrade';
        END IF;
    END $$""")
    op.execute("ALTER TABLE transactions DROP COLUMN awaiting_access_at")
