#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export NPD_SHOP=456 NPD_QUEUE=/nonexistent/queue NPD_VAULT=/nonexistent/vault
export NPD_INN_FILE=/nonexistent/inn NPD_KEY_FILE=/nonexistent/password NPD_BROWSER_RELEASE=blocked
docker compose --env-file /dev/null -f docker-compose.yml -f receipts/server.yml config --no-env-resolution --format json | python3 -c '
import json,sys
s=json.load(sys.stdin)["services"]
def mounts(name):
    return {v["target"]:v["source"] for v in s[name]["volumes"]}
w="remnashop-taskiq-worker"
assert s[w]["environment"]["NPD_BROWSER_RELEASE"]=="blocked"
assert s[w]["environment"]["NPD_ALLOW_SUBMISSION"]=="no"
assert mounts(w)["/jobs"] == mounts("npd-guard")["/jobs"]
assert mounts(w)["/npd"] == mounts("remnashop")["/npd"]
assert "/opt/remnashop/assets" in mounts(w)
assert s["npd-firefox"]["network_mode"]=="none"
assert mounts("npd-caddy")["/Caddyfile"].endswith("/receipts/Caddyfile")
for k in ["npd-guard","npd-caddy","npd-firefox"]:
    assert not s[k].get("ports") and not s[k].get("env_file")
    assert "/npd" not in mounts(k)
print("OK · server compose, worker, isolated Firefox, protected queue")
'

docker compose --env-file /dev/null -f docker-compose.yml -f docker-compose.sqlite.yml \
    -f monitoring/sqlite.example.yml -f receipts/server.yml -f receipts/sqlite.yml \
    config --no-env-resolution --format json | python3 -c '
import json,sys
s=json.load(sys.stdin)["services"]
assert {n for n in s if n.startswith("remnashop")} == {"remnashop"}
assert not s["remnashop"].get("depends_on")
volumes = {m["target"]: m for m in s["remnashop"]["volumes"]}
assert volumes["/jobs"]["read_only"]
assert volumes["/monitor/inbox"]["read_only"]
assert "/monitor/state" in volumes and "/npd" in volumes
assert s["remnashop"]["environment"]["NPD_ALLOW_SUBMISSION"]=="no"
assert s["npd-firefox"]["network_mode"]=="none"
print("OK · SQLite bot, embedded jobs, monitoring and isolated receipt services")
'
