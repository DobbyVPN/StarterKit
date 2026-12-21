"""Read-only checks inside the bot container. No external calls."""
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
    if not redis.get("starterkit:worker:tick"):
        print("Waiting for scheduled worker activity (allow two minutes)")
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


if __name__ == "__main__":
    try:
        port = int(os.getenv("APP_PORT","5000"))
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/health",timeout=4) as response:
            if json.load(response)["status"]!="ok":
                raise ValueError
        print("Bot HTTP, PostgreSQL and Redis ready")
        with Redis.from_url(RedisConfig().dsn,socket_timeout=4) as client:
            sys.exit(0 if check(client,os.environ) else 2)
    except Exception:
        sys.exit("Checks failed. Inspect local service status and configuration privately.")
