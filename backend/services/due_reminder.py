"""One reminder per assigned todo and due date. Repeating the job does not notify again."""
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.pending_item import DueReminder, PendingItem


def source_path(item: PendingItem) -> str | None:
    if item.source_type == "次年建议采纳" and item.id:
        return f"/financial-workflows?kind=next-cycle&open={item.id}"
    if item.source_type and item.source_id:
        return None
    return None


async def scan_due_reminders(db: AsyncSession, today: date | None = None) -> list[DueReminder]:
    today = today or date.today()
    items = (await db.scalars(select(PendingItem).where(
        PendingItem.status != "已解决",
        PendingItem.due_date.is_not(None),
        PendingItem.due_date <= today,
        PendingItem.assigned_to != "",
    ))).all()
    created: list[DueReminder] = []
    for item in items:
        reminder = DueReminder(
            pending_id=item.id,
            due_date=item.due_date,
            assignee_id=item.assigned_to,
            source_type=item.source_type,
            source_id=item.source_id or item.id,
            reminded_at=datetime.now(),
        )
        try:
            async with db.begin_nested():
                db.add(reminder)
                await db.flush()
        except IntegrityError:
            continue
        created.append(reminder)
    return created
