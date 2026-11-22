# app.support.lwin.service.py
from app.core.services.service import Service
from app.support.lwin.repository import LwinRepository


class LwinService(Service):
    repository = LwinRepository
    default = ["lwin"]
