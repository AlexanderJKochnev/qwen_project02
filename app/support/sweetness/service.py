# app.support.sweetness.service.py
from app.core.services.service import Service
from app.support.sweetness.repository import SweetnessRepository


class SweetnessService(Service):
    repository = SweetnessRepository
