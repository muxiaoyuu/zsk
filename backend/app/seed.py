# Creates local test or operator accounts from a trusted terminal.

import argparse
import asyncio
from getpass import getpass
from uuid import uuid4

from sqlalchemy import select

from .auth import password_hasher
from .db import Database
from .models import Department, User
from .settings import get_settings


async def create_account(username: str, department_name: str, password: str, *, is_admin: bool = False) -> None:
    """Create a department if needed and save the account with an Argon2id password hash."""
    settings = get_settings()
    db = Database(settings)
    try:
        async with db.sessions.begin() as session:
            existing = await session.scalar(
                select(User.id).where(User.tenant_id == settings.tenant_id, User.username == username)
            )
            if existing:
                raise ValueError("username already exists in the configured tenant")
            department_id = await session.scalar(
                select(Department.id).where(
                    Department.tenant_id == settings.tenant_id, Department.name == department_name
                )
            )
            if not department_id:
                department_id = str(uuid4())
                session.add(Department(id=department_id, tenant_id=settings.tenant_id, name=department_name))
                await session.flush()
            session.add(
                User(
                    id=str(uuid4()), tenant_id=settings.tenant_id, department_id=department_id,
                    username=username, password_hash=password_hasher.hash(password), active=True, is_admin=is_admin,
                )
            )
    finally:
        await db.close()


def main() -> None:
    """Read credentials from the terminal without putting the password on the process command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--username", required=True)
    parser.add_argument("--department", required=True)
    parser.add_argument("--admin", action="store_true", help="Create an administrator in the named department")
    args = parser.parse_args()
    username, department = args.username.strip(), args.department.strip()
    if not (1 <= len(username) <= 128 and 1 <= len(department) <= 128):
        parser.error("username and department must have between 1 and 128 characters")
    password = getpass("Password (at least 12 characters): ")
    if not 12 <= len(password) <= 128 or password != getpass("Confirm password: "):
        parser.error("password length or confirmation is invalid")
    try:
        asyncio.run(create_account(username, department, password, is_admin=args.admin))
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    print(f"Created {'administrator' if args.admin else 'user'} {username!r} in department {department!r}.")


if __name__ == "__main__":
    main()
