# app.core.utils.string_converters.py
import string
from typing import List, Tuple

from app.core.config.project_config import settings

mum = "".join((settings.watermark, settings.watermark_lemma, settings.watermark_third))
punctuation_and_more = string.punctuation + mum
remove_map = str.maketrans(punctuation_and_more, " " * len(punctuation_and_more))


def split_to_alphanumeric(txt: str) -> List[str]:
    """
    разбивает предложения на слова, удалаяет все не буквы и нецифры
    """
    # дополнительные игнорируемые символы
    mum = "".join(
        (settings.watermark, settings.watermark_lemma, settings.watermark_third, "-")
    )
    punctuation_and_more = string.punctuation + mum
    return txt.lower().translate(remove_map).split()
