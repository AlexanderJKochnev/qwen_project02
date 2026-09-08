# app/preact/delete/router.py
from fastapi import Request, Depends, HTTPException, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from app.preact.core.router import PreactRouter
from app.core.config.database.db_async import get_db
from app.core.schemas.base import DeleteResponse


class DeleteRouter(PreactRouter):
    def __init__(self):
        super().__init__(prefix="delete", method="DELETE", tier=2)

    def __source_generator__(self, source: dict):
        """
        генератор для создания роутов
        """
        return (
            (f"/{key}" + "/{id}", DeleteResponse, None) for key, val in source.items()
        )

    async def endpoint(
        self,
        request: Request,
        id: int,
        background_tasks: BackgroundTasks,
        session: AsyncSession = Depends(get_db),
    ) -> DeleteResponse:
        """
        Удаление одной записи по id
        """
        current_path = request.url.path
        pref, _ = self.__path_decoder__(current_path, 2)
        model = self.source.get(pref)
        service = self.get_service(model)
        try:
            await service.delete(request, id, background_tasks, session)
            return DeleteResponse(
                success=True, deleted_count=1, message=f"record with {id=}"
            )
        except ValueError:
            raise HTTPException(status_code=404, detail=f"record with {id=} not found")
        except PermissionError as e:
            raise HTTPException(status_code=409, detail=f"{id=}, {str(e)}")
        except Exception as e:
            raise HTTPException(status_code=409, detail=f"{id=}, {str(e)}")
