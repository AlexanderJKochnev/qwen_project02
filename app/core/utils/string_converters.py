# app.core.utils.string_converters.py
import string
from functools import lru_cache
from typing import List, Set

from app.core.config.project_config import settings


@lru_cache(maxsize=32)
def get_translation_map(chars_to_remove: str) -> dict:
    """
    Функция генерирующая маппинг для translate
    optimazed for cycles
    """
    return str.maketrans(chars_to_remove, " " * len(chars_to_remove))


def split_to_alphanumeric(txt: str, exceptions: str = "") -> Set[str]:
    """
    разбивает предложения на слова, удалаяет все не буквы и нецифры
    exceptions: white list (joined in str) for the symbol keeping in text
    return Set (if list needed - write another func)
    """
    # дополнительные символы для удадения
    mum = "".join(
        (settings.watermark, settings.watermark_lemma, settings.watermark_third)
    )
    base_punctuation = string.punctuation + mum
    chars_to_remove = base_punctuation
    for exc in exceptions:
        chars_to_remove = chars_to_remove.replace(exc, "")
    remove_map = get_translation_map(chars_to_remove)

    cleaned_text = txt.lower().translate(remove_map)

    words = [word.strip(exceptions) for word in cleaned_text.split()]

    # дополнительные игнорируемые символы
    return {w for w in words if w}
