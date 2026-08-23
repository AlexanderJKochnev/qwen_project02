# app.support.tasting.service.py
from app.core.services.service import Service
from app.support import BaseIngredient, Body, Glassware, Scale, TastingNote
from app.support.tasting.repository import (
    BaseIngredientRepository,
    BodyRepository,
    GlasswareRepository,
    ScaleRepository,
    TastingNoteRepository,
)


class BaseIngredientService(Service):
    model = BaseIngredient
    repository = BaseIngredientRepository


class BodyService(Service):
    model = Body
    repository = BodyRepository


class GlasswareService(Service):
    model = Glassware
    repository = GlasswareRepository


class ScaleService(Service):
    model = Scale
    repository = ScaleRepository


class TastingNoteService(Service):
    model = TastingNote
    repository = TastingNoteRepository
