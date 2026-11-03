# app.core.utils.ahocorassick.py
"""
алгоритм поиска aho corasick
"""

import asyncio
import ahocorasick
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

import re
import unicodedata

from app.core.utils.background_tasks import get_pool, redis_free_task
from app.core.utils.pydantic_utils import get_service

# Глобальные хранилища для боров и блокировка от состояния гонки
_extractors = {}
_lock = asyncio.Lock()


async def get_extractor(
    task_type: str, session: AsyncSession, db_filter: dict
) -> ahocorasick.Automaton:
    """
    Ленивая инициализация нужного бора. При первом вызове загружает данные из БД.
    Отказоустойчиво регистрирует имя бора в Redis.
    """
    global _extractors
    translatehelpservice = get_service("TranslateHelper")

    if task_type not in _extractors:
        async with _lock:
            # Double-check под блокировкой для безопасного асинхронного доступа
            if task_type not in _extractors:
                term_to_data = await translatehelpservice.get_dict(session, db_filter)

                auto = ahocorasick.Automaton()
                if term_to_data:
                    for term, val in term_to_data.items():
                        auto.add_word(term.lower(), (len(term), val))

                auto.make_automaton()
                _extractors[task_type] = auto

                # --- ГИБКАЯ РЕГИСТРАЦИЯ В REDIS С ОТКАЗОУСТОЙЧИВОСТЬЮ ---
                try:
                    pool = await get_pool()  # Получаем ваш пул Redis
                    await pool.sadd("active_aho_boras", task_type)
                    logger.debug(f"Бор '{task_type}' успешно зарегистрирован в Redis")
                except Exception as redis_err:
                    # Если Redis недоступен, просто пишем warning. Приложение НЕ падает.
                    logger.warning(
                        f"Redis недоступен при регистрации бора '{task_type}': {redis_err}. "
                        f"Используется локальный режим."
                    )

    return _extractors[task_type]


def clean_text_with_aho(
    text: str, auto: ahocorasick.Automaton, deep: bool = True
) -> str:
    """
    Заменяет мусорные подстроки. Работает через индексы за один проход,
    не ломает индексы при изменении длины строки и сохраняет регистр полезного текста.
    text: очищаемый текст
    auto: бор ahocorasick
    deep: предочистка от разметки (медленно)
    """
    if not text:
        return text
    if deep:
        text = clean_text_without_aho(text)

    lower_text = text.lower()
    matches = []

    # Сбор всех совпадений мусора
    for end_idx, (word_len, replacement) in auto.iter(lower_text):
        start_idx = end_idx - word_len + 1
        matches.append((start_idx, end_idx + 1, replacement))

    if not matches:
        return text

    # Сортируем совпадения по позиции начала
    matches.sort(key=lambda x: x[0])

    result = []
    last_idx = 0

    for start, end, replacement in matches:
        # Исключаем перекрывающиеся или вложенные совпадения
        if start < last_idx:
            continue
        # Добавляем чистый кусок текста ДО мусора
        result.append(text[last_idx:start])
        # Добавляем замену (например, пустую строку или пробел)
        result.append(replacement)
        last_idx = end

    # Добавляем оставшийся хвост строки
    result.append(text[last_idx:])
    return "".join(result)


def get_translations_with_aho_old(text: str, auto: ahocorasick.Automaton) -> dict:
    """
    Находит все совпадения для подсказок перевода.
    Возвращает словарь {слово_из_текста: set_вариантов} с сохранением регистра ключа.
    """
    if not text:
        return {}

    lower_text = text.lower()
    hints = {}

    for end_idx, (word_len, translation_data) in auto.iter(lower_text):
        start_idx = end_idx - word_len + 1
        # Извлекаем оригинальное написание слова из исходного текста
        original_word = text[start_idx : end_idx + 1]

        # Гарантируем, что на выходе будет set, даже если в БД лежит одиночная строка
        if isinstance(translation_data, (set, list)):
            hints[original_word] = set(translation_data)
        else:
            hints[original_word] = {str(translation_data)}

    return hints


def get_translations_with_aho(text: str, auto: ahocorasick.Automaton) -> dict:
    """
    Находит все совпадения для подсказок перевода.
    Исключает вложенные короткие слова с помощью линейного массива занятых индексов.
    """
    try:
        if not text:
            return {}

        lower_text = text.lower()
        all_matches = []

        # Шаг 1: Собираем все возможные совпадения
        for end_idx, (word_len, translation_data) in auto.iter(lower_text):
            start_idx = end_idx - word_len + 1
            all_matches.append(
                {
                    "start": start_idx,
                    "end": end_idx,
                    "len": word_len,
                    "data": translation_data,
                }
            )

        # Шаг 2: Сортируем от самых длинных к коротким
        all_matches.sort(key=lambda x: (-x["len"], x["start"]))

        # Шаг 3: Массив флагов для отслеживания занятых символов текста
        # Длина равна длине текста, изначально все символы свободны (False)
        occupied = [False] * len(text)

        hints = {}

        for match in all_matches:
            start, end = match["start"], match["end"]

            # Проверяем, свободен ли ХОТЯ БЫ ОДИН символ для этого слова.
            # Если слово ПОЛНОСТЬЮ внутри уже занятого отрезка, any() вернет True,
            # и мы инвертируем это в False (пропускаем).
            # Если это пересечение краями (что редко для токенов слов), мы его тоже не берем.
            if any(occupied[start : end + 1]):
                continue

            # Отмечаем символы этого совпадения как занятые
            for i in range(start, end + 1):
                occupied[i] = True

            # Шаг 4: Формируем финальный словарь подсказок
            original_word = text[start : end + 1]
            translation_data = match["data"]

            if isinstance(translation_data, (set, list)):
                current_set = set(translation_data)
            else:
                current_set = {str(translation_data)}

            if original_word in hints:
                hints[original_word].update(current_set)
            else:
                hints[original_word] = current_set

        return hints
    except Exception as e:
        logger.error(
            f"get_translations_with_aho. база данных для этой пары языков пока не существует. {e}"
        )
        return {}


@redis_free_task
async def update_worker_extractor_from_data(
    task_type: str, term_to_data: dict, *args, **kwargs
):
    """
    Свободная функция для синхронизации Aho-Corasick.
    Вызывается в FastAPI -> улетает в ARQ -> выполняется на воркере.
    """
    global _extractors

    # Если воркер ещё ни разу локально не загружал этот бор,
    # мы пропускаем обновление, чтобы зря не забивать RAM воркера
    if task_type not in _extractors:
        logger.debug(
            f"ARQ Worker: Пропущено обновление {task_type}, бор не используется воркером."
        )
        return True

    logger.info(
        f"ARQ Worker: Начинается пересборка бора {task_type} из полученных данных..."
    )

    new_auto = ahocorasick.Automaton()
    if term_to_data:
        for term, val in term_to_data.items():
            if task_type == "cleaner":
                if isinstance(val, (list, set, tuple)):
                    val = str(next(iter(val))) if val else ""
                else:
                    val = str(val)
            new_auto.add_word(term.lower(), (len(term), val))

    new_auto.make_automaton()

    # Атомарно подменяем ссылку в памяти воркера
    _extractors[task_type] = new_auto
    logger.success(f"ARQ Worker: Бор {task_type} успешно обновлен в памяти воркера!")
    return True


async def refresh_extractor(
    task_type: str, session: AsyncSession, db_filter: dict
) -> ahocorasick.Automaton:
    """
    Принудительное обновление конкретного бора.
    Загружает актуальные данные из БД и атомарно заменяет старый бор в памяти.
    """
    global _extractors
    translatehelpservice = get_service("TranslateHelper")
    async with _lock:
        # 1. Загружаем свежие данные из базы данных
        term_to_data: dict = await translatehelpservice.get_dict(session, db_filter)

        # 2. Строим новый автомат во временную переменную.
        # Пока идет этот процесс, ваши циклы продолжают читать старый бор без сбоев.
        new_auto = ahocorasick.Automaton()
        if term_to_data:
            for term, val in term_to_data.items():
                if task_type == "cleaner":
                    if isinstance(val, (list, set, tuple)):
                        val = str(next(iter(val))) if val else ""
                    else:
                        val = str(val)

                new_auto.add_word(term.lower(), (len(term), val))

        new_auto.make_automaton()

        # 3. Атомарно подменяем ссылку в глобальном словаре
        _extractors[task_type] = new_auto

        # --- ОПТИМИЗИРОВАННЫЙ ВЫЗОВ ДЛЯ ARQ ВОРКЕРА ---
        # Вызываем созданную нами свободную функцию.
        # Благодаря декоратору @redis_free_task она сама прозрачно уйдет в Redis.
        try:
            await update_worker_extractor_from_data(
                task_type=task_type, term_to_data=term_to_data
            )
            logger.info(f"Данные для бора {task_type} успешно отправлены в очередь ARQ")
        except Exception as arq_err:
            logger.error(f"Не удалось отправить обновление бора в ARQ: {arq_err}")

    return new_auto


def get_loaded_extractor_tasks() -> list[str]:
    """
    Возвращает список всех task_type (ключей),
    которые сейчас загружены и активны в памяти приложения.
    """
    global _extractors
    return list(_extractors.keys())


def clean_text_without_aho(text: str) -> str:
    """
    очистка текста от мусора
    """
    # 1. Нормализуем переводы строк
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # 2. Удаляем невидимые символы
    text = text.replace("\u00a0", " ").replace("\u202f", " ")
    text = re.sub(r"[\u200B\u200C\u200D\uFEFF\u2060]", "", text)
    text = re.sub(r"[\u200E\u200F\u202A-\u202E]", "", text)
    text = text.replace("\u00ad", "")

    # 3. Нормализуем Unicode
    text = unicodedata.normalize("NFC", text)

    # 4. Схлопываем пробелы и табы
    text = re.sub(r"[ \t]+", " ", text)

    # 5. Склеиваем «мягкие» переносы внутри предложений
    text = re.sub(r"(?<![.!?:])\n(?=[a-zа-я])", " ", text)

    # 6. Схлопываем множественные пустые строки
    text = re.sub(r"\n{3,}", "\n\n", text)

    # 7. Убираем ведущие/замыкающие пробелы
    text = text.strip()

    return text


async def refresh_all_active_aho(session: AsyncSession):
    """
    Обновление боров ахо карасика.
    Пытается взять список из Redis, при его отказе — обновляет локальные словари FastAPI.
    """
    boras = []
    using_redis = False

    # 1. Пытаемся получить централизованный список из Redis
    try:
        pool = await get_pool()
        redis_boras = await pool.smembers("active_aho_boras")
        if redis_boras:
            boras = [
                b.decode("utf-8") if isinstance(b, bytes) else b for b in redis_boras
            ]
            using_redis = True
    except Exception as redis_err:
        logger.error(
            f"Отказ Redis при получении списка боров: {redis_err}. "
            f"Переключаемся на обновление локальных extractors FastAPI..."
        )

    # 2. ФОЛБЭК: Если Redis упал или вернул пустоту, берем локальные таски FastAPI
    if not using_redis:
        boras = get_loaded_extractor_tasks()

    boras_names = []
    if not boras:
        logger.info("updated 0 boras: нет активных словарей для обновления")
        return

    # 3. Запускаем обновление по вычисленному списку
    for key in boras:
        boras_names.append(key)
        if key == "cleaner":
            db_filter = {"shit": True}
        else:
            s = key.split("_")
            db_filter = {"shit": False, "origin": s[-2], "destin": s[-1]}

        # Перевызываем метод обновления (внутри него отправка в ARQ тоже должна быть в try/except)
        await refresh_extractor(task_type=key, session=session, db_filter=db_filter)

    source_str = (
        "Redis (FastAPI + ARQ)" if using_redis else "локальной памяти (только FastAPI)"
    )
    logger.info(
        f"Успешно обновлено {len(boras_names)} боров на основе {source_str}: {', '.join(boras_names)}"
    )
