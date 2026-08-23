# app.support.superfood.service.py
from app.core.services.service import Service
from app.support import Superfood
from app.support.superfood.repository import SuperfoodRepository


class SuperfoodService(Service):
    model = Superfood
    repository = SuperfoodRepository
