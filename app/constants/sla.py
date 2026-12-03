"""How long an issue may wait, by priority, before it breaches its SLA.

The one definition: the escalation job, the SLA dashboard and the single-issue SLA
view all read this. Escalation tiers are multiples of it (1x ward admin, 2x
taluka admin, 3x district admin and the super-admin).
"""

SLA_HOURS_BY_PRIORITY: dict[str, int] = {
    "urgent": 24,
    "high": 48,
    "medium": 72,
    "low": 168,
}

# For an issue whose priority is missing or not one of the above.
DEFAULT_SLA_HOURS = 72
