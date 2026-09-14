# app.core.config.database.vllm_async.py
import httpx
from openai import AsyncOpenAI


class VllmClentManager:
    client: AsyncOpenAI = None
    httpx_client: httpx.AsyncClient = None
