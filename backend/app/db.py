"""Database models. JSON columns hold each row's fields so sections can grow without migrations."""
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text, create_engine, ForeignKey, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import DATABASE_URL

engine = create_engine(DATABASE_URL, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(20), default="viewer")  # admin | manager | developer | viewer
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    session_version: Mapped[int] = mapped_column(Integer, default=1)  # bump to sign out everywhere
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(60), primary_key=True)
    ord: Mapped[int] = mapped_column(Integer, default=99)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[str] = mapped_column(String(20), default="")
    updated_by: Mapped[str] = mapped_column(String(120), default="")
    via: Mapped[str] = mapped_column(String(20), default="web")


class Item(Base):
    __tablename__ = "items"
    id: Mapped[str] = mapped_column(String(60), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(60), ForeignKey("projects.id"), index=True)
    section: Mapped[str] = mapped_column(String(20), index=True)
    ord: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[str] = mapped_column(String(20), default="")
    updated_by: Mapped[str] = mapped_column(String(120), default="")
    via: Mapped[str] = mapped_column(String(20), default="web")
    last_change: Mapped[str] = mapped_column(String(200), default="")


class Change(Base):
    """Append-only history of every change, with before and after."""
    __tablename__ = "changes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    who: Mapped[str] = mapped_column(String(120))
    via: Mapped[str] = mapped_column(String(20))
    entity: Mapped[str] = mapped_column(String(20))
    entity_id: Mapped[str] = mapped_column(String(60))
    action: Mapped[str] = mapped_column(String(20))
    before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")


Index("ix_changes_entity", Change.entity, Change.entity_id)


class TaskNote(Base):
    """A task's timeline: issues raised by managers, replies, confirmations and checkpoint ticks."""
    __tablename__ = "task_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str] = mapped_column(String(60), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # issue | reply | confirm | check
    text: Mapped[str] = mapped_column(Text, default="")
    who: Mapped[str] = mapped_column(String(120))
    who_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    role: Mapped[str] = mapped_column(String(20), default="")
    at: Mapped[str] = mapped_column(String(20))
    round: Mapped[int] = mapped_column(Integer, default=1)


class Attachment(Base):
    """A screenshot or video attached to a task note. Files live in TRACKER_UPLOAD_DIR under a random name."""
    __tablename__ = "attachments"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    note_id: Mapped[int] = mapped_column(Integer, index=True)
    task_id: Mapped[str] = mapped_column(String(60), index=True)
    name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))  # image | video
    mime: Mapped[str] = mapped_column(String(60))
    size: Mapped[int] = mapped_column(Integer, default=0)
    original_size: Mapped[int] = mapped_column(Integer, default=0)
    path: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), default="ready")  # processing | ready
    who: Mapped[str] = mapped_column(String(120))
    who_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    at: Mapped[str] = mapped_column(String(20))


def init_db():
    Base.metadata.create_all(engine)
    # Older installs used an "editor" role; it is now "developer".
    with SessionLocal() as s:
        s.query(User).filter(User.role == "editor").update({User.role: "developer"})
        s.commit()
