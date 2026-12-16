"""The Hub's routers, in the order they are tried: a path two of them could answer goes to the first."""

from fastapi import APIRouter

from app.api import telegram
from app.api.core_routers import CORE_ROUTERS, TELEGRAM_ROUTER_INDEX

ROUTERS: tuple[APIRouter, ...] = (
    *CORE_ROUTERS[:TELEGRAM_ROUTER_INDEX],
    telegram.router,
    *CORE_ROUTERS[TELEGRAM_ROUTER_INDEX:],
)
