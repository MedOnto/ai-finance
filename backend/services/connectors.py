from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal, Protocol, Sequence

from models.config import settings


@dataclass(frozen=True)
class LedgerLine:
    external_id: str
    entity_id: str
    account_code: str
    period: str
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class InvoiceCheck:
    verified: bool | None
    reference: str | None


@dataclass(frozen=True)
class NotificationMessage:
    id: str
    recipients: tuple[str, ...]
    subject: str
    body: str


class LedgerConnector(Protocol):
    async def fetch_ledger(self, entity_id: str, period: str) -> Sequence[LedgerLine]: ...
    async def exchange_rate(self, source: str, target: str, day: date) -> Decimal | None: ...


class InvoiceConnector(Protocol):
    async def verify(self, number: str, amount: Decimal, issued_on: date) -> InvoiceCheck: ...


class NotificationConnector(Protocol):
    async def deliver(self, channel: str, message: NotificationMessage) -> Literal["simulated", "sent", "unconfigured"]: ...


class DemoFinanceConnector:
    async def fetch_ledger(self, entity_id: str, period: str) -> Sequence[LedgerLine]:
        return [LedgerLine(f"DEMO-{entity_id}-{period}", entity_id, "6602", period, "CNY", Decimal("1000.00"))]

    async def exchange_rate(self, source: str, target: str, day: date) -> Decimal | None:
        return Decimal(1) if source == target else None

    async def verify(self, number: str, amount: Decimal, issued_on: date) -> InvoiceCheck:
        return InvoiceCheck(verified=None, reference=f"DEMO-{number}")

    async def deliver(self, channel: str, message: NotificationMessage) -> Literal["simulated"]:
        return "simulated"


demo_connector = DemoFinanceConnector()


def get_notification_connector() -> NotificationConnector | None:
    return demo_connector if settings.DEPLOYMENT_MODE.strip().lower() == "demo" else None


def connector_status() -> dict:
    environment = settings.DEPLOYMENT_MODE.strip().lower()
    status = "simulated" if environment == "demo" else "unconfigured"
    return {"ledger": status, "invoice_verification": status, "exchange_rates": status, "external_notifications": status}
