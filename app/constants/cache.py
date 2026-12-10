"""How long cached reads may be stale. Nothing is invalidated on write; a value expires."""

WARD_HEALTH_CACHE_SECONDS = 60
PUBLIC_LEADERBOARD_CACHE_SECONDS = 60

# A written AI summary is reused this long; the numbers beside it are always fresh.
AI_NARRATIVE_CACHE_SECONDS = 15 * 60
