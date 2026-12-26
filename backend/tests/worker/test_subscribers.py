from app.core.event_bus import EventBus
from app.worker.subscribers import register_all_subscribers


def test_a_free_trial_is_handled_wherever_a_purchase_is() -> None:
    bus = EventBus()
    register_all_subscribers(bus)

    assert len(bus._handlers["SubscriptionTrialActivatedEvent"]) == len(
        bus._handlers["SubscriptionPurchasedEvent"]
    )
