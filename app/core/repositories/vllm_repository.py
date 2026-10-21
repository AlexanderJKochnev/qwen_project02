# app.core.repositorues.vllm_repository.py
"""
vllm repository

"""

from typing import Type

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
        response: dict = await openai_client.chat.completions.create(**request_params)
        if hasattr(response, "model_dump"):
            response = response.model_dump()
        return response
