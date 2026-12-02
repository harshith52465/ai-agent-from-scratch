"""Manage API keys from the terminal.

    python keys.py create NAME     make a key (shown ONCE, only its hash is stored)
    python keys.py list            show all keys
    python keys.py revoke NAME     disable a key immediately
"""
import sys

import psycopg

from db import create_api_key, init_db, list_api_keys, revoke_api_key


def main() -> None:
    init_db()
    args = sys.argv[1:]
    if args[:1] == ["create"] and len(args) == 2:
        try:
            key = create_api_key(args[1])
        except psycopg.errors.UniqueViolation:
            sys.exit(f"A key named '{args[1]}' already exists.")
        print(f"API key for '{args[1]}' (copy it now, it cannot be shown again):\n\n  {key}\n")
    elif args[:1] == ["list"]:
        for id_, name, created, revoked in list_api_keys():
            status = f"REVOKED {revoked:%Y-%m-%d}" if revoked else "active"
            print(f"{id_:>3}  {name:<20} created {created:%Y-%m-%d %H:%M}  {status}")
    elif args[:1] == ["revoke"] and len(args) == 2:
        print("revoked" if revoke_api_key(args[1]) else "no active key with that name")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()