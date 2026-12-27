"""Run from the root of a fresh seller deployment. No bot secrets in the probe."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bot"), str(ROOT / "monitoring")]
from src.monitoring.observer import Plan
import sequence

DIR = ROOT / "data/monitor"
PROFILE = DIR / "service.toml"
CANDIDATE = DIR / "candidate.json"
ACTIVE = DIR / "sequence.json"
ROUTE = DIR / "route.json"
REPORTS = DIR / "inbox/vpn"
PROBE = ["docker", "compose", "-p", "starterkit-probe", "-f", "monitoring/sequence.compose.yml"]


def route(candidate, profile, owner, bot, chat, topic, period):
    jobs = sequence.load(candidate)
    if next(iter(jobs.values()))[2][1] != hashlib.sha256(profile.read_bytes()).hexdigest():
        raise ValueError("Profile changed")
    raw = dict(owner=owner, bot=bot, chat=chat, topic=topic,
               nodes={"vpn": {"roles": ["vpn-path"], "streams": dict.fromkeys(jobs, period)}})
    Plan.load(raw, owner, bot)
    return raw


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def run(args):
    os.chdir(ROOT)
    os.umask(0o077)
    if PROFILE.is_symlink() or not PROFILE.is_file() or PROFILE.stat().st_mode & 0o077:
        sys.exit("Provide data/monitor/service.toml as a private regular file (chmod 600).")
    if not re.fullmatch(r"[a-z0-9][a-z0-9./:_@-]+",args.base):
        raise ValueError
    ipaddress.ip_address(args.dns)
    url = urlsplit(args.control)
    if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
        raise ValueError
    if not Path("bot/.env").is_file():
        sys.exit("Run the bot installer first. Missing bot/.env.")
    if args.apply and not CANDIDATE.is_file():
        sys.exit("Missing candidate.json. Run discovery without --apply first.")
    settings = dict(line.split("=",1) for line in Path("bot/.env").read_text().splitlines()
                    if line.startswith(("BOT_OWNER_ID=", "BOT_TOKEN=", "DATABASE_SQLITE_PATH=")))
    owner, bot = int(settings["BOT_OWNER_ID"]), int(settings["BOT_TOKEN"].split(":")[0])
    subprocess.run(["sh", "scripts/preflight.sh","monitor"], check=True)
    subprocess.run(["docker","image","inspect","--format","{{.Id}}",args.base],check=True,
                   stdout=subprocess.DEVNULL)
    REPORTS.mkdir(parents=True,exist_ok=True)
    (DIR / "state").mkdir(exist_ok=True)
    env = dict(PROBE_BASE=args.base, UPLINK_DNS=args.dns, CONTROL_URL=args.control,
               SEQUENCE_CONFIG=str(ACTIVE if args.apply else PROFILE),
               SERVICE_PROFILE=str(PROFILE), REPORT_DIR=str(REPORTS), CHECK_SECONDS=str(args.period))
    def probe(*command, **kwargs):
        return subprocess.run(PROBE+list(command), env={**os.environ,**env},check=True,**kwargs)
    if not args.apply:
        CANDIDATE.unlink(missing_ok=True)
        probe("build","probe")
        data = probe("run","--rm","-T","--no-deps","-e","DISCOVER_ONLY=1","probe",
                     stdout=subprocess.PIPE).stdout
        write(CANDIDATE, data)
    raw = route(CANDIDATE,PROFILE,owner,bot,args.chat,args.topic,args.period)
    content = CANDIDATE.read_bytes()
    approval = hashlib.sha256(content+json.dumps([raw,env | {"SEQUENCE_CONFIG":str(ACTIVE)}],
                                 sort_keys=True).encode()).hexdigest()
    if not args.apply:
        print("Review data/monitor/candidate.json privately with the provider before approving.")
        print("Approval fingerprint", approval)
        return
    if args.apply != approval:
        sys.exit("Approval does not match. Review discovery again.")
    if ROUTE.exists() and json.loads(ROUTE.read_text()) != raw:
        raise ValueError("Archive the previous monitoring deployment before changing the route")
    if ACTIVE.exists() and ACTIVE.read_bytes()!=content:
        raise ValueError("Archive the previous profile before replacing it")
    write(ACTIVE, content)
    write(ROUTE,json.dumps(raw).encode())
    probe("config","-q")
    sqlite = bool(settings.get("DATABASE_SQLITE_PATH"))
    overlay = ["-f","docker-compose.sqlite.yml"] if sqlite else []
    workers = [] if sqlite else ["remnashop-taskiq-worker","remnashop-taskiq-scheduler"]
    subprocess.run(["docker","compose","-f","docker-compose.yml",*overlay,
                    "-f","monitoring/sqlite.example.yml" if sqlite else "monitoring/worker.example.yml","up","-d","--no-deps",
                    "--no-build","--force-recreate","remnashop",*workers],check=True)
    probe("up","-d","--no-build","--pull","never")
    (DIR / "enabled").touch()
    print("Owner must privately send /monitor_on with the approved chat and optional topic.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base",default="starterkit-base:local")
    parser.add_argument("--chat",type=int,required=True)
    parser.add_argument("--topic",type=int)
    parser.add_argument("--period",type=int,default=120,choices=range(30,601),metavar="SECONDS")
    parser.add_argument("--dns",required=True)
    parser.add_argument("--control",required=True)
    parser.add_argument("--apply")
    try:
        run(parser.parse_args())
    except subprocess.CalledProcessError as exc:
        if exc.cmd[:3] == ["docker","image","inspect"]:
            sys.exit("Local runtime image missing. Build the trusted base in docs/admin.md.")
        if exc.cmd[0] == "sh":
            sys.exit("Monitoring preflight failed. Check dependencies and TUN.")
        sys.exit("Docker monitoring step failed. Check the build, exits and local services.")
    except (OSError,ValueError,KeyError,TypeError):
        sys.exit("Setup incomplete. Verify local image, profile, stable exits, approval and route.")
