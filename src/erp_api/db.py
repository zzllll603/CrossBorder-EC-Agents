"""Small, explicit MySQL access layer for the local ERP API."""
from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")


def _port() -> int:
    return int(os.getenv("MYSQL_PORT", "3306"))


@contextmanager
def connection() -> Iterator[object]:
    """Yield one transaction-scoped DictCursor connection.

    Importing PyMySQL lazily keeps route discovery and unit-level imports usable
    until the optional MySQL driver has been installed.
    """
    try:
        import pymysql
    except ImportError as exc:  # pragma: no cover - installation error path
        raise RuntimeError("缺少 pymysql，请执行 pip install -r requirements.txt") from exc

    conn = pymysql.connect(
        host=os.getenv("MYSQL_HOST", "127.0.0.1"),
        port=_port(),
        user=os.getenv("MYSQL_USER", "root"),
        password=os.getenv("MYSQL_PASSWORD", ""),
        database=os.getenv("MYSQL_DATABASE", "motorparts_db"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
    )
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
