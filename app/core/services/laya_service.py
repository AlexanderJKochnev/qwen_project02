# app.core.services.laya_service.py
from __future__ import annotations

from typing import Any

from app.core.repositories.laya_repository import LayaRepository
from app.core.schemas.laya_schema import (
    NoulAnswer,
    ScoreAnswer,
    TranslationEvalRequest,
    TranslationEvalResponse,
)


class TranslationEvalService:
    """
    Бизнес-логика оценки перевода.
    Собирает вопросы под задачу, вызывает repository, нормализует ответ.
    """

    @classmethod
    def _build_questions(cls) -> dict[str, dict[str, Any]]:
        return {
            "contradicts_source": {
                "type": "noul",
                "instructions": (
                    "Does the Russian translation contradict the meaning "
                    "of the English source in any way?"
                ),
            },
            "natural_russian": {
                "type": "noul",
                "instructions": (
                    "Does the Russian text read naturally, "
                    "as if written by a native speaker?"
                ),
            },
            "grammar_errors": {
                "type": "noul",
                "instructions": (
                    "Does the Russian text contain grammatical errors "
                    "(agreement, gender, number, tense)?"
                ),
            },
            "lexical_errors": {
                "type": "noul",
                "instructions": (
                    "Does the Russian text contain lexical errors "
                    "(wrong word choice, awkward collocations)?"
                ),
            },
            "overall": {
                "type": "score",
                "instructions": (
                    "Rate the overall quality of the Russian translation, "
                    "allowing for free (non-literal) rendering."
                ),
                "criteria": ["poor", "acceptable", "good", "excellent"],
            },
        }

    @classmethod
    async def evaluate(cls, req: TranslationEvalRequest) -> TranslationEvalResponse:
        laya_repository = LayaRepository
        raw = await laya_repository.systemone(
            state={"source": req.source, "translation": req.translation},
            questions=cls._build_questions(),
        )

        answers: dict[str, Any] = raw.get("answers", {})

        def noul(key: str) -> NoulAnswer:
            a = answers.get(key, {})
            return NoulAnswer(
                value=a.get("noul"),
                confidence=a.get("confidence"),
            )

        def score(key: str) -> ScoreAnswer:
            a = answers.get(key, {})
            return ScoreAnswer(
                score=a.get("score"),
                probabilities=a.get("probabilities", {}),
                legend=a.get("legend", {}),
                confidence=a.get("confidence"),
            )

        return TranslationEvalResponse(
            contradicts_source=noul("contradicts_source"),
            natural_russian=noul("natural_russian"),
            grammar_errors=noul("grammar_errors"),
            lexical_errors=noul("lexical_errors"),
            overall=score("overall"),
            usage=raw.get("usage"),
        )


translation_eval_service = TranslationEvalService()
