from alembic import op

revision = "0044"
down_revision = "0043"


def upgrade() -> None:
    op.execute("ALTER TYPE promocode_reward_type ADD VALUE IF NOT EXISTS 'TRIAL'")
    # NULL = never redeemed, positive = waiting for trial start, 0 = consumed.
    op.execute(
        "ALTER TABLE users ADD COLUMN trial_promo_days integer CHECK (trial_promo_days >= 0)"
    )


def downgrade() -> None:
    # Do not silently lose a promised trial or leave codes unreadable by older bots.
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT FROM users WHERE trial_promo_days IS NOT NULL)
            OR EXISTS (SELECT FROM promocodes WHERE reward_type::text = 'TRIAL') THEN
            RAISE EXCEPTION 'Cannot downgrade with trial promotions in use';
        END IF;
    END $$""")
    op.execute("ALTER TABLE users DROP COLUMN trial_promo_days")
    # PostgreSQL keeps the unused enum label. Upgrade is idempotent for this label.
