"""ОбраШаркичики команд и событий."""

from bot.handlers.admin import router as admin_router
from bot.handlers.commands import router as commands_router
from bot.handlers.lifecycle import router as lifecycle_router
from bot.handlers.menu import router as menu_router
from bot.handlers.messages import router as messages_router
from bot.handlers.reactions import router as reactions_router
from bot.handlers.sp import router as sp_router
from bot.handlers.start import router as start_router
from bot.handlers.thanks import router as thanks_router

__all__ = [
    "admin_router",
    "commands_router",
    "lifecycle_router",
    "menu_router",
    "messages_router",
    "reactions_router",
    "sp_router",
    "start_router",
    "thanks_router",
]
