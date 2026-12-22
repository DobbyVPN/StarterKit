from alembic import op

revision = "0042"
down_revision = "0041"


def upgrade() -> None:
    op.execute("""CREATE TABLE customer_milestones (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        trial_at TIMESTAMPTZ,
        configured_at TIMESTAMPTZ,
        connected_at TIMESTAMPTZ
    )""")
    # Conversion may overwrite the existing subscription in place.
    op.execute("""INSERT INTO customer_milestones (user_id, trial_at)
        SELECT user_id, min(created_at) FROM subscriptions WHERE is_trial GROUP BY user_id""")
    op.execute("""CREATE FUNCTION remember_trial() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO customer_milestones (user_id, trial_at)
            VALUES (NEW.user_id, CASE WHEN TG_OP='INSERT' THEN NEW.created_at ELSE now() END)
            ON CONFLICT (user_id) DO UPDATE SET trial_at =
                least(customer_milestones.trial_at, excluded.trial_at);
            RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER trial_started AFTER INSERT OR UPDATE OF is_trial
        ON subscriptions FOR EACH ROW WHEN (NEW.is_trial) EXECUTE FUNCTION remember_trial()""")


def downgrade() -> None:
    op.execute("DROP TRIGGER trial_started ON subscriptions")
    op.execute("DROP FUNCTION remember_trial()")
    op.execute("DROP TABLE customer_milestones")
