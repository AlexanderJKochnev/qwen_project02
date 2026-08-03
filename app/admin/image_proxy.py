# app.admin.image_proxy.py
# image_proxy.py
import httpx
from starlette.requests import Request
from starlette.responses import Response


async def image_proxy(request: Request):
    """
    Прокси-эндпоинт для загрузки изображений.
    Использует cookie из запроса для авторизации на целевом сервере.
    """
    # Получаем URL изображения из параметра запроса
    # Используем urllib.parse для безопасной обработки
    import urllib.parse
    url_param = request.query_params.get("url")
    if not url_param:
        return Response("Missing url parameter", status_code=400)

    target_url = urllib.parse.unquote(url_param)

    # Отправляем запрос к защищенному ресурсу, передавая cookie,
    # которые прислал браузер пользователя для административной панели.
    async with httpx.AsyncClient() as client:
        # Здесь мы передаем 'Cookie' из запроса административной панели
        # именно в нем хранится информация о сессии пользователя
        headers = {}
        if "cookie" in request.headers:
            headers["Cookie"] = request.headers["cookie"]

        # Если используется Bearer токен, его тоже можно передать
        if "authorization" in request.headers:
            headers["Authorization"] = request.headers["authorization"]

        response = await client.get(target_url, headers=headers)

        # Проксируем ответ от целевого сервера
        return Response(
            content=response.content,
            media_type=response.headers.get("content-type", "image/jpeg"),
            status_code=response.status_code,
        )
