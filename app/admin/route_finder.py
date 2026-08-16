from loguru import logger

# Настраиваем логгер, если он еще не настроен
# logging.basicConfig(level = logging.INFO)
# logger = logging.getLogger("admin_routes")


def log_all_admin_routes(app):
    logger.info("=== НАЧАЛО СПИСКА ВСЕХ РОУТОВ ПРИЛОЖЕНИЯ ===")

    # 1. Сначала проходим по главным роутам самого приложения
    for route in app.routes:
        # 2. Если находим маунт админки (обычно он называется 'admin' или 'panel')
        if hasattr(route, "app") and hasattr(route.app, "routes"):
            admin_mount_name = route.name  # Имя маунта (например, 'admin')
            admin_base_path = route.path  # Базовый путь (например, '/panel')

            logger.info(
                f"➡ Найден маунт админки: '{admin_mount_name}' на пути '{admin_base_path}'"
            )
            logger.info(f"--- Внутренние роуты starlette-admin ---")

            # 3. Вытаскиваем все скрытые внутренние роуты админки
            for admin_route in route.app.routes:
                # Формируем полное имя, которое нужно передавать в request.url_for
                full_route_name = (
                    f"{admin_mount_name}:{admin_route.name}"
                    if admin_route.name
                    else "БЕЗ ИМЕНИ"
                )

                # Полный путь на сервере
                full_path = f"{admin_base_path.rstrip('/')}{admin_route.path}"

                logger.info(
                    f"Имя для url_for ➡ '{full_route_name}' | "
                    f"Полный путь ➡ {full_path} | "
                    f"Методы ➡ {getattr(admin_route, 'methods', ['GET'])}"
                )
        else:
            # Обычные роуты вашего приложения (вне админки)
            logger.info(f"Глобальный роут ➡ имя: '{route.name}' | путь: {route.path}")

    logger.info("=== КОНЕЦ СПИСКА ВСЕХ РОУТОВ ===")


# --- ПРИМЕР ПОДКЛЮЧЕНИЯ В КОД ---
# Предположим, у вас есть: app = Starlette(...) или app = FastAPI(...)
# И вы примонтировали админку: admin.mount_to(app)

# Вызываем функцию сразу после монтирования:
