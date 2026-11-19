# app/tools/fill_search_content.py
"""
deprecated
"""

from sqlalchemy import create_engine, text
from app.core.config.database.db_config import settings_db

DB_URL = settings_db.django_database_url
if "postgresql+asyncpg://" in DB_URL:
    DB_URL = DB_URL.replace("postgresql+asyncpg://", "postgresql://")

engine = create_engine(DB_URL)

BATCH = 1000
with engine.begin() as conn:
    total = conn.execute(text("SELECT count(*) FROM drinks")).scalar()
    print(f"drinks: {total}")
    done = 0
    while True:
        # берём порцию drinks, у которых ещё не считали (по id)
        rows = conn.execute(
            text("""
            SELECT id FROM drinks
            WHERE id > :last
            ORDER BY id
            LIMIT :n
        """),
            {"last": locals().get("last", 0), "n": BATCH},
        ).fetchall()
        if not rows:
            break
        ids = [r[0] for r in rows]
        # вызываем функцию для каждого
        conn.execute(
            text(
                "SELECT refresh_items_search_content(id) FROM drinks WHERE id = ANY(:ids)"
            ),
            {"ids": ids},
        )
        done += len(ids)
        last = ids[-1]
        print(f"  {done}/{total} (last id={last})")
print("Готово.")
