from __future__ import annotations

import os
from contextlib import contextmanager
from typing import Iterator, Optional

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from .config import env

if env.database_url.startswith("sqlite:///"):
    path = env.database_url.removeprefix("sqlite:///")
    if path and path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

engine = create_engine(
    env.database_url,
    connect_args={"check_same_thread": False} if env.database_url.startswith("sqlite") else {},
)

if env.database_url.startswith("sqlite"):

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):  # pragma: no cover - trivial
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


def init_db() -> None:
    from . import models  # noqa: F401  (register tables)

    SQLModel.metadata.create_all(engine)


@contextmanager
def session_scope() -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as s:
        yield s


def get_session() -> Iterator[Session]:
    with Session(engine, expire_on_commit=False) as s:
        yield s


def read_setting(key: str) -> Optional[str]:
    from .models import Setting

    with session_scope() as s:
        row = s.exec(select(Setting).where(Setting.key == key)).first()
        return row.value if row else None


def write_setting(key: str, value: str) -> None:
    from .models import Setting

    with session_scope() as s:
        row = s.get(Setting, key)
        if row:
            row.value = value
        else:
            row = Setting(key=key, value=value)
        s.add(row)
        s.commit()
