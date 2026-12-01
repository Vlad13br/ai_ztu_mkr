"""Імпорт aiogram без ~120 МБ пам'яті (той самий модуль, що в movie-bot).

aiogram/types/__init__.py викликає model_rebuild() для всіх ~440 типів Telegram, і pydantic одразу будує їм схеми
валідації — це ~120 МБ нативної пам'яті, хоча боту треба кілька типів. Тут model_rebuild на час імпорту лише
запам'ятовує простір імен типів, а схему кожен клас збере сам при першому використанні (pydantic робить це
автоматично для «не до кінця визначених» моделей, шукаючи імена в __pydantic_parent_namespace__).
Методи (SendMessage…) і так будуються ліниво — їм дається той самий простір імен.

install() треба викликати до першого `import aiogram`. tests/test_lazy_aiogram.py проганяє справжній шлях aiogram з лінивими моделями.
"""
import sys

from pydantic import BaseModel


def install() -> None:
    if "aiogram" in sys.modules:
        return
    orig = BaseModel.model_rebuild.__func__
    namespace: dict = {}

    def remember(cls, *, _types_namespace=None, **kwargs):
        if _types_namespace is None:
            return orig(cls, **kwargs)
        namespace.update(_types_namespace)
        cls.__pydantic_parent_namespace__ = namespace   # один словник на всіх, без копій
        return None

    BaseModel.model_rebuild = classmethod(remember)
    try:
        import aiogram.methods
        import aiogram.types  # noqa: F401
    finally:
        BaseModel.model_rebuild = classmethod(orig)
    for name in aiogram.methods.__all__:
        cls = getattr(aiogram.methods, name)
        if isinstance(cls, type) and issubclass(cls, BaseModel) and not cls.__pydantic_parent_namespace__:
            cls.__pydantic_parent_namespace__ = namespace
