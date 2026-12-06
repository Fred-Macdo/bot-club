import uuid
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.orm_models import UserORM
from ..models.user import UserCreate, UserInDB, UserUpdate
from ..utils.security import get_password_hash


def _orm_to_user_in_db(user: UserORM) -> UserInDB:
    return UserInDB(
        _id=str(user.id),
        userName=user.userName,
        email=user.email,
        firstName=user.firstName or "",
        lastName=user.lastName or "",
        hashed_password=user.hashed_password or "",
        timezone=user.timezone,
        is_active=user.isActive,
        createdAt=user.createdAt,
    )


async def get_user_by_email(db: AsyncSession, email: str) -> Optional[UserInDB]:
    result = await db.execute(select(UserORM).where(UserORM.email == email))
    user = result.scalar_one_or_none()
    return _orm_to_user_in_db(user) if user else None


async def get_user_by_username(db: AsyncSession, username: str) -> Optional[UserInDB]:
    result = await db.execute(select(UserORM).where(UserORM.userName == username))
    user = result.scalar_one_or_none()
    return _orm_to_user_in_db(user) if user else None


async def get_user_by_id(db: AsyncSession, user_id: str) -> Optional[UserInDB]:
    try:
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None
    result = await db.execute(select(UserORM).where(UserORM.id == uid))
    user = result.scalar_one_or_none()
    return _orm_to_user_in_db(user) if user else None


# Backward-compatible alias
get_user_by_mongodb_id = get_user_by_id


async def create_user(db: AsyncSession, user: UserCreate) -> UserInDB:
    hashed_password = get_password_hash(user.password)
    orm_user = UserORM(
        userName=user.userName,
        email=user.email,
        firstName=user.firstName,
        lastName=user.lastName,
        hashed_password=hashed_password,
        timezone=user.timezone,
        isActive=user.isActive,
    )
    db.add(orm_user)
    await db.commit()
    await db.refresh(orm_user)
    return _orm_to_user_in_db(orm_user)


async def update_user(
    db: AsyncSession, user_id: str, user_update: UserUpdate
) -> Optional[UserInDB]:
    try:
        uid = uuid.UUID(str(user_id))
    except ValueError:
        return None

    result = await db.execute(select(UserORM).where(UserORM.id == uid))
    orm_user = result.scalar_one_or_none()
    if not orm_user:
        return None

    update_data = {k: v for k, v in user_update.model_dump().items() if v is not None}
    for key, value in update_data.items():
        if hasattr(orm_user, key):
            setattr(orm_user, key, value)

    await db.commit()
    await db.refresh(orm_user)
    return _orm_to_user_in_db(orm_user)


async def create_user_from_google(db: AsyncSession, google_user_info: dict) -> UserInDB:
    """Create a new user from Google OAuth data"""
    import random
    import secrets

    random_password = secrets.token_urlsafe(32)
    email = google_user_info.get("email")
    given_name = google_user_info.get("given_name", "")
    family_name = google_user_info.get("family_name", "")

    username = email.split("@")[0]
    existing_username = await get_user_by_username(db, username)
    if existing_username:
        username = f"{username}{random.randint(1000, 9999)}"

    orm_user = UserORM(
        userName=username,
        email=email,
        firstName=given_name or "User",
        lastName=family_name or "Name",
        timezone="America/New_York",
        isActive=True,
        auth_provider="google",
        google_id=google_user_info.get("sub"),
        hashed_password=get_password_hash(random_password),
    )
    db.add(orm_user)
    await db.commit()
    await db.refresh(orm_user)
    return _orm_to_user_in_db(orm_user)
