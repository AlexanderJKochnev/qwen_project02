# app.core.config.routes_whitelist.py
"""
генератор белого списка роутов fastapi
"""

import os
from fastapi import FastAPI
from contextlib import asynccontextmanager


# Функция генерации белого списка для Nginx
def generate_nginx_whitelist(app: FastAPI):
    output_path = "app/shared_nginx_config/auto_routes.conf"
    routes_first_level = set()

    # Собираем все роуты первого уровня
    for route in app.routes:
        path = getattr(route, "path", None)
        if path and path != "/":
            parts = path.strip("/").split("/")
            if parts and parts[0]:
                routes_first_level.add(parts[0])

    try:
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write("# Generated automatically from FastAPI lifespan\n")
            for route in sorted(routes_first_level):
                f.write(f'"~^/{route}($|/)" 1;\n')
        print(
            f"🎉 [Nginx Whitelist] Успешно сгенерировано {len(routes_first_level)} роутов."
        )
    except Exception as e:
        print(f"❌ [Nginx Whitelist] Ошибка записи файла: {e}")
