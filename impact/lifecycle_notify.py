from datetime import datetime, timezone
from hashlib import sha256
from string import Formatter
from typing import Protocol
from uuid import UUID, uuid4

from .lifecycle_models import Channel, LifecycleRecord, Notification, NotificationKind, NotificationSettings


MAX_ATTEMPTS = 3
_TEMPLATE_FIELDS = {"event", "component", "announcement", "sunset", "documentation", "action"}


class EmailAdapter(Protocol):
    def deliver(self, notification: Notification, *, idempotency_key: str) -> None: ...


class WebhookAdapter(Protocol):
    def deliver(self, notification: Notification, *, idempotency_key: str) -> None: ...


def validate_settings(settings: NotificationSettings) -> None:
    if len(set(settings.channels)) != len(settings.channels):
        raise ValueError("Notification channels must be distinct.")
    for _, name, spec, conversion in Formatter().parse(settings.template):
        if name is not None and (name not in _TEMPLATE_FIELDS or spec or conversion):
            raise ValueError("Use only the documented plain notification placeholders.")


def build_notifications(
    record: LifecycleRecord, settings: NotificationSettings, event: NotificationKind, key: str, action: str, *,
    consumer: str | None = None, customer: str | None = None,
):
    component = record.component
    location = f"{component.method} {component.path_template}" if component.method else component.kind
    if component.pointer:
        location += f" · {component.pointer}"
    message = settings.template.format(
        event=event.replace("_", " "), component=f"{component.api_version} · {location}",
        announcement=record.announced_on or "unrecorded", sunset=record.sunset_on or "unscheduled",
        documentation=(record.plan.documentation_url if record.plan else None) or record.documentation_url or "unavailable",
        action=action,
    )
    now = datetime.now(timezone.utc)
    for channel in settings.channels:
        dedupe = sha256(f"{record.deprecation_id}|{event}|{key}|{channel}|{consumer or ''}".encode()).hexdigest()
        yield dedupe, Notification(
            notification_id=uuid4(), tenant_id=record.tenant_id, deprecation_id=record.deprecation_id,
            event=event, channel=channel, status="delivered" if channel == "in_app" else "pending", attempts=0,
            message=message, customer_id=customer, consumer_id=consumer, created_at=now, updated_at=now,
        )


def retry_delivery(store, tenant: str, notification_id: UUID, adapters: dict[Channel, EmailAdapter | WebhookAdapter]):
    notification = store.claim_notification(tenant, notification_id)
    if notification.status != "delivering":
        return notification
    return store.finish_delivery(notification, delivery_error(notification, adapters))


def delivery_error(notification, adapters) -> str | None:
    adapter = adapters.get(notification.channel)
    error = None
    if adapter is None:
        error = "No delivery adapter is configured for this channel."
    else:
        try:
            adapter.deliver(notification, idempotency_key=str(notification.notification_id))
        except Exception:
            error = "The delivery adapter returned an error."
    return error
