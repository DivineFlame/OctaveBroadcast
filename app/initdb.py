"""Create tables and the first admin user. Run once before starting the web workers:

    python -m app.initdb
"""
from __future__ import annotations

import logging
import time

from sqlalchemy.exc import OperationalError

from .db import init_db, session_scope
from .security import ensure_admin_user

log = logging.getLogger("octavebroadcast.initdb")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for attempt in range(1, 31):
        try:
            init_db()
            with session_scope() as db:
                ensure_admin_user(db)
            log.info("Database ready")
            return
        except OperationalError as exc:
            log.warning("Database not ready yet (attempt %s): %s", attempt, str(exc).splitlines()[0])
            time.sleep(2)
    raise SystemExit("Database never became ready")


if __name__ == "__main__":
    main()
