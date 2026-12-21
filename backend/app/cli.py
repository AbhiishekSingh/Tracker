"""Command line tools.
  python -m app.cli create-user --email you@q1ssl.com --name "Urvish" --role admin
  python -m app.cli import-json data.json
  python -m app.cli new-secret
"""
import argparse
import getpass
import json
import secrets
import sys

from sqlalchemy import func, select


def main():
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    cu = sub.add_parser("create-user", help="Create a user (asks for the password)")
    cu.add_argument("--email", required=True)
    cu.add_argument("--name", required=True)
    cu.add_argument("--role", default="admin", choices=["admin", "manager", "developer", "viewer"])
    rp = sub.add_parser("reset-password", help="Set a new password for a user")
    rp.add_argument("--email", required=True)
    ij = sub.add_parser("import-json", help="Import data exported from the claude.ai tracker")
    ij.add_argument("path")
    ij.add_argument("--only-new", action="store_true", help="Add rows that do not exist yet; never change existing ones")
    sub.add_parser("new-secret", help="Print a random value for TRACKER_SECRET_KEY / TRACKER_MCP_TOKEN")
    a = ap.parse_args()

    if a.cmd == "new-secret":
        print(secrets.token_urlsafe(40))
        return

    from .auth import hash_pw
    from .db import SessionLocal, User, init_db
    init_db()

    if a.cmd in ("create-user", "reset-password"):
        pw = getpass.getpass("Password (10+ characters): ")
        if pw != getpass.getpass("Repeat password: "):
            sys.exit("Passwords do not match")
        with SessionLocal() as s:
            u = s.scalar(select(User).where(func.lower(User.email) == a.email.lower()))
            if a.cmd == "create-user":
                if u:
                    sys.exit("That email already exists")
                s.add(User(email=a.email.lower(), name=a.name, role=a.role, password_hash=hash_pw(pw)))
            else:
                if not u:
                    sys.exit("No user with that email")
                u.password_hash = hash_pw(pw)
                u.session_version += 1
            s.commit()
        print("Done")
    elif a.cmd == "import-json":
        from .store import import_state
        with open(a.path, encoding="utf-8") as f:
            print(import_state(json.load(f), "Import", only_new=a.only_new))


if __name__ == "__main__":
    main()
