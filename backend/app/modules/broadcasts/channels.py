from app.core.enums import BroadcastDelivery


def sends_telegram(delivery: BroadcastDelivery) -> bool:
    return delivery in (BroadcastDelivery.TELEGRAM, BroadcastDelivery.ALL)


def sends_email(delivery: BroadcastDelivery, email_fallback: bool) -> bool:
    return delivery in (BroadcastDelivery.EMAIL, BroadcastDelivery.ALL) or email_fallback


def sends_app(delivery: BroadcastDelivery) -> bool:
    return delivery is BroadcastDelivery.APP
