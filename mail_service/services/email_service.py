import json
import logging
import re

import httpx

from mail_service.services.errors import DeliveryError


logger = logging.getLogger(__name__)


class EmailService:
    """Delivers email messages through the Resend HTTP API."""

    def __init__(self, api_key: str, sender: str, http_client: httpx.Client):
        self.api_key = api_key
        self.sender = sender
        self.http_client = http_client

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def send(self, recipient: str, subject: str, text: str, html: str, attachments: list[dict]) -> str | None:
        if not self.api_key:
            raise DeliveryError("RESEND_API_KEY no está configurada")
        payload = {"from": self.sender, "to": [recipient], "subject": subject}
        if html:
            payload["html"] = html
        if text:
            payload["text"] = text
        if attachments:
            payload["attachments"] = attachments
        try:
            response = self.http_client.post(
                "https://api.resend.com/emails",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=20,
            )
            response.raise_for_status()
            result = response.json()
        except httpx.HTTPStatusError as error:
            detail = re.sub(
                r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
                "[correo oculto]",
                error.response.text[:2048],
                flags=re.IGNORECASE,
            )
            raise DeliveryError(f"Resend rechazó el envío: {detail}") from error
        except (httpx.RequestError, json.JSONDecodeError) as error:
            raise DeliveryError("No se pudo completar la solicitud a Resend") from error
        return result.get("id") if isinstance(result, dict) else None

    def send_many(self, recipients: list[str], subject: str, text: str, html: str, attachments: list[dict]) -> dict:
        """Send one separate message to each recipient and summarize outcomes."""
        sent = 0
        failed = 0
        for index, recipient in enumerate(recipients, start=1):
            try:
                self.send(recipient, subject, text, html, attachments)
                sent += 1
                logger.info("Resend accepted bulk message position=%s", index)
            except DeliveryError as error:
                failed += 1
                logger.error("Resend rejected bulk message position=%s: %s", index, error)
        return {"sent": sent, "failed": failed}
