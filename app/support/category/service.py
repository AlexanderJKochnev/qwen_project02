# app.support.category.service.py
from app.core.services.service import Service
from app.support import Category
from app.support.category.repository import CategoryRepository


class CategoryService(Service):
    model = Category
    repository = CategoryRepository
