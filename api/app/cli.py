"""Admin commands. Run inside the api container, for example:

docker compose exec api python -m app.cli create-user --role professor --email p@example.edu --name "Prof X"
docker compose -f docker-compose.yml -f docker-compose.demo.yml exec api python -m app.cli seed-demo
docker compose exec api python -m app.cli verify-bundle bundle.json
docker compose exec api python -m app.cli reset-password someone@example.edu
docker compose exec api python -m app.cli reset-password someone@example.edu --link --base-url https://lab.example
"""

import argparse
import base64
import json
import secrets
import sys

from app.auth import (
    RESET_LINK_HOURS,
    close_open_reset_links,
    end_other_sessions,
    find_user_by_email,
    hash_password,
    new_reset_link,
)
from app.db import new_session
from app.event_log import append_password_reset
from app.export import public_key_raw, verify_bundle
from app.models import User


def create_user(args) -> int:
    password = args.password or secrets.token_urlsafe(12)
    with new_session() as db:
        if find_user_by_email(db, args.email):
            print(f"A user with email {args.email} already exists.", file=sys.stderr)
            return 1
        db.add(
            User(
                email=args.email.strip().lower(),
                name=args.name,
                role=args.role,
                password_hash=hash_password(password),
            )
        )
        db.commit()
    print(f"Created {args.role} {args.email}")
    if not args.password:
        print(f"Temporary password: {password}")
    return 0


def reset_password(args) -> int:
    """Sets a new temporary password (printed), or with --link prints a one-time reset link.
    Either way every login of the account ends; with --link that happens when the link is used.
    Either way older open reset links stop working, and a password_reset event (by_role "admin",
    stage "admin_reset" or "link_created") goes into every workspace of the account."""
    with new_session() as db:
        user = find_user_by_email(db, args.email)
        if user is None:
            print(f"No user with email {args.email}.", file=sys.stderr)
            return 1
        if args.link:
            link = new_reset_link(db, user, created_by=None)
            append_password_reset(db, user.id, "link_created", "admin", None, None)
            db.commit()
            print(f"Reset link for {user.email}, valid for {RESET_LINK_HOURS} hours, works once:")
            print(args.base_url.rstrip("/") + link["path"])
            return 0
        password = secrets.token_urlsafe(12)
        user.password_hash = hash_password(password)
        close_open_reset_links(db, user.id)
        end_other_sessions(db, user.id)
        append_password_reset(db, user.id, "admin_reset", "admin", None, None)
        db.commit()
    print(f"New password for {args.email} (every login was ended): {password}")
    print("Ask them to change it after logging in.")
    return 0


def seed_demo(_args) -> int:
    """The demo course, its 20 fake students and the named demo accounts; only what is missing."""
    from app.config import get_settings
    from app.seed import PROFESSOR_EMAIL, ensure_demo_data
    from app.tutor.embeddings import get_embedder

    if not get_settings().demo_mode:
        print(
            "seed-demo only runs in demo mode: demo accounts have a known password. Start the demo "
            "stack instead (docker-compose.demo.yml, see README); it seeds itself.",
            file=sys.stderr,
        )
        return 1
    with new_session() as db:
        result = ensure_demo_data(db, get_embedder())
    if result.get("skipped"):
        print(f"Demo data: {result['skipped']}", file=sys.stderr)
        return 1
    if not result["created"] and not result["added"]:
        print("Demo data already exists.")
    else:
        print(f"Demo data created. Log in as {PROFESSOR_EMAIL} or student01@demo.classcoder")
        print(f"Password for every demo account: {result['password']}")
    return 0


def verify(args) -> int:
    with open(args.bundle, encoding="utf-8") as handle:
        bundle = json.load(handle)
    raw = base64.b64decode(args.public_key) if args.public_key else public_key_raw()
    checks = verify_bundle(bundle, raw)
    print(json.dumps(checks, indent=2))
    return 0 if checks["valid"] else 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)

    user = commands.add_parser("create-user", help="Create a professor or admin account")
    user.add_argument("--email", required=True)
    user.add_argument("--name", required=True)
    user.add_argument("--role", choices=["professor", "admin"], default="professor")
    user.add_argument("--password", help="If left out, a temporary password is printed")
    user.set_defaults(handler=create_user)

    reset = commands.add_parser("reset-password", help="Set a temporary password or make a reset link")
    reset.add_argument("email")
    reset.add_argument("--link", action="store_true", help="Print a one-time reset link instead")
    reset.add_argument("--base-url", default="", help="Put in front of the link, e.g. https://lab.example")
    reset.set_defaults(handler=reset_password)

    seed = commands.add_parser("seed-demo", help="Create the demo course and demo accounts")
    seed.set_defaults(handler=seed_demo)

    check = commands.add_parser("verify-bundle", help="Check an exported replay bundle")
    check.add_argument("bundle")
    check.add_argument("--public-key", help="Base64 Ed25519 public key; defaults to this server's key")
    check.set_defaults(handler=verify)

    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    raise SystemExit(main())
