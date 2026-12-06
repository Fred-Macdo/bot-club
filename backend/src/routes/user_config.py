from datetime import datetime, timezone
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.orm_models import UserConfigORM
from ..dependencies import get_current_user_from_token, get_db
from ..models.user import UserInDB
from ..models.user_config import ConfigEncryption, UserConfigResponse

router = APIRouter()


@router.get("/", response_model=Optional[UserConfigResponse])
async def get_user_config(
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Get user configuration"""
    try:
        uid = uuid.UUID(str(current_user.id))
        result = await db.execute(
            select(UserConfigORM).where(UserConfigORM.user_id == uid)
        )
        cfg = result.scalar_one_or_none()
        if not cfg:
            return None

        return UserConfigResponse(
            alpaca_paper_api_key=cfg.alpaca_paper_api_key,
            alpaca_paper_secret_key=ConfigEncryption.decrypt_value(
                cfg.alpaca_paper_secret_key
            )
            if cfg.alpaca_paper_secret_key
            else None,
            alpaca_paper_endpoint=cfg.alpaca_paper_endpoint,
            alpaca_live_api_key=cfg.alpaca_live_api_key,
            alpaca_live_secret_key=ConfigEncryption.decrypt_value(
                cfg.alpaca_live_secret_key
            )
            if cfg.alpaca_live_secret_key
            else None,
            alpaca_live_endpoint=cfg.alpaca_live_endpoint,
            polygon_api_key_name=cfg.polygon_api_key_name,
            polygon_secret_key=ConfigEncryption.decrypt_value(cfg.polygon_api_key)
            if cfg.polygon_api_key
            else None,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error retrieving configuration: {str(e)}",
        )


@router.post("/alpaca")
async def save_alpaca_config(
    config_data: dict,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Save Alpaca configuration (paper or live)"""
    try:
        uid = uuid.UUID(str(current_user.id))
        result = await db.execute(
            select(UserConfigORM).where(UserConfigORM.user_id == uid)
        )
        cfg = result.scalar_one_or_none()
        if not cfg:
            cfg = UserConfigORM(user_id=uid)
            db.add(cfg)

        if "alpaca_paper_api_key" in config_data:
            cfg.alpaca_paper_api_key = config_data["alpaca_paper_api_key"]
            if config_data.get("alpaca_paper_secret_key"):
                cfg.alpaca_paper_secret_key = ConfigEncryption.encrypt_value(
                    config_data["alpaca_paper_secret_key"]
                )
            if config_data.get("alpaca_paper_endpoint"):
                cfg.alpaca_paper_endpoint = config_data["alpaca_paper_endpoint"]

        if "alpaca_live_api_key" in config_data:
            cfg.alpaca_live_api_key = config_data["alpaca_live_api_key"]
            if config_data.get("alpaca_live_secret_key"):
                cfg.alpaca_live_secret_key = ConfigEncryption.encrypt_value(
                    config_data["alpaca_live_secret_key"]
                )
            if config_data.get("alpaca_live_endpoint"):
                cfg.alpaca_live_endpoint = config_data["alpaca_live_endpoint"]

        cfg.updated_at = datetime.now(timezone.utc)
        await db.commit()
        return {"message": "Alpaca configuration saved successfully"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error saving Alpaca configuration: {str(e)}",
        )


@router.post("/polygon")
async def save_polygon_config(
    config_data: dict,
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Save Polygon configuration"""
    try:
        uid = uuid.UUID(str(current_user.id))
        result = await db.execute(
            select(UserConfigORM).where(UserConfigORM.user_id == uid)
        )
        cfg = result.scalar_one_or_none()
        if not cfg:
            cfg = UserConfigORM(user_id=uid)
            db.add(cfg)

        if config_data.get("polygon_api_key_name"):
            cfg.polygon_api_key_name = config_data["polygon_api_key_name"]
        if config_data.get("polygon_secret_key"):
            cfg.polygon_api_key = ConfigEncryption.encrypt_value(
                config_data["polygon_secret_key"]
            )

        cfg.updated_at = datetime.now(timezone.utc)
        await db.commit()
        return {"message": "Polygon configuration saved successfully"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error saving Polygon configuration: {str(e)}",
        )


@router.delete("/alpaca")
async def delete_alpaca_config(
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Delete Alpaca configuration"""
    try:
        uid = uuid.UUID(str(current_user.id))
        result = await db.execute(
            select(UserConfigORM).where(UserConfigORM.user_id == uid)
        )
        cfg = result.scalar_one_or_none()
        if cfg:
            cfg.alpaca_paper_api_key = None
            cfg.alpaca_paper_secret_key = None
            cfg.alpaca_paper_endpoint = "https://paper-api.alpaca.markets"
            cfg.alpaca_live_api_key = None
            cfg.alpaca_live_secret_key = None
            cfg.alpaca_live_endpoint = "https://api.alpaca.markets"
            cfg.updated_at = datetime.now(timezone.utc)
            await db.commit()
        return {"message": "Alpaca configuration deleted successfully"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error deleting Alpaca configuration: {str(e)}",
        )


@router.delete("/polygon")
async def delete_polygon_config(
    current_user: UserInDB = Depends(get_current_user_from_token),
    db: AsyncSession = Depends(get_db),
):
    """Delete Polygon configuration"""
    try:
        uid = uuid.UUID(str(current_user.id))
        result = await db.execute(
            select(UserConfigORM).where(UserConfigORM.user_id == uid)
        )
        cfg = result.scalar_one_or_none()
        if cfg:
            cfg.polygon_api_key_name = None
            cfg.polygon_api_key = None
            cfg.updated_at = datetime.now(timezone.utc)
            await db.commit()
        return {"message": "Polygon configuration deleted successfully"}
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error deleting Polygon configuration: {str(e)}",
        )
