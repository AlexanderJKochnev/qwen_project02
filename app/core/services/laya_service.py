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


# порог, ниже которого ответ считаем неуверенным
CONFIDENCE_THRESHOLD = 0.3
# порог для бинаризации noul: >0.5 — "yes", <0.5 — "no"
NOUL_YES_THRESHOLD = 0.5


class TranslationEvalService:

    def _build_questions(self) -> dict[str, dict[str, Any]]:
        # без изменений — как в прошлом модуле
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

    # ---------- helpers ----------

    @staticmethod
    def _label_for_score(
        probs: dict[str, float], legend: dict[str, str]
    ) -> str | None:
        """Индекс с максимальной вероятностью → слово из legend."""
        if not probs or not legend:
            return None
        best_idx = max(probs, key=lambda k: probs[k])
        return legend.get(str(best_idx))

    @staticmethod
    def _label_for_noul(
        value: float | None, confidence: float | None
    ) -> str | None:
        """Бинаризация вероятности в 'yes' / 'no' / 'uncertain'."""
        if value is None:
            return None
        if confidence is not None and confidence < CONFIDENCE_THRESHOLD:
            return "uncertain"
        return "yes" if value >= NOUL_YES_THRESHOLD else "no"

    # ---------- main ----------

    async def evaluate(
        self, req: TranslationEvalRequest
    ) -> TranslationEvalResponse:
        laya_repository = LayaRepository
        raw = await laya_repository.systemone(
            state={"source": req.source, "translation": req.translation},
            questions=self._build_questions(),
        )

        answers: dict[str, Any] = raw.get("answers", {})

        def noul(key: str) -> NoulAnswer:
            a = answers.get(key, {})
            value = a.get("noul")
            conf = a.get("confidence")
            return NoulAnswer(
                value=value,
                label=self._label_for_noul(value, conf),
                confidence=conf,
            )

        def score(key: str) -> ScoreAnswer:
            a = answers.get(key, {})
            probs = a.get("probabilities", {})
            legend = a.get("legend", {})
            return ScoreAnswer(
                score=a.get("score"),
                label=self._label_for_score(probs, legend),
                probabilities=probs,
                legend=legend,
                confidence=a.get("confidence"),
            )

        contradicts = noul("contradicts_source")
        natural = noul("natural_russian")
        grammar = noul("grammar_errors")
        lexical = noul("lexical_errors")
        overall = score("overall")

        interpretation = self._build_interpretation(
            contradicts, natural, grammar, lexical, overall
        )

        return TranslationEvalResponse(
            contradicts_source=contradicts,
            natural_russian=natural,
            grammar_errors=grammar,
            lexical_errors=lexical,
            overall=overall,
            interpretation=interpretation,
            usage=raw.get("usage"),
        )

    # ---------- сводка ----------

    def _build_interpretation(
        self,
        contradicts: NoulAnswer,
        natural: NoulAnswer,
        grammar: NoulAnswer,
        lexical: NoulAnswer,
        overall: ScoreAnswer,
    ) -> dict[str, Any]:
        """
        Человекочитаемая сводка: итоговая оценка + уверенность + флаги,
        собранные из noul-ответов (с учётом 'uncertain').
        """
        # "Хорошо/плохо" для noul, где вопрос сформулирован как "есть ошибка?"
        # (contradicts, grammar_errors, lexical_errors) — "no" это хорошо.
        def status(ans: NoulAnswer, good_when: str) -> str:
            if ans.label is None:
                return "unknown"
            if ans.label == "uncertain":
                return "uncertain"
            return "ok" if ans.label == good_when else "issue"

        return {
            "overall_label": overall.label,
            "overall_confidence": overall.confidence,
            "overall_reliable": (
                overall.confidence is not None
                and overall.confidence >= CONFIDENCE_THRESHOLD
            ),
            "meaning": status(contradicts, good_when="no"),
            "naturalness": status(natural, good_when="yes"),
            "grammar": status(grammar, good_when="no"),
            "lexical": status(lexical, good_when="no"),
        }


translation_eval_service = TranslationEvalService()