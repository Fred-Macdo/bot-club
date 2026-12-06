import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ..crud.user import get_user_by_id, update_user
from ..database.orm_models import UserORM
from ..dependencies import get_current_user_from_token, get_db
from ..models.user import UserInDB, UserProfile, UserUpdate
from ..utils.security import verify_password
from .auth import _clear_auth_cookie

router = APIRouter()


@router.get("/me", response_model=UserProfile)
async def get_current_user_profile(
    current_user: UserInDB = Depends(get_current_user_from_token),
):
    """Get current user's profile"""
    return UserProfile(**current_user.model_dump())


@router.put("/me", response_model=UserProfile)
async def update_current_user_profile(
    user_update: UserUpdate,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Update current user's profile"""
    updated_user = await update_user(db, str(current_user.id), user_update)
    if not updated_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
        )
    return UserProfile(**updated_user.model_dump())


@router.get("/profile/{user_id}", response_model=UserProfile)
async def get_user_profile(
    user_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: UserInDB = Depends(get_current_user_from_token),
):
    """Get any user's profile by ID (for viewing other users)"""
    try:
        user = await get_user_by_id(db, user_id)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="User not found"
            )
        return UserProfile(**user.model_dump())
    except HTTPException:
        raise
    except Exception as e:
        print(f"Error fetching user profile: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid user ID"
        )


class DeleteAccountRequest(BaseModel):
    password: str


@router.delete("/me")
async def delete_account(
    body: DeleteAccountRequest,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Permanently delete the current user's account and all associated data (via ON DELETE CASCADE)."""
    if not verify_password(body.password, current_user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incorrect password",
        )

    uid = uuid.UUID(str(current_user.id))
    await db.execute(delete(UserORM).where(UserORM.id == uid))
    await db.commit()

    response = Response(status_code=200)
    response.body = b'{"message":"Account deleted"}'
    response.media_type = "application/json"
    _clear_auth_cookie(response)
    return response
