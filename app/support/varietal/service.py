# app.support.varietal.service.py
from app.core.services.service import Service
from app.support import Varietal
from app.support.varietal.repository import VarietalRepository


class VarietalService(Service):
    model = Varietal
    repository = VarietalRepository
