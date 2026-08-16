# app/support/subcategory/schemas.py

from typing import Optional

from pydantic import computed_field, Field

from app.core.schemas.base import (
    CreateResponse,
    CreateSchemaSub,
    ReadApiSchema,
    ReadSchema,
    UpdateSchema,
    DetailView,
    ListView,
    ColorMixin,
)
from app.support.category.schemas import CategoryCreateRelation, CategoryRead


class CustomReadSchema(ColorMixin):
    category: CategoryRead


class SubcategoryReadApiSchema(ReadApiSchema):
    category: ReadApiSchema = Field(exclude=True)

    def __get_lang__(
        self,
        lang: str = "_ru",
    ) -> str:
        schema, field_name = self.category, "name"
        if schema:
            prefix = getattr(schema, f"{field_name}{lang}") or getattr(
                schema, f"{field_name}"
            )
            return prefix
        return None

    @computed_field
    @property
    def category_ru(self) -> str:
        return self.__get_lang__("_ru")

    @computed_field
    @property
    def category_fr(self) -> str:
        return self.__get_lang__("_fr")

    @computed_field
    @property
    def category_en(self) -> str:
        return self.__get_lang__("")


class CustomCreateSchema(ColorMixin):
    category_id: int


class CustomCreateRelation(ColorMixin):
    category: CategoryCreateRelation


class CustomUpdSchema(ColorMixin):
    # category: Optional[CategoryCreateRelation]
    category_id: Optional[int] = None


class SubcategoryRead(ReadSchema, CustomReadSchema):
    pass


class SubcategoryReadRelation(SubcategoryRead):
    pass


class SubcategoryCreateRelation(CreateSchemaSub, CustomCreateRelation):
    pass


class SubcategoryCreate(CreateSchemaSub, CustomCreateSchema):
    pass


class SubcategoryUpdate(UpdateSchema, CustomUpdSchema):
    pass


class SubcategoryCreateResponseSchema(SubcategoryCreate, CreateResponse):
    pass


class SubcategoryDetailView(ColorMixin, DetailView):
    category: Optional[CategoryRead] = None


class SubcategoryListView(ColorMixin, ListView):
    # country: Optional[ListView] = None
    pass
