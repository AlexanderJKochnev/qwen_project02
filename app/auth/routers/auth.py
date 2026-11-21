# app/auth/routers/auth.py
"""
authorisation route
"""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.repository import UserRepository
from app.auth.schemas import MobileLoginRequest, MobileTokenResponse, Token
from app.auth.utils import ACCESS_TOKEN_EXPIRE_MINUTES, create_access_token
from app.core.config.database.db_async import get_db
from app.core.config.project_config import settings

prefix = settings.AUTH_PREFIX

router = APIRouter(prefix=f"/{prefix}", tags=[f"{prefix}"])

user_repo = UserRepository()


@router.post(
    "/token",
    response_model=Token,
    include_in_schema=False,
)
async def login_for_access_token(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    session: AsyncSession = Depends(get_db),
):
    user = await user_repo.authenticate(form_data.username, form_data.password, session)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user.username}, expires_delta=access_token_expires
    )
    return {"access_token": access_token, "token_type": "bearer"}


@router.post(
    "/say_bay",
    response_model=MobileTokenResponse,
    include_in_schema=False,
)
async def login_mobile(
    credentials: MobileLoginRequest,
    session: AsyncSession = Depends(get_db),
):
    user = await user_repo.authenticate(
        credentials.username, credentials.password, session
    )
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
        )

    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = create_access_token(
        data={"sub": user.username}, expires_delta=access_token_expires
    )
    return {"access_token": access_token}
