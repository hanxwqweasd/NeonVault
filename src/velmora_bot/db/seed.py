from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from velmora_bot.db.models import Plan

DEFAULT_PLANS = (
    {
        "slug": "month",
        "title": "1 месяц",
        "description": "Оптимально для первого подключения",
        "duration_days": 30,
        "price_rub_minor": 15_000,
        "price_xtr": 150,
        "device_limit": 3,
        "traffic_limit_gb": 0,
        "sort_order": 10,
    },
    {
        "slug": "quarter",
        "title": "3 месяца",
        "description": "Выгоднее помесячной оплаты",
        "duration_days": 90,
        "price_rub_minor": 39_000,
        "price_xtr": 390,
        "device_limit": 3,
        "traffic_limit_gb": 0,
        "sort_order": 20,
    },
    {
        "slug": "year",
        "title": "1 год",
        "description": "Максимальная выгода",
        "duration_days": 365,
        "price_rub_minor": 129_000,
        "price_xtr": 1290,
        "device_limit": 3,
        "traffic_limit_gb": 0,
        "sort_order": 30,
    },
)


async def seed_default_plans(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as session, session.begin():
        existing = set((await session.scalars(select(Plan.slug))).all())
        for values in DEFAULT_PLANS:
            if values["slug"] not in existing:
                session.add(Plan(**values))
