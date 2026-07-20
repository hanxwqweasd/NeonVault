from aiogram.filters.callback_data import CallbackData


class NavCallback(CallbackData, prefix="nav"):
    page: str


class PlanCallback(CallbackData, prefix="plan"):
    plan_id: str
    purpose: str


class PayCallback(CallbackData, prefix="pay"):
    provider: str
    plan_id: str
    purpose: str


class PromoCallback(CallbackData, prefix="promo"):
    plan_id: str


class AdminCallback(CallbackData, prefix="adm"):
    page: str


class AdminUserCallback(CallbackData, prefix="admu"):
    action: str
    telegram_id: int


class AdminPlanCallback(CallbackData, prefix="admp"):
    action: str
    plan_id: str


class WalletCallback(CallbackData, prefix="wal"):
    action: str
    value: str


class DeviceCallback(CallbackData, prefix="dev"):
    action: str
    device_key: str
