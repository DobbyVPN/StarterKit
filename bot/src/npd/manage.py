"""Local operator tool. No Telegram commands, credentials or URLs in output."""

import argparse
from contextlib import closing
from uuid import UUID

from .ledger import ROOT, change, connect, initialize


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("init").add_argument("shop")
    sub.add_parser("list")
    for action in ("resolved", "retry-delivery", "retry-check"):
        sub.add_parser(action).add_argument("payment", type=UUID)
    args = parser.parse_args()
    if args.action == "init":
        initialize(ROOT, args.shop)
        return
    with closing(connect()) as db:
        if args.action == "list":
            for row in db.execute("SELECT state,count(*) FROM jobs GROUP BY state"):
                print(*row)  # noqa: T201 - local CLI
            for row in db.execute("""SELECT payment,state,amount FROM jobs
                                    WHERE state NOT IN ('sent','resolved','sandbox')"""):
                print(*row)  # noqa: T201 - local CLI
            return
        ok: int
        key = str(args.payment)
        if args.action == "retry-delivery":
            ok = change(db, key, "delivery", "ready", attempts=0, due=0)
        elif args.action == "retry-check":
            # Only states where the issuer has never tried to register this income.
            with db:
                ok = db.execute(
                    """DELETE FROM jobs WHERE payment=?
                    AND state IN ('check','auth','stale','invalid')""",
                    (key,),
                ).rowcount
        else:
            with db:
                ok = db.execute(
                    """UPDATE jobs SET state='resolved', receipt=NULL
                    WHERE payment=? AND state IN
                    ('held','unknown','check','auth','invalid','refund','delivery','stale')""",
                    (key,),
                ).rowcount
        if not ok:
            raise SystemExit("Payment missing or transition forbidden")


if __name__ == "__main__":
    main()
