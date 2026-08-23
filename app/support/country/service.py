# app.support.country.service.py
from app.core.services.service import Service
from app.support import Country
from app.support.country.repository import CountryRepository


class CountryService(Service):
    model = Country
    repository = CountryRepository
