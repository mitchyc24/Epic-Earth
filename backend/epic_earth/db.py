"""The render cache: one row per (date, output settings)."""

from __future__ import annotations

import threading
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import (
    Date,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# Render states, in the order a job moves through them.
QUEUED = "queued"
DOWNLOADING = "downloading"
RENDERING = "rendering"
ENCODING = "encoding"
DONE = "done"
FAILED = "failed"
ACTIVE_STATES = (DOWNLOADING, RENDERING, ENCODING)


class Render(Base):
    __tablename__ = "renders"
    __table_args__ = (UniqueConstraint("day", "render_key", name="uq_day_render_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    render_key: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default=QUEUED, index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)  # 0..1
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    image_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_image_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_image_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    video_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    video_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    web_video_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    web_video_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gif_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    gif_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Database:
    def __init__(self, url: str):
        kwargs = {}
        if url.startswith("sqlite"):
            # The worker threads and the API share one SQLite file.
            kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        self.engine: Engine = create_engine(url, **kwargs)
        self.Session = sessionmaker(self.engine, expire_on_commit=False)
        self._claim_lock = threading.Lock()
        Base.metadata.create_all(self.engine)

    def get(self, day: date, render_key: str) -> Render | None:
        with self.Session() as s:
            return s.scalar(select(Render).where(Render.day == day, Render.render_key == render_key))

    def enqueue(self, day: date, render_key: str) -> tuple[Render, bool]:
        """Queue a render unless one exists. A failed render is retried.
        Returns the row and whether this call queued it."""
        with self.Session() as s:
            row = s.scalar(select(Render).where(Render.day == day, Render.render_key == render_key))
            if row is None:
                row = Render(day=day, render_key=render_key, status=QUEUED)
                s.add(row)
            elif row.status == FAILED:
                row.status, row.progress, row.error = QUEUED, 0.0, None
            else:
                return row, False
            s.commit()
            return row, True

    def queued_count(self) -> int:
        with self.Session() as s:
            return len(s.scalars(select(Render.id).where(Render.status == QUEUED)).all())

    def queue_position(self, row: Render) -> int:
        """How many queued jobs are ahead of this one (0 = next)."""
        with self.Session() as s:
            return len(
                s.scalars(select(Render.id).where(Render.status == QUEUED, Render.id < row.id)).all()
            )

    def claim_next(self) -> Render | None:
        """Atomically take the oldest queued job. Safe across threads and,
        thanks to the conditional UPDATE, across processes too."""
        with self._claim_lock, self.Session() as s:
            while True:
                row = s.scalar(select(Render).where(Render.status == QUEUED).order_by(Render.id).limit(1))
                if row is None:
                    return None
                claimed = s.execute(
                    update(Render)
                    .where(Render.id == row.id, Render.status == QUEUED)
                    .values(status=DOWNLOADING, progress=0.0, started_at=utcnow(),
                            attempts=Render.attempts + 1)
                ).rowcount
                s.commit()
                if claimed:
                    s.refresh(row)
                    return row

    def update(self, render_id: int, **values) -> None:
        with self.Session() as s:
            s.execute(update(Render).where(Render.id == render_id).values(**values))
            s.commit()

    def requeue_stale(self, older_than: timedelta = timedelta(minutes=10)) -> int:
        """Put back in the queue jobs whose worker stopped mid-render.

        A running job reports progress every second or so, so one that has
        been silent this long belongs to a worker that died or restarted.
        Safe with several workers, unlike re-queueing every active job."""
        with self.Session() as s:
            n = s.execute(
                update(Render)
                .where(Render.status.in_(ACTIVE_STATES), Render.updated_at < utcnow() - older_than)
                .values(status=QUEUED, progress=0.0)
            ).rowcount
            s.commit()
            return n
