"""Command-line administrator bootstrap; no fixed password is supplied."""

from __future__ import annotations

import argparse
import getpass

from .. import db
from .bootstrap import bootstrap_admin


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--display-name")
    parser.add_argument(
        "--password-env",
        default="HELPDESK_ADMIN_PASSWORD",
        help="environment variable read for the password (default: %(default)s)",
    )
    args = parser.parse_args()
    import os

    password = os.getenv(args.password_env) or getpass.getpass(
        "Administrator password: "
    )
    engine = db.create_db_engine()
    factory = db.create_session_factory(engine)
    try:
        account = bootstrap_admin(
            factory,
            args.email,
            password,
            display_name=args.display_name,
        )
        print(f"administrator ready: {account.email}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
