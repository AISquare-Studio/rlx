"""A made-up week for the share card's tests: figures that agree with each other, no real names."""

from __future__ import annotations

from datetime import datetime, timedelta

from aisquare.services.share.highlight import Before, Done, Highlight, Hour
from tests.usage_stats_support import IST

MONDAY = datetime(2026, 12, 7, tzinfo=IST)


def hours() -> tuple[tuple[Hour, ...], ...]:
    """Agents 09:00 to 23:00 on weekdays and overnight from Tuesday; you at 09:00 and 13:00."""
    return tuple(
        tuple(
            Hour(
                1.2 if (day < 5 and (hour >= 9 or (day and hour < 4))) else 0.0,
                day < 5 and hour in (9, 13),
            )
            for hour in range(24)
        )
        for day in range(7)
    )


def week(**changed: object) -> Highlight:
    """96 agent-hours over 123 prompts: 47 minutes each."""
    fields: dict[str, object] = {
        "period": "week",
        "since": MONDAY,
        "until": MONDAY + timedelta(days=7),
        "agent_hours": 96.4,
        "prompts": 123,
        "minutes_per_prompt": 47.0,
        "tasks_done": 23,
        "prs_merged": 14,
        "sessions": 31,
        "side_by_side": 6,
        "night_hours": 22.5,
        "hands_off": timedelta(hours=7, minutes=20),
        "hours": hours(),
        "projects": ("atlas-api", "harbor-web"),
        "unattended_hours": 71.2,
        "busiest_day": ("Thursday", 20.4),
        "before": Before(78.2, 18, 11),
        "notes": ("Your agents' biggest week on record.",),
        "done": (
            Done("atlas-api", ("Rate-limit the public API", "Sign in with a passkey"), 9),
            Done("harbor-web", ("Undo for a deleted filter",), 5),
        ),
        "roles": (("coder", 9), ("tester", 4)),
    }
    return Highlight(**{**fields, **changed})  # type: ignore[arg-type]
