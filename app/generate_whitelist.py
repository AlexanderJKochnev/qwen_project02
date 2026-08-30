import os
import sys

# Находим путь к папке, которая на один уровень выше самого скрипта
# Если скрипт лежит в /app/app/generate_whitelist.py, то parent_dir будет /app
script_dir = os.path.dirname(os.path.abspath(__file__))
parent_dir = os.path.dirname(script_dir)

# Принудительно добавляем её в пути поиска модулей Python
sys.path.insert(0, parent_dir)
sys.path.insert(0, script_dir)
# docker exec prod-app-1 python3 /app/generate_whitelist.py && docker exec prod-nginx nginx -s reload
# Добавляем текущую директорию в пути, чтобы Python мог импортировать main.py
# sys.path.append(os.path.dirname(os.path.abspath(__file__)))

try:
    # Импортируем объект FastAPI (замените 'app', если в main.py он назван по-другому, например 'api')
    from app.main import app
except ImportError as e:
    print(f"Ошибка импорта main.py: {e}")
    sys.exit(1)

# Путь к примонтированной общей папке внутри контейнера бэкенда
OUTPUT_PATH = "/app/shared_nginx_config/auto_routes.conf"


def generate_nginx_whitelist():
    routes_first_level = set()

    # Программно перебираем абсолютно все роуты, зарегистрированные в FastAPI
    for route in app.routes:
        path = route.path  # Получаем строку пути, например: "/docs" или "/api/v1/items"
        if path and path != "/":
            # Выделяем только первый уровень (например, из "/api/v1" получаем "api")
            parts = path.strip("/").split("/")
            if parts:
                routes_first_level.add(parts[0])

    # Записываем в формате Nginx Map
    try:
        os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
        with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
            f.write("# Generated automatically from FastAPI app.routes\n")
            for route in sorted(routes_first_level):
                # Разрешаем сам роут первого уровня и всю его динамическую вложенность
                f.write(f'"~^/{route}($|/)" 1;\n')
        print(
            f"Успешно сгенерировано {len(routes_first_level)} базовых роутов в {OUTPUT_PATH}"
        )
    except Exception as e:
        print(f"Ошибка записи файла: {e}")
        sys.exit(1)


if __name__ == "__main__":
    generate_nginx_whitelist()
