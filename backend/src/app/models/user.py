from datetime import datetime, time

from sqlalchemy import Boolean, DateTime, SmallInteger, String, Time, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..core.db.database import Base
from ..core.db.models import TimestampMixin, UUIDMixin


class User(Base, UUIDMixin, TimestampMixin):
    """A tenant. No SoftDeleteMixin — nothing deletes a user in Phase 1 (deliberate
    divergence from the template's default `User`, which soft-deletes; logged in
    decisions-log.md)."""

    __tablename__ = "users"

    first_name: Mapped[str] = mapped_column(String(30))
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)

    # Nullable: not everyone has a second name (common in several cultures), and
    # Google's own OAuth data doesn't always carry a family_name for every account.
    last_name: Mapped[str | None] = mapped_column(String(30), nullable=True, default=None)

    # Nullable: an OAuth-only user (Google sign-in, never set a password) has no hash.
    hashed_password: Mapped[str | None] = mapped_column(String, nullable=True, default=None)

    # Google link stored directly on users (nullable) rather than a separate table —
    # Phase 1 has exactly one OAuth provider.
    oauth_provider: Mapped[str | None] = mapped_column(String(20), nullable=True, default=None)
    oauth_sub: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)

    # IANA name; validated on write (schemas/user.py::IanaTimezone). Drives the briefing
    # schedule. Older rows were never validated, so readers fall back to UTC for a bad value
    # (core/briefing/schedule.py::user_zone).
    timezone: Mapped[str] = mapped_column(String(50), server_default="UTC", default="UTC")

    # Standard get_current_superuser dependency needs this even with no admin feature yet.
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False)

    # Onboarding state — stored directly on `users`, matching the exact precedent already
    # set for briefing settings (see erd.md's "Resolved" and decisions-log.md). First
    # onboarding-state fields on `users` at all.
    onboarding_status: Mapped[str] = mapped_column(
        String(20), default="not_started"
    )  # not_started | pending | ready | completed
    onboarding_suggested_goals: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=None)
    onboarding_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None
    )

    # Morning briefing settings (Feature 1.10) — on `users`, the erd.md precedent.
    # `briefing_time` is a LOCAL wall-clock time in `timezone`. `last_briefing_sent_at` is the
    # one-per-local-day guard (checked under a row lock in core/briefing/jobs.py).
    # `briefing_telegram_enabled` is read in one place only (core/briefing/jobs.py) so 1.13 can
    # fold it into the per-type notification switches.
    briefing_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    briefing_time: Mapped[time] = mapped_column(Time, server_default=text("'07:00'"), default=time(7, 0))
    briefing_telegram_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    last_briefing_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)

    # The user's own hours (1.20), local wall-clock in `timezone`. `work_days` is Monday=0.
    awake_start: Mapped[time] = mapped_column(Time, server_default=text("'07:00'"), default=time(7, 0))
    awake_end: Mapped[time] = mapped_column(Time, server_default=text("'22:00'"), default=time(22, 0))
    work_start: Mapped[time] = mapped_column(Time, server_default=text("'09:00'"), default=time(9, 0))
    work_end: Mapped[time] = mapped_column(Time, server_default=text("'17:00'"), default=time(17, 0))
    work_days: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger), server_default=text("'{0,1,2,3,4}'"), default_factory=lambda: [0, 1, 2, 3, 4]
    )

    # Free-Time Scouring settings (Feature 1.12), mirroring the briefing pair. `scouring_telegram_enabled`
    # is read in one place only (core/scouring/jobs.py) so 1.13 can fold it into the per-type switch.
    scouring_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    scouring_telegram_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    # Sessions started before this are refused (core/security.py).
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    # Other names the person goes by, comma-separated, so a "Hi Tola" is read as being for them.
    nicknames: Mapped[str] = mapped_column(String(100), default="", server_default="")
