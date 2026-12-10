#!/usr/bin/env python3
"""Delete an account at the owner's request, by phone number or email.

The website's /delete-account page lets people ask support by email instead of using the app:
workers have no delete button, and some people lose access to their phone. This runs the same
deletion as ``DELETE /api/v1/me`` (``profile_service.delete_account``): sessions end, personal
fields and records are erased, open tasks go back to the pool, the profile photo file is removed.

Check first that the request really comes from the account's owner (the email on the account, or
a code to its phone). Without ``--yes`` it only says whether a matching active account exists.

    deploy/compose.sh run --rm api python scripts/delete_account.py --phone 9876543210
    deploy/compose.sh run --rm api python scripts/delete_account.py --phone 9876543210 --yes
    deploy/compose.sh run --rm api python scripts/delete_account.py --email someone@example.com --yes
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.database import AsyncSessionLocal, async_engine  # noqa: E402
from app.repositories.user_repository import UserRepository  # noqa: E402
from app.services.auth_service import normalize_phone  # noqa: E402
from app.services.profile_service import delete_account_on_request  # noqa: E402


async def _run(phone: str | None, email: str | None, is_confirmed: bool) -> int:
    try:
        async with AsyncSessionLocal() as session:
            if not is_confirmed:
                repository = UserRepository(session)
                user = (
                    await repository.find_by_phone(normalize_phone(phone))
                    if phone
                    else await repository.find_by_email((email or "").strip())
                )
                if user is None or not user.is_active:
                    print("No active account matches. Nothing to delete.")
                    return 1
                print(f"Found active account {user.id} (role {user.role}). Re-run with --yes.")
                return 0
            deleted_id = await delete_account_on_request(session, phone=phone, email=email)
            if deleted_id is None:
                print("No active account matches. Nothing was deleted.")
                return 1
            print(f"Deleted account {deleted_id}.")
            return 0
    finally:
        await async_engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--phone", help="the account's phone number, with or without +91")
    who.add_argument("--email", help="the account's email address, exactly as stored")
    parser.add_argument("--yes", action="store_true", help="really delete (default: only check)")
    args = parser.parse_args()
    return asyncio.run(_run(args.phone, args.email, args.yes))


if __name__ == "__main__":
    sys.exit(main())
