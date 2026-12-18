"""Trusted backend command for provisioning administrators (Phase 14). There is no API for this by design.

    python -m app.admin_cli grant  --email user@example.com     # the account must already exist (sign up first)
    python -m app.admin_cli revoke --email user@example.com
    python -m app.admin_cli list

Runs with the backend's DATABASE_URL, writes an audit row for each change, and prints no passwords or tokens."""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import select

from app import audit
from app.db import get_sessionmaker
from app.models import User


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.admin_cli", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("grant", "revoke"):
        sub.add_parser(name).add_argument("--email", required=True)
    sub.add_parser("list")
    args = p.parse_args(argv)
    with get_sessionmaker()() as db:
        if args.cmd == "list":
            for u in db.scalars(select(User).where(User.is_admin.is_(True)).order_by(User.email)):
                print(u.email)
            return 0
        user = db.scalar(select(User).where(User.email == args.email.strip().lower()))
        if user is None:
            print("No such user (the account must sign up first).", file=sys.stderr)
            return 1
        if args.cmd == "grant" and not user.is_active:
            print("Refusing: the account is deactivated.", file=sys.stderr)
            return 1
        target = args.cmd == "grant"
        if user.is_admin == target:
            print(f"No change: admin={target}")
            return 0
        user.is_admin = target
        audit.record(db, None, "admin.grant" if target else "admin.revoke", "user", user.id)
        db.commit()
        print(f"admin={target} for {user.email}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
