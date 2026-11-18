# app.core.repositorues.vllm_repository.py
"""
vllm repository

"""

import asyncio
from typing import List, Tuple, Type, Union
from collections.abc import Callable

from loguru import logger
from openai import AsyncOpenAI

from app.core.types import ModelType


class VllmRepository:
    model: Type[ModelType]

    @classmethod
    async def __chat_vllm__(
        cls,
        request_params: dict,
        openai_client: AsyncOpenAI,
    ) -> dict:
        """
        запуск чата с vllm
        request_params: словарь валидированный по RequestParamsSchema
        response: response.choices[0].message.content.strip()
              {
                "id": "chatcmpl-bd644a898fcc4ae8b432744da8aefd99",
                "choices": [
                  {
                    "finish_reason": "stop",
                    "index": 0,
                    "logprobs": null,
                    "message": {
                      "content": "Intense-> Насыщенное\nconcentrated-> полнотелое\ndeep ruby-colored-> глубокого рубинового оттенка\nelegant-> элегантные\ncomplex aromas-> сложные ароматы\nred fruits-> красных фруктов\nsweet-> сладкими\nbalanced-> сбалансированными\ntannins-> танинами\nlong finish-> послевкусием",
                      "refusal": null,
                      "role": "assistant",
                      "annotations": null,
                      "audio": null,
                      "function_call": null,
                      "tool_calls": [],
                      "reasoning_content": null
                    },
                    "stop_reason": 106
                  }
                ],
                "created": 1791915016,
                "model": "/model",
                "object": "chat.completion",
                "service_tier": null,
                "system_fingerprint": null,
                "usage": {
                  "completion_tokens": 80,
                  "prompt_tokens": 1030,
                  "total_tokens": 1110,
                  "completion_tokens_details": null,
                  "prompt_tokens_details": null
                },
                "prompt_logprobs": null
              }


        """
        # logger.pretty(request_params)
        response: dict = await openai_client.chat.completions.create(**request_params)
        if hasattr(response, "model_dump"):
            response = response.model_dump()
        return response

    @classmethod
    async def __send_batch__(
        cls,
        openai_client: AsyncOpenAI,
        payload: List[dict],
        sem: asyncio.Semaphore,
        func=Callable[[List[dict], AsyncOpenAI], List[Union[dict, str]]],
    ) -> Tuple[Union[dict, str], ...]:
        """
        отправка массовых  запросов к vllm через семафор
        вызов см. app.core.services.translate_service.tier2_analyze
        """
        func = func or cls.__chat_vllm__

        async def one(data) -> Union[dict, str]:
            async with sem:
                # response = await cls.test_convert_chat_response(data, openai_client)
                response: Union[dict, str] = await func(data, openai_client)
                # logger.critical(f"==={response}===")
                return response

        return await asyncio.gather(*(one(d) for d in payload), return_exceptions=True)
        """
        for r in results:
            if isinstance(r, Exception):
            print(f"Ошибка: {r}")
        else:
            print(f"OK: {r}")
        """
