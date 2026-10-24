# app.core.schemas.laya_schema.py
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class TranslationEvalRequest(BaseModel):
    source: str = Field(..., min_length=1)
    translation: str = Field(..., min_length=1)


class NoulAnswer(BaseModel):
    value: float | None = None
    confidence: float | None = None


class ScoreAnswer(BaseModel):
    score: float | None = None
    probabilities: dict[str, float] = {}
    legend: dict[str, str] = {}
    confidence: float | None = None


class TranslationEvalResponse(BaseModel):
    contradicts_source: NoulAnswer
    natural_russian: NoulAnswer
    grammar_errors: NoulAnswer
    lexical_errors: NoulAnswer
    overall: ScoreAnswer
    usage: dict[str, Any] | None = None