"""Creates or resets a DES account, and makes an account an administrator. No self-serve signup by
design - see security.py. Run from the server's command line:

    python -m webapp.api.seed_users add des1@akowe.example "Jane Doe"
        prompts for a password; running it again for the same email resets that password

    python -m webapp.api.seed_users promote you@akowe.example
        makes an existing account an administrator (it can then open the Activity page);
        the password is not touched

Each of these is written to the activity log as a command-line action.
"""

import argparse
import getpass
import sys
from pathlib import Path

from sqlalchemy import select, update

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from . import audit, db, security  # noqa: E402

CLI = "(server command line)"


def add_user(email: str, full_name: str, is_admin: bool, password: str = None):
    """Creates the account, or resets the password of an existing one. An existing administrator stays
    one when the password is reset without --admin: this never takes the flag away."""
    db.init_db()
    email = email.lower().strip()
    if password is None:
        password = getpass.getpass(f"Password for {email}: ")
    if len(password) < 8:
        print("Password must be at least 8 characters.", file=sys.stderr)
        sys.exit(1)
    password_hash = security.hash_password(password)
    with db.engine.begin() as conn:
        existing = conn.execute(select(db.users.c.id, db.users.c.is_admin).where(db.users.c.email == email)).first()
        if existing:
            values = {"password_hash": password_hash, "full_name": full_name}
            if is_admin:
                values["is_admin"] = True
            conn.execute(update(db.users).where(db.users.c.id == existing[0]).values(**values))
            audit.record(conn, "password_reset", email=CLI, summary=f"Password reset for {email} ({full_name})",
                         details={"account": email})
            if is_admin and not existing[1]:
                audit.record(conn, "admin_granted", email=CLI, summary=f"{email} made an administrator",
                             details={"account": email})
            print(f"Updated {email}")
        else:
            conn.execute(db.users.insert().values(
                email=email, password_hash=password_hash, full_name=full_name, is_admin=is_admin))
            audit.record(conn, "account_added", email=CLI, summary=f"Account created for {email} ({full_name})"
                         + (" as an administrator" if is_admin else ""), details={"account": email, "admin": is_admin})
            print(f"Created {email}")


def promote(email: str) -> bool:
    """Makes an existing account an administrator. Returns False if there is no such account."""
    db.init_db()
    email = email.lower().strip()
    with db.engine.begin() as conn:
        row = conn.execute(select(db.users.c.id, db.users.c.is_admin).where(db.users.c.email == email)).first()
        if not row:
            print(f"There is no account for {email}. Create it first with the add command.", file=sys.stderr)
            return False
        if row[1]:
            print(f"{email} is already an administrator.")
            return True
        conn.execute(update(db.users).where(db.users.c.id == row[0]).values(is_admin=True))
        audit.record(conn, "admin_granted", email=CLI, summary=f"{email} made an administrator", details={"account": email})
    print(f"{email} is now an administrator.")
    return True


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="Create a DES account, or reset the password of an existing one")
    a.add_argument("email")
    a.add_argument("full_name")
    a.add_argument("--admin", action="store_true", help="also make this account an administrator")
    p = sub.add_parser("promote", help="Make an existing account an administrator (password unchanged)")
    p.add_argument("email")
    args = ap.parse_args()
    if args.cmd == "add":
        add_user(args.email, args.full_name, args.admin)
    elif args.cmd == "promote":
        sys.exit(0 if promote(args.email) else 1)


if __name__ == "__main__":
    main()
