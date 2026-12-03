"""Queueing avatar processing jobs."""
from __future__ import annotations

import logging

from .config import get_settings

log = logging.getLogger(__name__)


def enqueue_avatar_processing(avatar_id: str) -> None:
    settings = get_settings()
    mode = settings.queue_mode
    if mode == "none":
        log.info("QUEUE_MODE=none: not processing avatar %s", avatar_id)
        return
    if mode == "sync":
        from worker.pipeline import process_avatar

        process_avatar(avatar_id)
        return

    from redis import Redis
    from rq import Queue

    queue = Queue(settings.queue_name, connection=Redis.from_url(settings.redis_url))
    queue.enqueue(
        "worker.pipeline.process_avatar",
        avatar_id,
        job_timeout=settings.job_timeout_seconds,
        result_ttl=86400,
        failure_ttl=7 * 86400,
    )
