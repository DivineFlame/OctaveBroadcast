"""Periodic housekeeping: data retention."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from .config import get_settings
from .db import session_scope
from .models import Run, WebhookEvent, utcnow

log = logging.getLogger("octavebroadcast.maintenance")

UNMATCHED_WEBHOOK_DAYS = 30
INTERVAL_SECONDS = 6 * 3600


def cleanup() -> dict:
    """Delete runs older than RUN_RETENTION_DAYS (if set) and old webhooks that never matched a run."""
    settings = get_settings()
    removed = {"runs": 0, "webhooks": 0}
    with session_scope() as db:
        if settings.run_retention_days > 0:
            cutoff = utcnow() - timedelta(days=settings.run_retention_days)
            old = db.query(Run.id).filter(Run.opened_at < cutoff)
            ids = [r[0] for r in old.all()]
            if ids:
                db.query(WebhookEvent).filter(WebhookEvent.run_id.in_(ids)).delete(synchronize_session=False)
                removed["runs"] = db.query(Run).filter(Run.id.in_(ids)).delete(synchronize_session=False)
        cutoff = utcnow() - timedelta(days=UNMATCHED_WEBHOOK_DAYS)
        removed["webhooks"] = (
            db.query(WebhookEvent)
            .filter(WebhookEvent.run_id.is_(None), WebhookEvent.received_at < cutoff)
            .delete(synchronize_session=False)
        )
    if removed["runs"] or removed["webhooks"]:
        log.info("Cleanup removed %s runs and %s unmatched webhooks", removed["runs"], removed["webhooks"])
    return removed


async def run_periodically() -> None:
    while True:
        try:
            await asyncio.to_thread(cleanup)
        except Exception:  # noqa: BLE001
            log.warning("Cleanup failed", exc_info=True)
        await asyncio.sleep(INTERVAL_SECONDS)
