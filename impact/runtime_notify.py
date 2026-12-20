"""Private runtime destinations are injected by the host, never supplied by an API caller."""
import hashlib
import hmac
import json
from typing import Protocol
from urllib.parse import urlsplit

import httpx2

from .runtime_models import Delivery


class RuntimeAdapter(Protocol):
    """Implement this interface for the host's email or webhook provider."""

    def deliver(self, notification: Delivery, *, idempotency_key: str) -> None: ...


def partner_webhooks(config: str) -> dict:
    """Explicit organization and customer allowlist. No routing information from review requests."""
    from pydantic import SecretStr, TypeAdapter
    from .models import OpaqueId, StrictModel

    class Destination(StrictModel):
        tenant_id: OpaqueId
        customer_id: OpaqueId
        url: SecretStr
        secret: SecretStr

    try:
        routes = {}
        for item in TypeAdapter(list[Destination]).validate_json(config):
            key = (item.tenant_id, item.customer_id)
            if key in routes:
                raise ValueError
            routes[key] = SignedWebhook(item.url.get_secret_value(), item.secret.get_secret_value().encode())
        return routes
    except ValueError:
        raise RuntimeError("Invalid partner notification configuration.") from None


class SignedWebhook:
    def __init__(self, url: str, secret: bytes, *, transport: httpx2.BaseTransport | None = None):
        target = urlsplit(url)
        if (target.scheme != "https" or not target.hostname or target.username is not None
                or target.query or target.fragment or len(secret) < 32):
            raise ValueError("Use a trusted HTTPS destination and a signing key of at least 32 bytes.")
        self._url, self._secret, self._transport = url, secret, transport

    def deliver(self, notification, *, idempotency_key: str) -> None:
        data = notification.model_dump(mode="json", include={
            "tenant_id", "service_id", "environment", "notification_id", "alert_id", "event", "message", "updated_at",
        })
        payload = json.dumps(data, separators=(",", ":")).encode()
        signature = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        headers = {"Content-Type": "application/json", "Idempotency-Key": idempotency_key,
                   "X-Impact-Signature": "sha256=" + signature}
        with httpx2.Client(timeout=3, transport=self._transport, follow_redirects=False, trust_env=False) as client:
            with client.stream("POST", self._url, content=payload, headers=headers) as response:
                if not response.is_success:
                    raise ValueError("Webhook rejected.")
