# app.core.schemas.dataclasses.py

from dataclasses import dataclass
from typing import Dict, Optional

@dataclass(slots=True)
class SimpleTranslate:
    original: str
    system_prompt: str
    user_prompt: str
    params: str
    lang: str