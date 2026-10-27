# app.core.schemas.translate_schema.py
from typing import Any, List, Literal, Optional, Tuple, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator

# from app.core.enum import Languages, Preset, Prompts, Writers


class GenerationParams(BaseModel):
    """Параметры генерации vLLM"""

    temperature: float = Field(
        default=0.1,
        ge=0.0,
        le=2.0,
        description="Температура генерации. 0.0 = детерминированный режим",
    )
    top_p: float = Field(
        default=0.85,
        ge=0.0,
        le=1.0,
        description="Nucleus sampling. Ограничивает выбор токенов кумулятивной вероятностью",
    )
    top_k: int = Field(
        default=50,
        ge=0,
        le=200,
        description="Ограничение выборки K наиболее вероятных токенов. 0 = отключен",
    )
    frequency_penalty: float = Field(
        default=0.2,
        ge=-2.0,
        le=2.0,
        description="Штраф за повторение токенов (учитывает частоту)",
    )
    presence_penalty: float = Field(
        default=0.1, ge=-2.0, le=2.0, description="Штраф за повторение тем (бинарный)"
    )
    repeat_penalty: float = Field(
        default=1.1,
        ge=0.5,
        le=2.0,
        description="Экспоненциальный штраф за повторение токенов",
    )
    max_tokens: int = Field(
        default=2048,
        ge=1,
        le=4096,
        description="Максимальное количество токенов в ответе",
    )
    seed: int = Field(
        default=42, ge=0, le=2147483647, description="Сид для воспроизводимости"
    )
    min_p: float = Field(
        default=0.04,
        ge=0.0,
        le=1.0,
        description="Минимальная вероятность токена относительно max_probability",
    )
    typical_p: float = Field(
        default=0.92,
        ge=0.0,
        le=1.0,
        description="Typical sampling. Отбрасывает нетипичные токены",
    )
    stop: List[str] = Field(default=[], description="Стоп-последовательности")

    class Config:
        json_schema_extra = {
            "example": {
                "temperature": 0.1,
                "top_p": 0.85,
                "top_k": 50,
                "frequency_penalty": 0.2,
                "presence_penalty": 0.1,
                "repeat_penalty": 1.1,
                "max_tokens": 2048,
                "seed": 42,
                "min_p": 0.04,
                "typical_p": 0.92,
                "stop": [],
            }
        }


class LanguagePair(BaseModel):
    """
        на входе.
        пара языков для перевода.
        оригинал по умолчанию англ.
    """
    origin_lang: str = Field(description="язык оригинала")
    destin_lang: str = Field(description="язык перевода")


class Language(BaseModel):
    """ структура одного языка"""
    name: str = Field(description="название языка")
    suff: str = Field(description="языковой суффикс поля например '_ru', '' (для default)")
    iso: str = Field(description="код ISO 639-1 например 'ru', 'en'")
    
class LanguagePairOut(BaseModel):
    """ структура пары языков"""
    origin_lang: Language = Field(description='язык оригинала')
    destin_lang: Language = Field(description='язык перевода')


class ProptionSchema(BaseModel):
    # Название пресета
    # preset: str = Field(..., max_length=50, description="Уникальное имя пресета")

    # Размер контекстного окна (токенов). Диапазон: от 1 до лимита модели
    # num_ctx: int = Field(default=8192, ge=1, le=128000)

    # Креативность/случайность. Диапазон: 0 — строгость, 2 — хаос
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)

    # Nucleus sampling. Диапазон: 0–1
    top_p: float = Field(default=0.1, ge=0.0, le=1.0)

    # Ограничивает выбор N самыми вероятными токенами. Диапазон: 1–100
    # top_k: int = Field(default=40, ge=1, le=100)

    # Зерно генерации для повторяемости результата. Любое целое число или None
    seed: Optional[int] = Field(default=None)

    # Максимальное количество генерируемых токенов. Диапазон: ge=-2 (Ollama принимает -1/-2 для безлимита)
    # num_predict: int = Field(default=1000, ge=-2)

    # Штраф за повторение слов. Диапазон: 1.0–2.0 (Ollama технически принимает от 0.0, но по доке 1.0+)
    # repeat_penalty: float = Field(default=1.1, ge=0.0, le=2.0)

    # Список стоп-последовательностей. Инициализируем пустой список по умолчанию вместо None
    # для удобства итерации в коде, но разрешаем None из базы.
    stop: Optional[List[str]] = Field(default=None)

    # Альтернатива Top-P. Диапазон: 0–1
    # min_p: float = Field(default=0.05, ge=0.0, le=1.0)

    # Typical sampling. Диапазон: 0–1
    # typical_p: float = Field(default=0.9, ge=0.0, le=1.0)

    # Штраф за частоту слов. В Ollama/OpenAI диапазон обычно от -2.0 до 2.0
    frequency_penalty: float = Field(default=0.3, ge=-2.0, le=2.0)

    # Штраф за присутствие темы. В Ollama/OpenAI диапазон обычно от -2.0 до 2.0
    presence_penalty: float = Field(default=0.2, ge=-2.0, le=2.0)

    # Флаг включения размышлений (например, для DeepSeek R1)
    # thinking: bool = Field(default=False)

    # Конфигурация для бесшовной работы с SQLAlchemy
    model_config = ConfigDict(
        from_attributes=True,  # Заменяет orm_mode=True из v1
        validate_assignment=True  # Проверяет ограничения, даже если вы меняете поля на лету
    )

    # Кастомный валидатор для поля stop (на случай, если из Postgres JSON прилетит строка или пустой массив)
    @field_validator('stop')
    @classmethod
    def validate_stop_sequences(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        # Фильтруем пустые строки из списка стоп-слов, если они случайно туда попали
        return [item for item in v if item]


class ContentSchema(BaseModel):
    content: str = Field(description='промпт')


class SystemMessage(ContentSchema):
    role: Literal["system"] = "system"


class UserMessage(ContentSchema):
    role: Literal["user"] = "user"


class AssistantMessage(ContentSchema):
    """ ответы ассистента """
    role: Literal["assistant"] = "assistant"


class MessagesSchema:
    messages: List[Union[SystemMessage, UserMessage, AssistantMessage]] = Field(
            ...,
            description="Список сообщений в правильном для LLM порядке"
            )

class MessageDictSchema:
    system: SystemMessage
    user: UserMessage
    assistance: Optional[AssistantMessage] = None


class MessageDictList:
    messages: List[MessageDictSchema]


class RequestParamsSchema(MessagesSchema, ProptionSchema):
    """
    готовая схема для загрузки в vLLM
    """
    model: Literal["/model"] = "/model"

class AhoCorasickSchema:
    """
    ссылки на словари ahocorasick.Automaton
    """
    cleaner_auto: Optional[Any] = Field(None, exclude=True)
    translator_auto: Optional[Any] = Field(None, exclude=True)


class FieldsSchema:
    """
    ссылки на поля модели
    """
    field_origin: Optional[Any] = Field(None, exclude=True)
    field_destin: Optional[Any] = Field(None, exclude=True)

class IdSchema(BaseModel):
    id: Optional[int] = None


class Response:
    content: Optional[str] = None


class ResponseDict:
    content_dict: Optional[dict] = None


class ResponseParamsSchema(RequestParamsSchema, LanguagePairOut, IdSchema, ResponseDict, Response):
    """
    схема длинного ответа
    """
    category: Optional[str] = None
    original: Optional[str] = None
    translate: Optional[str] = None


class RequestParamsSchemaAdv(AhoCorasickSchema,
                             FieldsSchema, ResponseParamsSchema):
    """
    RequestParamsSchema + дополнительые поля для анализа словарных слов и выражений
    """
    pass


class InputSchema(BaseModel):
    params: str = Field(description="параметры перевода/генерации текста")
    language: LanguagePair
    system_prompt: SystemMessage
    user_prompt: UserMessage
    
class TranslateInput(InputSchema):
    original: str = Field(description="Текст для перевода")
    drink: Optional[str] = Field('Wine', description="Категория напитка")

class AnalyseBulk(InputSchema):
    original: str = Field(description="Текст для перевода")
    translate: Optional[str] = None
    # analyse_system_prompt: SystemMessage
    # user_prompt = UserMessage


class NewInputSchema(BaseModel):
    """
    system_prompt
    user_prompt
    assistance_prompt [Optional]
    proption
    category [Optional] ?
    -----
    customize:
        original/translate
        
    """
    system_prompt: str = Field(description="название системного промпта")
    user_prompt: str = Field(description="название пользовательского промпта")
    assistance_prompt: Optional[str] = Field(None, description="название промпта ассистента")
    proption: str = Field(description="название настройки для этого этапа vllm")
    category: Optional[str] = Field(description="категория/область знаний")
    langs: Optional[LanguagePair] = Field(description="языки оригинала/перевода")
    
class SpellCheckerInputSchema(BaseModel):
    system_prompt: str = Field(description="название системного промпта")
    user_prompt: str = Field(description="название пользовательского промпта")
    assistance_prompt: Optional[str] = Field(None, description="название промпта ассистента")
    proption: str = Field(description="название настройки для этого этапа vllm")
    