# app.core.utils.pymorphy.py

import re
from typing import List
from pymorphy3 import MorphAnalyzer

_morph = MorphAnalyzer()

# Словарь proper names — не лемматизировать
PROPER_NAMES = {"санджовезе", "каберне", "мерло", "шардоне", "совиньон", "шенин"}


def _find_noun_parse(token: str):
    """Ищет NOUN-разбор."""
    for p in _morph.parse(token):
        if p.tag.POS == "NOUN":
            return p
    return None


def _find_adj_parse(token: str):
    """Ищет ADJF/PRTF-разбор (прилагательное или причастие)."""
    for p in _morph.parse(token):
        if p.tag.POS in ("ADJF", "ADJS", "PRTF", "PRTS"):
            return p
    return None


def lemmatize_phrase(phrase: str) -> str:
    if not phrase or not phrase.strip():
        return phrase

    tokens = re.findall(r"[а-яёА-ЯЁ\-]+", phrase)
    if not tokens:
        return phrase

    # Шаг 1: находим существительное
    noun_parse = None
    noun_index = -1
    for i, token in enumerate(tokens):
        p = _find_noun_parse(token)
        if p:
            noun_parse = p
            noun_index = i

    noun_gender = noun_parse.tag.gender if noun_parse else None
    noun_number = noun_parse.tag.number if noun_parse else None

    # Шаг 2: лемматизируем
    lemmas = []
    for i, token in enumerate(tokens):
        # Proper names — как есть
        if token.lower() in PROPER_NAMES:
            lemmas.append(token.lower())
            continue

        # Прилагательные / причастия — согласуем
        adj = _find_adj_parse(token)
        if adj and noun_gender and i != noun_index:
            target = {"nomn"}
            if noun_number:
                target.add(noun_number)
            if noun_number != "plur":
                if noun_gender == "femn":
                    target.add("femn")
                elif noun_gender == "neut":
                    target.add("neut")
                else:
                    target.add("masc")

            inflected = adj.inflect(target)
            lemmas.append(inflected.word if inflected else adj.normal_form)
            continue

        # Существительное — сохраняем число
        if i == noun_index and noun_parse:
            target = {"nomn"}
            if noun_number:
                target.add(noun_number)
            inflected = noun_parse.inflect(target)
            lemmas.append(inflected.word if inflected else noun_parse.normal_form)
            continue

        # Всё остальное — первый разбор
        parses = _morph.parse(token)
        if parses:
            lemmas.append(parses[0].normal_form)
        else:
            lemmas.append(token.lower())

    return " ".join(lemmas)


def lemmatize_batch(phrases: List[str]) -> dict:
    result = {}
    for phrase in phrases:
        result[phrase] = lemmatize_phrase(phrase)
    return result


# ==================== ПРИМЕР ====================
if __name__ == "__main__":
    input_phrases = [
        "тёмно-гранатовый",
        "чёрных ягод",
        "красных ягод",
        "шоколада",
        "сдобной выпечки",
        "антикварной мебели",
        "мускатного ореха",
        "миндаля",
        "чёрного перца",
        "лакрицы",
        "оттенками подлеска",
        "нотки обжаренных кофейных зерен",
        "свежие",
        "санджовезе",
    ]

    results = lemmatize_batch(input_phrases)
    for original, lemma in results.items():
        print(f"{original} -> {lemma}")
