"""Мидлвари, общие для всех обработчиков."""

from bot.middlewares.db import DbSessionMiddleware

__all__ = ["DbSessionMiddleware"]
