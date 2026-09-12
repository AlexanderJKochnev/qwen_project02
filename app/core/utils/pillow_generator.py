import io
import asyncio
import time
import string
from dataclasses import dataclass, field
from functools import reduce, lru_cache, partial
from pathlib import Path
from typing import Final, List, Optional, Tuple, Union

from loguru import logger
from PIL import Image, ImageDraw, ImageFont
from PIL.PngImagePlugin import PngInfo
from app.core.config.project_config import settings
from app.core.utils.color_palette import auto_match_colors
from app.core.utils.io_utils import get_dirpath

"""
    генератор изображений из текста
    может подбирать цвета под цвет подложки
"""

RGBA = Tuple[int, int, int, int]
ColorInput = Union[str, Tuple[int, int, int], RGBA]
SUPPORTED_FORMATS: Final = {"WEBP", "PNG", "JPEG"}
OPAQUE_FORMATS: Final = {"JPEG"}  # форматы без поддержки альфа-канала
VALID_ALIGNMENTS = {"left", "center", "right", "justify"}


def hex_to_rgba_byte(hex_str, alpha=255):
    num = int(hex_str.lstrip("#"), 16)
    return (num >> 16) & 255, (num >> 8) & 255, num & 255, int(alpha)


@dataclass
class TextConfig:
    """Конфигурация параметров генерации текстового изображения."""

    text: str
    font_path: str = "glouchester.ttf"
    background_color: str | Tuple[int, int, int, int] = (255, 255, 255, 0)
    background_opacity: int = 255
    fill_color: str | Tuple[int, int, int, int] = (0, 0, 0, 0)
    stroke_color: str | Tuple[int, int, int, int] = "black"
    shadow_color: Optional[str | Tuple[int, int, int, int]] = "rgba(0, 0, 0, 128)"

    width: int = settings.TXT_WEIGHT
    height: int = settings.TXT_HEIGHT
    initial_font_size: int = settings.TXT_FONT_SIZE
    shadow_offset: Optional[Tuple[int, int]] = (
        settings.TXT_SHADOW_X,
        settings.TXT_SHADOW_Y,
    )
    padding: int = settings.TXT_PADDING
    fill_opacity: int = (
        settings.TXT_FILL_OPACITY
    )  # По умолчанию прозрачные буквы внутри
    shadow_opacity: int = (
        settings.TXT_SHADOW_OPACITY
    )  # По умолчанию полупрозрачная тень
    # Минимальная длина слова, которое может стоять ОДНО на строке.
    # Если слово меньше или РАВНО этой длине, оно не может быть одно.
    min_word_length: int = settings.TXT_MIN_WORD_LENGTH
    stroke_width: int = settings.TXT_STROKE_WIDTH
    text_alignment: str = settings.TXT_ALIGNMENT

    def __post_init__(self):
        """Автоматически подмешивает прозрачность к цветам после создания объекта."""
        self.fill_color = tuple([*self.fill_color[:3], self.fill_opacity])
        if self.shadow_color:
            self.shadow_color = tuple([*self.shadow_color[:3], self.shadow_opacity])
        txt = " ".join(self.text.replace("«", "").replace("»", "").split())
        self.text = __import__("functools").reduce(
            lambda t, x: t.replace(f"{x} ", "\n"), ",.;:", txt.rstrip(".")
        )
        fonts_dir = get_dirpath("fonts")
        self.font_path = f"{fonts_dir}/{self.font_path}"  # путь к шрифту
        if isinstance(self.background_color, str) and self.background_color.startswith(
            "#"
        ):
            self.background_color = hex_to_rgba_byte(
                self.background_color, self.background_opacity
            )
        else:
            self.background_color = tuple(
                [*self.background_color[:3], self.background_opacity]
            )


@dataclass
class TextConfigAdaptive1:
    """Конфигурация параметров генерации текстового изображения.
    с адаптивной настройкой палитры - старая версия
    """

    text: str
    font_path: str = "glouchester.ttf"
    background_color: str | Tuple[int, int, int, int] = (255, 255, 255, 0)

    background_opacity: int = 0
    width: int = settings.TXT_WEIGHT
    height: int = settings.TXT_HEIGHT
    initial_font_size: int = settings.TXT_FONT_SIZE
    shadow_offset: Optional[Tuple[int, int]] = (
        settings.TXT_SHADOW_X,
        settings.TXT_SHADOW_Y,
    )
    padding: int = settings.TXT_PADDING
    fill_opacity: int = (
        settings.TXT_FILL_OPACITY
    )  # По умолчанию прозрачные буквы внутри
    shadow_opacity: int = (
        settings.TXT_SHADOW_OPACITY
    )  # По умолчанию полупрозрачная тень
    # Минимальная длина слова, которое может стоять ОДНО на строке.
    # Если слово меньше или РАВНО этой длине, оно не может быть одно.
    min_word_length: int = settings.TXT_MIN_WORD_LENGTH
    stroke_width: int = settings.TXT_STROKE_WIDTH
    text_alignment: str = settings.TXT_ALIGNMENT
    fill_color: Tuple[int, int, int, int] = (255, 255, 255, 0)
    shadow_color: Tuple[int, int, int, int] = (255, 255, 255, 0)
    stroke_color: Tuple[int, int, int, int] = (255, 255, 255, 0)

    def __post_init__(self):
        """Автоматически подмешивает прозрачность к цветам после создания объекта."""
        if isinstance(self.background_color, str) and self.background_color.startswith(
            "#"
        ):
            self.background_color = hex_to_rgba_byte(
                self.background_color, self.background_opacity
            )
        else:
            self.background_color = tuple(
                [*self.background_color[:3], self.background_opacity]
            )
        pallette: dict = auto_match_colors(
            self.background_color, self.fill_opacity, self.shadow_opacity
        )
        self.fill_color = tuple([*pallette.get("fill_color")[:3], self.fill_opacity])
        self.shadow_color = tuple(
            [*pallette.get("shadow_color")[:3], self.shadow_opacity]
        )
        self.stroke_color = tuple([*pallette.get("stroke_color")[:3], 255])
        txt = " ".join(self.text.replace("«", "").replace("»", "").split())
        self.text = __import__("functools").reduce(
            lambda t, x: t.replace(f"{x} ", "\n"), ",.;:", txt.rstrip(".")
        )
        fonts_dir = get_dirpath("fonts")
        self.font_path = f"{fonts_dir}/{self.font_path}"  # путь к шрифту
        logger.warning(f"{self.background_opacity=}, {self.background_color=}")


@dataclass
class TextConfigAdaptive:
    """Конфигурация параметров генерации текстового изображения
    с адаптивной настройкой палитры."""

    text: str
    font_path: str = "glouchester.ttf"
    background_color: ColorInput = (255, 255, 255, 0)
    background_opacity: int = 0

    width: int = field(default_factory=lambda: settings.TXT_WEIGHT)
    height: int = field(default_factory=lambda: settings.TXT_HEIGHT)
    initial_font_size: int = field(default_factory=lambda: settings.TXT_FONT_SIZE)

    shadow_offset: Optional[Tuple[int, int]] = field(
        default_factory=lambda: (settings.TXT_SHADOW_X, settings.TXT_SHADOW_Y)
    )
    padding: int = field(default_factory=lambda: settings.TXT_PADDING)

    # None → будет подставлено auto_match_colors
    fill_opacity: int = field(default_factory=lambda: settings.TXT_FILL_OPACITY)
    shadow_opacity: int = field(default_factory=lambda: settings.TXT_SHADOW_OPACITY)
    stroke_opacity: int = 255

    min_word_length: int = field(default_factory=lambda: settings.TXT_MIN_WORD_LENGTH)
    stroke_width: int = field(default_factory=lambda: settings.TXT_STROKE_WIDTH)
    text_alignment: str = field(default_factory=lambda: settings.TXT_ALIGNMENT)

    # None → авто-подбор; иначе — использовать как есть
    fill_color: Optional[ColorInput] = None
    shadow_color: Optional[ColorInput] = None
    stroke_color: Optional[ColorInput] = None

    # Отключает авто-подбор, если заданы все три цвета
    auto_palette: bool = True

    def __post_init__(self) -> None:
        self._resolve_background()
        self._resolve_palette()
        self._resolve_font_path()
        self._normalize_text()
        self._validate()

    # ------------------------------------------------------------------ #
    #                          Шаги инициализации                        #
    # ------------------------------------------------------------------ #

    def _resolve_background(self) -> None:
        """Приводит background_color к RGBA с учётом background_opacity."""
        if isinstance(self.background_color, str):
            if not self.background_color.startswith("#"):
                raise ValueError(
                    f"background_color как строка должен быть hex (#RRGGBB), "
                    f"получено: {self.background_color!r}"
                )
            self.background_color = hex_to_rgba_byte(
                self.background_color, self.background_opacity
            )
        else:
            rgb = tuple(self.background_color[:3])
            self.background_color = (*rgb, self.background_opacity)  # type: ignore

    def _resolve_palette(self) -> None:
        """Подбирает цвета, если они не заданы явно."""
        need_auto = self.auto_palette and (
            self.fill_color is None
            or self.shadow_color is None
            or self.stroke_color is None
        )

        palette = (
            auto_match_colors(
                self.background_color, self.fill_opacity, self.shadow_opacity
            )
            if need_auto
            else {}
        )

        self.fill_color = self._as_rgba(
            self.fill_color or palette.get("fill_color"),
            self.fill_opacity,
            fallback=(255, 255, 255),
        )
        self.shadow_color = self._as_rgba(
            self.shadow_color or palette.get("shadow_color"),
            self.shadow_opacity,
            fallback=(0, 0, 0),
        )
        self.stroke_color = self._as_rgba(
            self.stroke_color or palette.get("stroke_color"),
            self.stroke_opacity,
            fallback=(0, 0, 0),
        )

    @staticmethod
    def _as_rgba(
        color: Optional[ColorInput], opacity: int, fallback: Tuple[int, int, int]
    ) -> RGBA:
        if color is None:
            return (*fallback, opacity)
        if isinstance(color, str):
            return hex_to_rgba_byte(color, opacity)
        rgb = tuple(color[:3])
        return (*rgb, opacity)  # type: ignore

    def _resolve_font_path(self) -> None:
        """Строит абсолютный путь к шрифту и проверяет его наличие."""
        if Path(self.font_path).is_absolute():
            return
        fonts_dir = get_dirpath("fonts")
        candidate = Path(fonts_dir) / self.font_path
        if not candidate.is_file():
            raise FileNotFoundError(f"Шрифт не найден: {candidate}")
        self.font_path = str(candidate)

    def _normalize_text(self) -> None:
        """Схлопывает пробелы, убирает кавычки, расставляет переносы."""
        cleaned = " ".join(self.text.replace("«", "").replace("»", "").split()).rstrip(
            "."
        )
        self.text = reduce(lambda t, x: t.replace(f"{x} ", "\n"), ",.;:", cleaned)

    def _validate(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise ValueError("width и height должны быть > 0")
        if self.initial_font_size <= 0:
            raise ValueError("initial_font_size должен быть > 0")
        if self.text_alignment not in VALID_ALIGNMENTS:
            raise ValueError(
                f"text_alignment должен быть одним из {VALID_ALIGNMENTS}, "
                f"получено: {self.text_alignment!r}"
            )
        if not 0 <= self.fill_opacity <= 255:
            raise ValueError("fill_opacity должен быть в диапазоне [0, 255]")
        if self.shadow_offset is not None and len(self.shadow_offset) != 2:
            raise ValueError("shadow_offset должен быть кортежем из двух чисел")


def should_allow_single_word(word: str, min_length: int) -> bool:
    """
    Проверяет, разрешено ли слову стоять в строке в одиночестве.
    Возвращает True, если слово разрешено оставлять одно.
    """
    if min_length == 0:
        return True

    # Очищаем слово от знаков препинания (например, "me," -> "me"), чтобы правильно считать длину
    clean_word = word.strip(string.punctuation)

    if not clean_word:  # Если остались только знаки препинания
        return True

    if clean_word.isdigit():
        return True

    if clean_word.isupper() and clean_word.isalpha():  # Чистый КАПС
        return True

    # ИСПРАВЛЕНО: Если длина строго БОЛЬШЕ лимита — разрешаем.
    # Если равна лимиту или меньше — запрещаем (вернет False).
    if len(clean_word) > min_length:
        return True

    return False


def wrap_and_fit_text_old(
    config: TextConfig,
) -> Tuple[List[str], ImageFont.FreeTypeFont, int, int]:
    """
    Разбивает текст по словам с учетом оригинальных \\n.
    Если получившиеся строки нарушают правило min_word_length,
    размер шрифта уменьшается до тех пор, пока условие не выполнится.
    """
    if not config.text.strip():
        raise ValueError("Передан пустой текст для отрисовки")

    max_w = config.width - (config.padding * 2)
    max_h = config.height - (config.padding * 2)

    shadow_max = max(config.shadow_offset) if config.shadow_offset else 0
    extra_w = shadow_max + config.stroke_width * 2
    extra_h = shadow_max + config.stroke_width * 2
    max_w -= extra_w
    max_h -= extra_h

    font_size = config.initial_font_size

    while font_size > 5:
        font = ImageFont.truetype(config.font_path, font_size)
        all_final_lines = []
        is_step_valid = True  # Флаг валидности текущего размера шрифта

        paragraphs = config.text.split("\n")

        for paragraph in paragraphs:
            words = paragraph.split()
            if not words:
                all_final_lines.append("")
                continue

            # ИСКЛЮЧЕНИЕ: Если в исходном абзаце изначально всего 1 слово,
            # у нас нет выбора, кроме как оставить его одного.
            if len(words) == 1:
                bbox = font.getbbox(words[0])
                if (bbox[2] - bbox[0]) > max_w:
                    is_step_valid = False
                    break
                all_final_lines.append(words[0])
                continue

            current_line = []
            for word in words:
                test_line = " ".join(current_line + [word]) if current_line else word
                bbox = font.getbbox(test_line)
                line_w = bbox[2] - bbox[0]

                if line_w <= max_w:
                    current_line.append(word)
                else:
                    if not current_line:
                        # Даже одно слово не влезло в пустую строку
                        is_step_valid = False
                        break

                    # Завершаем текущую строку
                    all_final_lines.append(" ".join(current_line))
                    current_line = [word]

            if not is_step_valid:
                break

            if current_line:
                all_final_lines.append(" ".join(current_line))

        # Если базовое разбиение по ширине прошло без критических ошибок,
        # запускаем ЖЕСТКУЮ проверку нашего правила для ВСЕХ получившихся строк.
        if is_step_valid:
            for line in all_final_lines:
                line_words = line.split()
                # Если в строке оказалось всего одно слово
                if len(line_words) == 1:
                    single_word = line_words[0]

                    # Проверяем: было ли это слово ЕДИНСТВЕННЫМ во всем исходном абзаце?
                    # Нам нужно найти оригинальный абзац, которому принадлежит это слово.
                    # Если в оригинальном абзаце слов было больше, значит это одиночество — результат переноса!
                    is_originally_alone = False
                    for orig_p in paragraphs:
                        orig_words = orig_p.split()
                        if len(orig_words) == 1 and single_word in orig_words:
                            is_originally_alone = True
                            break

                    # Если слово осталось одно из-за переноса, и оно НЕ удовлетворяет правилу длины
                    if not is_originally_alone and not should_allow_single_word(
                        single_word, config.min_word_length
                    ):
                        # logger.debug(f"Шрифт {font_size}px не подошел: слово '{single_word}' нарушает
                        # min_word_length")
                        is_step_valid = False
                        break

        # Шаг 3: Если шаг всё еще валиден, проверяем габариты всего блока текста
        if is_step_valid:
            temp_img = Image.new("RGBA", (1, 1))
            temp_draw = ImageDraw.Draw(temp_img)

            multiline_text = "\n".join(all_final_lines)
            block_bbox = temp_draw.multiline_textbbox(
                (0, 0), multiline_text, font=font, align=config.text_alignment
            )

            block_w = block_bbox[2] - block_bbox[0]
            block_h = block_bbox[3] - block_bbox[1]

            # Если текст уложился в рамки холста — возвращаем результат
            if block_h <= max_h and block_w <= max_w:
                # logger.info(f"Успешно подобрано! Итоговый шрифт: {font_size}px")
                return all_final_lines, font, block_w, block_h

        # Если шаг невалиден (из-за нарушения правила или габаритов), строго уменьшаем шрифт
        font_size -= 2

    raise ValueError(
        "Текст невозможно уместить с соблюдением всех правил даже минимальным шрифтом."
    )


def generate_text_image_old(
    config: TextConfigAdaptive, format: str = "WEBP", quality: int = 100
) -> bytes:
    """Генерирует изображение на основе переданного объекта TextConfig."""
    try:
        # Шаг 1: Рассчитываем перенос строк и размер шрифта
        lines, font, block_w, block_h = wrap_and_fit_text(config)
        full_text = "\n".join(lines)

        # Шаг 2: Создаем холст ИЗНАЧАЛЬНО полностью прозрачным
        # logger.debug("Шаг 2: Создание прозрачного холста...")
        img_trans = Image.new("RGBA", (config.width, config.height), (255, 255, 255, 0))
        draw = ImageDraw.Draw(img_trans)

        # Шаг 3: Расчет координат (Левый верхний угол текстового блока = padding, padding)
        start_x = config.padding
        start_y = config.padding

        # Шаг 4: Отрисовка тени (если включена)
        if config.shadow_offset and config.shadow_color:
            # logger.debug("Шаг 4: Отрисовка эффекта тени...")
            shadow_x = start_x + config.shadow_offset[0]
            shadow_y = start_y + config.shadow_offset[1]
            draw.multiline_text(
                (shadow_x, shadow_y),
                full_text,
                font=font,
                fill=config.shadow_color,
                align=config.text_alignment,
            )

        # Шаг 5: Отрисовка основного текста с контуром
        draw.multiline_text(
            (start_x, start_y),
            full_text,
            font=font,
            fill=config.fill_color,
            stroke_width=config.stroke_width,
            stroke_fill=config.stroke_color,
            align=config.text_alignment,
        )

        # Шаг 5.5: Обрезаем холст по ширине текстового блока + padding
        # Вычисляем реальную ширину текстового блока (с учётом тени)
        text_bbox = draw.textbbox((start_x, start_y), full_text, font=font)
        shadow_bbox = None
        if config.shadow_offset and config.shadow_color:
            shadow_bbox = draw.textbbox((shadow_x, shadow_y), full_text, font=font)
            # Объединяем bounding box текста и тени
            combined_bbox = (
                min(text_bbox[0], shadow_bbox[0]),
                min(text_bbox[1], shadow_bbox[1]),
                max(text_bbox[2], shadow_bbox[2]),
                max(text_bbox[3], shadow_bbox[3]),
            )
        else:
            combined_bbox = text_bbox

        # Новая ширина = ширина блока + padding*2
        # new_width = combined_bbox[2] - combined_bbox[0] + config.padding * 2
        # new_height = combined_bbox[3] - combined_bbox[1] + config.padding * 2

        # Обрезаем изображение
        # img_trans = img_trans.crop(
        #     (combined_bbox[0] - config.padding, combined_bbox[1] - config.padding,
        #      combined_bbox[2] + config.padding, combined_bbox[3] + config.padding)
        # )

        # МЕТАДАННЫЕ: Сохраняем исходный текст в структуру WEBP/PNG/JPEG
        from PIL.PngImagePlugin import PngInfo

        metadata = PngInfo()
        metadata.add_text("comment", f"{config.text}, text_generated")
        metadata.add_text("custom:original_text", f"{config.text}, text_generated")

        # Шаг 6: Сохраняем прозрачный файл
        buffer = io.BytesIO()
        save_kwargs = {"format": format}
        if format in ("JPEG", "WEBP"):
            save_kwargs["quality"] = quality
        # logger.warning(f"{config.background_opacity=}")
        if config.background_opacity == 0:
            img_trans.save(buffer, **save_kwargs)
            trans_bytes = buffer.getvalue()
            return trans_bytes
        # 1. Создаем цветную подложку нужного цвета
        img_solid = Image.new("RGBA", img_trans.size, config.background_color)
        # 2. Накладываем наш готовый прозрачный текст поверх этой подложки одной командой
        img_res = Image.alpha_composite(img_solid, img_trans)
        # 3. Сохраняем цветной файл
        img_res.save(buffer, **save_kwargs)
        solid_bytes = buffer.getvalue()
        # logger.warning(f"{config.background_opacity=} solid")
        return solid_bytes
    except Exception as e:
        logger.critical(f"ПРОИЗОШЕЛ СБОЙ ПРИ ГЕНЕРАЦИИ! {e}", exc_info=True)


def generate_text_image(
    config: TextConfigAdaptive,
    format: str = "WEBP",
    quality: int = 100,
) -> bytes:
    """Генерирует изображение с текстом на основе конфигурации.

    Args:
        config: параметры генерации.
        format: "WEBP", "PNG" или "JPEG".
        quality: 1..100, применяется к WEBP/JPEG.

    Returns:
        Байты изображения в указанном формате.

    Raises:
        ValueError: при некорректном формате или качестве.
        RuntimeError: при сбое генерации/сохранения.
    """
    fmt = format.upper()
    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(
            f"format должен быть одним из {SUPPORTED_FORMATS}, получено {format!r}"
        )
    if not 1 <= quality <= 100:
        raise ValueError(f"quality должен быть в диапазоне 1..100, получено {quality}")

    try:
        return _render(config, fmt, quality)
    except Exception as exc:
        logger.exception("Сбой генерации текстового изображения")
        raise RuntimeError("Не удалось сгенерировать изображение") from exc


# --------------------------------------------------------------------------- #
#                              Внутренние шаги                                #
# --------------------------------------------------------------------------- #


def _render_old(config: TextConfigAdaptive, fmt: str, quality: int) -> bytes:
    lines, font, _, _ = wrap_and_fit_text(config)
    full_text = "\n".join(lines)

    # Прозрачный холст
    canvas = Image.new("RGBA", (config.width, config.height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    start_x, start_y = config.padding, config.padding
    shadow_pos = _shadow_position(config, start_x, start_y)

    if shadow_pos and config.shadow_color:
        draw.multiline_text(
            shadow_pos,
            full_text,
            font=font,
            fill=config.shadow_color,
            align=config.text_alignment,
        )

    draw.multiline_text(
        (start_x, start_y),
        full_text,
        font=font,
        fill=config.fill_color,
        stroke_width=config.stroke_width,
        stroke_fill=config.stroke_color,
        align=config.text_alignment,
    )

    # Композит с фоном, если он не полностью прозрачный
    image = _flatten_with_background(canvas, config)

    # JPEG не умеет альфу — конвертируем принудительно
    if fmt in OPAQUE_FORMATS and image.mode != "RGB":
        image = image.convert("RGB")

    return _encode(image, fmt, quality, original_text=config.text)


def _render(config: TextConfigAdaptive, fmt: str, quality: int) -> bytes:
    t0 = time.perf_counter()
    lines, font, block_w, block_h = wrap_and_fit_text(config)
    t1 = time.perf_counter()

    logger.info(
        f"[render] wrap={ (t1-t0)*1000:.0f}ms "
        f"lines={len(lines)} font={getattr(font, 'path', '?')} "
        f"block={block_w}x{block_h} canvas={config.width}x{config.height}"
    )

    canvas = Image.new("RGBA", (config.width, config.height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    start_x, start_y = config.padding, config.padding
    shadow_pos = _shadow_position(config, start_x, start_y)

    if shadow_pos and config.shadow_color:
        draw.multiline_text(
            shadow_pos,
            "\n".join(lines),
            font=font,
            fill=config.shadow_color,
            align=config.text_alignment,
        )

    draw.multiline_text(
        (start_x, start_y),
        "\n".join(lines),
        font=font,
        fill=config.fill_color,
        stroke_width=config.stroke_width,
        stroke_fill=config.stroke_color,
        align=config.text_alignment,
    )
    t2 = time.perf_counter()

    # ПРОВЕРКА: сколько непрозрачных пикселей после отрисовки?
    alpha = canvas.getchannel("A")
    nonzero = sum(1 for p in alpha.getdata() if p > 0)
    logger.info(
        f"[render] draw={(t2-t1)*1000:.0f}ms nonzero_alpha_px={nonzero} "
        f"fill_color={config.fill_color} shadow_color={config.shadow_color}"
    )

    image = _flatten_with_background(canvas, config)
    t3 = time.perf_counter()
    logger.info(
        f"[render] flatten={(t3-t2)*1000:.0f}ms mode={image.mode} size={image.size}"
    )

    data = _encode(image, fmt, quality, config.text)
    t4 = time.perf_counter()
    logger.info(f"[render] encode={(t4-t3)*1000:.0f}ms bytes={len(data)}")

    return data


def _shadow_position(
    config: TextConfigAdaptive, start_x: int, start_y: int
) -> tuple[int, int] | None:
    """Возвращает координаты тени или None, если тень отключена."""
    if not config.shadow_offset:
        return None
    dx, dy = config.shadow_offset
    return start_x + dx, start_y + dy


def _flatten_with_background(
    canvas: Image.Image, config: TextConfigAdaptive
) -> Image.Image:
    """Накладывает прозрачный холст на цветную подложку, если она нужна."""
    # background_color — RGBA кортеж после __post_init__
    if config.background_color[3] == 0:
        return canvas
    background = Image.new("RGBA", canvas.size, config.background_color)
    return Image.alpha_composite(background, canvas)


def _encode(image: Image.Image, fmt: str, quality: int, original_text: str) -> bytes:
    """Сохраняет изображение в байты с корректными метаданными для формата."""
    buffer = io.BytesIO()
    save_kwargs: dict = {"format": fmt}

    if fmt in ("WEBP", "JPEG"):
        save_kwargs.update(quality=quality, optimize=True)
    if fmt == "WEBP":
        save_kwargs["method"] = 6  # максимальное сжатие без потери качества
    if fmt == "PNG":
        save_kwargs.update(optimize=True, compress_level=9)
        png_info = PngInfo()
        png_info.add_text("comment", f"{original_text}, text_generated")
        png_info.add_text("custom:original_text", original_text)
        save_kwargs["pnginfo"] = png_info

    try:
        image.save(buffer, **save_kwargs)
        return buffer.getvalue()
    finally:
        buffer.close()


# ==================================
# --------------------------------------------------------------------------- #
#                                 Кэши                                        #
# --------------------------------------------------------------------------- #


@lru_cache(maxsize=64)
def _load_font(font_path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(font_path, size)


@lru_cache(maxsize=64)
def _space_width(font_path: str, size: int) -> int:
    f = _load_font(font_path, size)
    bbox = f.getbbox(" ")
    return bbox[2] - bbox[0]


@lru_cache(maxsize=8192)
def _word_width(word: str, font_path: str, size: int) -> int:
    f = _load_font(font_path, size)
    bbox = f.getbbox(word)
    return bbox[2] - bbox[0]


@lru_cache(maxsize=512)
def _block_size(text: str, font_path: str, size: int, align: str) -> Tuple[int, int]:
    """Возвращает (block_w, block_h) для multiline-текста."""
    f = _load_font(font_path, size)
    img = Image.new("RGBA", (1, 1))
    draw = ImageDraw.Draw(img)
    bbox = draw.multiline_textbbox((0, 0), text, font=f, align=align)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


# --------------------------------------------------------------------------- #
#                        Одна попытка уложить текст                           #
# --------------------------------------------------------------------------- #


def _try_fit_at_size(
    config,
    font_size: int,
    max_w: int,
    max_h: int,
) -> Optional[Tuple[List[str], ImageFont.FreeTypeFont, int, int]]:
    """
    Пытается уложить текст при заданном размере шрифта.
    Возвращает (lines, font, block_w, block_h) или None, если не удалось.
    Логика идентична прежней — изменена только реализация измерений.
    """
    font_path = config.font_path
    font = _load_font(font_path, font_size)
    space_w = _space_width(font_path, font_size)

    paragraphs = config.text.split("\n")
    # Предвычисление абзацев из одного слова — O(1)-проверка ниже
    single_word_paragraphs = {p.strip() for p in paragraphs if len(p.split()) == 1}

    all_final_lines: List[str] = []

    for paragraph in paragraphs:
        words = paragraph.split()
        if not words:
            all_final_lines.append("")
            continue

        if len(words) == 1:
            if _word_width(words[0], font_path, font_size) > max_w:
                return None
            all_final_lines.append(words[0])
            continue

        current_line: List[str] = []
        current_w = 0
        for word in words:
            w = _word_width(word, font_path, font_size)
            if not current_line:
                new_w = w
            else:
                new_w = current_w + space_w + w

            if new_w <= max_w:
                current_line.append(word)
                current_w = new_w
            else:
                if not current_line:
                    return None
                all_final_lines.append(" ".join(current_line))
                current_line = [word]
                current_w = w

        if current_line:
            all_final_lines.append(" ".join(current_line))

    # Проверка min_word_length
    for line in all_final_lines:
        line_words = line.split()
        if len(line_words) != 1:
            continue
        single_word = line_words[0]
        is_originally_alone = single_word in single_word_paragraphs
        if not is_originally_alone and not should_allow_single_word(
            single_word, config.min_word_length
        ):
            return None

    # Проверка габаритов
    multiline_text = "\n".join(all_final_lines)
    block_w, block_h = _block_size(
        multiline_text, font_path, font_size, config.text_alignment
    )
    if block_w > max_w or block_h > max_h:
        return None

    return all_final_lines, font, block_w, block_h


# --------------------------------------------------------------------------- #
#                      Публичная функция с бинарным поиском                   #
# --------------------------------------------------------------------------- #


def wrap_and_fit_text(
    config: TextConfig,
) -> Tuple[List[str], ImageFont.FreeTypeFont, int, int]:
    """
    Разбивает текст по словам с учетом оригинальных \\n.
    Если строки нарушают правило min_word_length, размер шрифта уменьшается.
    """
    if not config.text.strip():
        raise ValueError("Передан пустой текст для отрисовки")

    max_w = config.width - config.padding * 2
    max_h = config.height - config.padding * 2

    shadow_max = max(config.shadow_offset) if config.shadow_offset else 0
    extra = shadow_max + config.stroke_width * 2
    max_w -= extra
    max_h -= extra

    # Бинарный поиск максимального размера шрифта, при котором всё влезает.
    # min_font=5 — соответствует условию `while font_size > 5` в старой версии.
    lo, hi = 6, config.initial_font_size
    best: Optional[Tuple[List[str], ImageFont.FreeTypeFont, int, int]] = None

    while lo <= hi:
        mid = (lo + hi) // 2
        # нечётные размеры — округлим вниз до чётного, чтобы сохранить
        # семантику старой версии (шаг 2 от initial_font_size)
        candidate_size = mid - (mid % 2)
        if candidate_size < 6:
            candidate_size = 6

        result = _try_fit_at_size(config, candidate_size, max_w, max_h)
        if result is not None:
            best = result
            lo = mid + 1
        else:
            hi = mid - 1

    if best is None:
        raise ValueError(
            "Текст невозможно уместить с соблюдением всех правил "
            "даже минимальным шрифтом."
        )
    return best


async def generate_text_image_async(
    config: TextConfigAdaptive,
    format: str = "WEBP",
    quality: int = 100,
) -> bytes:
    return await asyncio.to_thread(generate_text_image, config, format, quality)


if __name__ == "__main__":
    bg_surface = "#D69456"
    palette = auto_match_colors(bg_surface)
    print(type(palette.fill_color))
    fill_color, stroke_color, shadow_color = (
        palette.fill_color,
        palette.stroke_color,
        palette.shadow_color,
    )
    print(fill_color)
    config = TextConfig(
        text="Berta\nTre Soli Tre\nGrappa del Piemonte",
        width=350,
        height=500,
        min_word_length=3,
        text_alignment="center",
        fill_opacity=50,
        shadow_opacity=50,
        # Передаем цвета из палитры
        background_color=bg_surface,
        fill_color=fill_color,
        stroke_color=palette.stroke_color,
        shadow_color=palette.shadow_color,
        stroke_width=1,
        shadow_offset=(3, 3),
    )

    target_path = f"/Users/kochnev/PycharmProjects/wine/wand/media/{'_'.join(config.text.lower().split())}.png"

    generate_text_image(config, output_path=target_path)
