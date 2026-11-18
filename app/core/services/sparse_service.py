# app.core.service.sparse_service.py
"""
применятся для тестирования - потому удалить
реальные методы см. app.core.config.sparse_client.py
"""

import asyncio
import math

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config.database.sparse_client import embed_documents, embed_query


class SparseService:

    @classmethod
    def _dot(cls, a: dict[str, float], b: dict[str, float]) -> float:
        """Разреженное скалярное произведение: сумма по общим токенам."""
        if len(a) > len(b):
            a, b = b, a
        return sum(w * b.get(tok, 0.0) for tok, w in a.items())

    @classmethod
    def _norm(cls, a: dict[str, float]) -> float:
        return math.sqrt(sum(w * w for w in a.values()))

    @classmethod
    async def compare_two_docs(cls, text_a: str, text_b: str) -> dict:
        """
        Сравнивает две фразы через sparse-embedder.

        Возвращает:
            {
              "dot":      <скалярное произведение>,
              "cosine":   <косинусное сходство>,
              "norm_a":   <норма вектора a>,
              "norm_b":   <норма вектора b>,
              "tokens_a": <кол-во ненулевых токенов a>,
              "tokens_b": <кол-во ненулевых токенов b>,
              "shared":   <кол-во общих токенов>,
            }
        """
        # Кодируем обе фразы как документы (для симметричного сравнения)
        va, vb = await embed_documents([text_a, text_b])
        dot, na, nb = (
            await asyncio.to_thread(cls._dot, va, vb),
            cls._norm(va),
            cls._norm(vb),
        )
        cosine = dot / (na * nb) if na > 0 and nb > 0 else 0.0
        shared = len(set(va) & set(vb))

        return {
            "phrase1": text_a,
            "phrase2": text_b,
            "dot": dot,
            "cosine": cosine,
            "norm_a": na,
            "norm_b": nb,
            "tokens_a": len(va),
            "tokens_b": len(vb),
            "shared": shared,
        }

    @classmethod
    async def search_in_docs(cls, query: str, docum: str) -> dict:
        """
        поиск фразы в документе

        Возвращает:
            {
              "dot":      <скалярное произведение>,
              "cosine":   <косинусное сходство>,
              "norm_a":   <норма вектора a>,
              "norm_b":   <норма вектора b>,
              "tokens_a": <кол-во ненулевых токенов a>,
              "tokens_b": <кол-во ненулевых токенов b>,
              "shared":   <кол-во общих токенов>,
            }
        """
        # Кодируем обе фразы как документы (для симметричного сравнения)
        vq = await embed_query(query)  # type="query"
        vd = (await embed_documents([docum]))[0]  # type="document"
        dot = cls._dot(vq, vd)

        return {
            "query": query,
            "document": docum,
            "dot": dot,
            "tokens_q": len(vq),
            "tokens_d": len(vd),
            "shared": len(set(vq) & set(vd)),
        }
