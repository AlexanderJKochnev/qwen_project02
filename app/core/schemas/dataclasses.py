# app.core.schemas.dataclasses.py
"""
    dataclass VS pydantic model
    скорость примерно одинаковая
    dataclass чуть быстрее, pydantic удобнее
"""

from dataclasses import dataclass

@dataclass(slots=True)
class SimpleTranslate:
    original: str
    system_prompt: str
    user_prompt: str
    params: str
    lang: str
