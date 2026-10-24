# app.core.routers.laya_router.py
from typing import Any, Dict, Type

from fastapi import APIRouter, Depends, Form, HTTPException, Path
from httpx import HTTPStatusError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.core.config.database.db_async import get_db
from app.core.schemas.laya_schema import TranslationEvalRequest, TranslationEvalResponse
from app.core.services.laya_service import translation_eval_service
from app.core.types import ModelType


class LayaRouter:
    router: APIRouter
    model: Type[ModelType]

    def setup_routes(self):
        self.router.add_api_route(
            "/laya/test/",
            self.laya_single_test,
            methods=["POST"],
            openapi_extra={"x-request-schema": None},
        )
        # -----------------------------------------------------------------------------------------

        next_method = getattr(super(), "setup_routes", None)
        if next_method:
            next_method()

    async def laya_single_test(
        self,
        request: Request,
        source: str = Form(..., description="Оригинал."),
        translation: str = Form(..., description="Перевод."),
        # id: int = Path(..., description="id записи"),
        session: AsyncSession = Depends(get_db),
    ) -> TranslationEvalResponse:
        """
        тест анализа перевода
        """
        try:
            req: TranslationEvalRequest = TranslationEvalRequest(
                source=source, translation=translation
            )
            return await translation_eval_service.evaluate(req)
        except HTTPStatusError as e:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"laya /v1/systemone failed: "
                    f"{e.response.status_code} {e.response.text}"
                ),
            )
