# app.core.schemas.laya_schema.py
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TranslationEvalRequest(BaseModel):
    source: str = Field(..., min_length=1)
    translation: str = Field(..., min_length=1)


class NoulAnswer(BaseModel):
    value: float | None = None          # вероятность "да"
    label: str | None = None            # "yes" / "no" / "uncertain"
    confidence: float | None = None     # уверенность модели в ответе


class ScoreAnswer(BaseModel):
    score: float | None = None          # взвешенное среднее 0..N
    label: str | None = None            # "poor" / "acceptable" / ...
    probabilities: dict[str, float] = {}
    legend: dict[str, str] = {}
    confidence: float | None = None


class TranslationEvalResponse(BaseModel):
    contradicts_source: NoulAnswer
    natural_russian: NoulAnswer
    grammar_errors: NoulAnswer
    lexical_errors: NoulAnswer
    overall: ScoreAnswer
    # краткая человекочитаемая сводка
    interpretation: dict[str, Any] = {}
    usage: dict[str, Any] | None = None