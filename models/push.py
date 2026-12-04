from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


class PushSubscriptionORM(Base):
    """A browser that asked to be told about one queue entry (DECISIONS.md, item 56).

    Deleted with the entry. last_kind is what was last sent ("next" or "called"): claiming
    it with a conditional UPDATE keeps one notification per step even with several processes.
    """

    __tablename__ = "push_subscriptions"
    __table_args__ = (
        UniqueConstraint("entry_id", "endpoint", name="uq_push_entry_endpoint"),
        CheckConstraint(
            "last_kind IS NULL OR last_kind IN ('next', 'called')", name="ck_push_last_kind"
        ),
    )

    entry_id: Mapped[str] = mapped_column(
        ForeignKey("entries.id", ondelete="CASCADE"), nullable=False, index=True
    )
    endpoint: Mapped[str] = mapped_column(String(1000), nullable=False)
    p256dh: Mapped[str] = mapped_column(String(100), nullable=False)
    auth: Mapped[str] = mapped_column(String(40), nullable=False)
    last_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
