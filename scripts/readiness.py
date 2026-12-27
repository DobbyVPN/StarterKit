"""Read-only checks inside the bot container. No external calls."""
import asyncio
import asyncpg
import json
import os
import sys
import time
from urllib.request import build_opener, ProxyHandler

from redis import Redis
from src.core.runtime import RedisConfig
from src.monitoring.route import activation, approval_key, configured
from src.monitoring.status import status_key


def check(redis, env):
    complete = True
    print("Mode", env.get("DOBBY_ACCESS_MODE", "sales"))
    if not redis.get("starterkit:worker:tick"):
        print("Waiting for scheduled background activity (allow two minutes)")
        complete = False
    if not env.get("DOBBY_SFTP_HOST"):
        print("Local export only. VPN delivery is not configured.")
        complete = False
    elif redis.get("dobby:export:outage") or redis.get("dobby:export:held"):
        print("Export failed or held for confirmation")
        complete = False
    else:
        last = redis.get("dobby:export:last")
        limit = int(env.get("DOBBY_FORCE_EXPORT_INTERVAL_SECONDS",3600)) + 180
        if not last or not 0 <= time.time()-json.loads(last)["at"] <= limit:
            print("No recent successful export. Check the provider and account list.")
            complete = False
        else:
            print("Recent export recorded. Confirm actual connection separately.")
    if env.get("DOBBY_MONITOR_ENABLED") == "1":
        bot = int(env["BOT_TOKEN"].split(":")[0])
        plan = configured(int(env["BOT_OWNER_ID"]),bot)
        session = activation(plan,redis.get(approval_key(bot)))
        if session is None:
            print("Owner confirmation pending")
            complete = False
        elif not redis.get(status_key(plan,session)):
            print("No fresh monitoring summary")
            complete = False
        else:
            print("Recent monitoring summary available. Check /monitor for results.")
    else:
        print("Monitoring off")
    return complete


def sales_check(row):
    if not row:
        print("Missing settings. Check startup and database migrations.")
        return False
    ready = True
    if row["preview"]:
        print("Preview only. Owner: review the catalogue before leaving preview in /access.")
        ready = False
    if not row["payments"]:
        print("Payments off. Only the owner should enable them after approval.")
        ready = False
    if not row["offer"]:
        print("No public paid plan with a positive price. Add a term and price in Plans.")
        ready = False
    if not row["gateway"]:
        print("No active gateway for the catalogue currency. Configure Payments.")
        ready = False
    else:
        print("Active gateway found. Verify test/live mode and credentials separately.")
    return ready


async def sales_snapshot(env):
    query = """
                SELECT CAST(s.access->>'storefront' AS BOOLEAN) AS preview,
                       CAST(s.access->>'payments_allowed' AS BOOLEAN) AS payments,
                       EXISTS (SELECT 1 FROM plans p
                           JOIN plan_durations d ON d.plan_id=p.id
                           JOIN plan_prices r ON r.plan_duration_id=d.id
                           WHERE p.is_active AND NOT p.is_trial AND p.availability IN ('ALL','NEW')
                             AND d.days>0 AND r.price>0 AND r.currency=s.default_currency) AS offer,
                       EXISTS (SELECT 1 FROM payment_gateways g WHERE g.is_active
                           AND g.currency=s.default_currency) AS gateway
                FROM settings s LIMIT 1
    """
    if env.get("DATABASE_SQLITE_PATH"):
        from pathlib import Path
        import sqlite3
        from contextlib import closing
        path = Path(env["DATABASE_SQLITE_PATH"])
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute(query).fetchone()
    db = await asyncpg.connect(
        host=env.get("DATABASE_HOST", "remnashop-db"),
        port=int(env.get("DATABASE_PORT", "5432")),
        database=env.get("DATABASE_NAME", "remnashop"),
        user=env.get("DATABASE_USER", "remnashop"),
        password=env["DATABASE_PASSWORD"], timeout=4, command_timeout=4,
    )
    try:
        async with db.transaction(readonly=True):
            return await db.fetchrow(query)
    finally:
        await db.close()


if __name__ == "__main__":
    stage = "Bot HTTP health. Check remnashop startup logs"
    try:
        port = int(os.getenv("APP_PORT","5000"))
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/health",timeout=4) as response:
            if json.load(response)["status"]!="ok":
                raise ValueError
        print("Bot HTTP, sales database and state store ready")
        stage = "Sales settings. Check database connectivity and migrations"
        if os.getenv("DOBBY_ACCESS_MODE", "sales") == "manual":
            sales = os.getenv("DOBBY_ISOLATED_LIST") == "yes"
            if not sales:
                print("Confirm a separate provider list for manual access")
        else:
            sales = sales_check(asyncio.run(sales_snapshot(os.environ)))
        stage = "Background tasks and monitoring. Check state, route and logs"
        if os.getenv("DATABASE_SQLITE_PATH"):
            import sqlite3
            from pathlib import Path
            from contextlib import closing
            from src.infrastructure.database.local_state import LocalState, state_path
            path = state_path(Path(os.environ["DATABASE_SQLITE_PATH"]))
            with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
                class LocalReader:
                    def get(self, key):
                        return LocalState.read(db,key)
                services = check(LocalReader(),os.environ)
                if db.execute("SELECT 1 FROM jobs WHERE running=2 LIMIT 1").fetchone():
                    print("Held background jobs need review")
                    services = False
        else:
            with Redis.from_url(RedisConfig().dsn,socket_timeout=4) as client:
                services = check(client,os.environ)
        if services and sales:
            print("Local checks passed. Verify Telegram, provider delivery and any enabled checkout separately.")
        sys.exit(0 if services and sales else 2)
    except Exception:
        sys.exit("Check failed: " + stage + ".")
