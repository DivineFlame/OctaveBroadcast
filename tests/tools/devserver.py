"""Run the app locally with SQLite, inline processing and the synthetic face detector (for UI testing).

    python -m tests.tools.devserver --port 8077 --data /tmp/ob-dev
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8077)
    parser.add_argument("--data", default="/tmp/ob-dev")
    args = parser.parse_args()
    data = Path(args.data)
    data.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("DATABASE_URL", f"sqlite:///{data / 'dev.db'}")
    os.environ.setdefault("DATA_DIR", str(data))
    os.environ.setdefault("QUEUE_MODE", "sync")
    os.environ.setdefault("ADMIN_EMAIL", "admin@example.com")
    os.environ.setdefault("ADMIN_PASSWORD", "correct-horse-battery")
    os.environ.setdefault("SECRET_KEY", "dev-secret-dev-secret-dev-secret-dev")
    os.environ.setdefault("COOKIE_SECURE", "false")
    os.environ.setdefault("DOGRAH_WEBHOOK_TOKEN", "hook-secret")
    os.environ.setdefault("PUBLIC_BASE_URL", f"http://127.0.0.1:{args.port}")

    from tests.tools.synthetic import SyntheticDetector
    from worker import landmarks

    landmarks.set_detector_factory(SyntheticDetector)
    import uvicorn

    from app.main import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
