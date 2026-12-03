"""Run an RQ worker with the synthetic detector (for local end-to-end testing without the MediaPipe model)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def main() -> None:
    from redis import Redis
    from rq import Queue, Worker

    from app.config import get_settings
    from tests.tools.synthetic import SyntheticDetector
    from worker import landmarks

    landmarks.set_detector_factory(SyntheticDetector)
    settings = get_settings()
    conn = Redis.from_url(settings.redis_url)
    Worker([Queue(settings.queue_name, connection=conn)], connection=conn).work(burst="--burst" in sys.argv)


if __name__ == "__main__":
    main()
