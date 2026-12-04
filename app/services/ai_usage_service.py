"""What AI calls cost, and whether this month's budget allows another one.

Each call is recorded in ``ai_usage_events`` with its token counts and its cost in
millionths of a dollar, priced by ``GEMINI_PRICES_PER_MILLION_TOKENS``. Writes and reads
use their own short session, so recording a call never joins or holds open the request's
transaction. A failure to record is logged, never raised: it must not fail the request.
"""

import uuid
from typing import Optional

from sqlalchemy import func, select

from app.constants.ai import (
    GEMINI_PRICES_PER_MILLION_TOKENS,
    MOST_EXPENSIVE_PRICE_PER_MILLION_TOKENS,
    AiFeature,
)
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.logger import get_logger
from app.core.time import local_tz, now_utc
from app.models.ai_usage_event_model import AiUsageEvent

logger = get_logger("ai")

MICROS_PER_DOLLAR = 1_000_000
TOKENS_PER_MILLION = 1_000_000


def calculate_cost_micros(model: str, input_tokens: int, output_tokens: int) -> int:
    """The price of one call in millionths of a US dollar."""
    input_price, output_price = GEMINI_PRICES_PER_MILLION_TOKENS.get(
        model, MOST_EXPENSIVE_PRICE_PER_MILLION_TOKENS
    )
    dollars = (input_tokens * input_price + output_tokens * output_price) / TOKENS_PER_MILLION
    return round(dollars * MICROS_PER_DOLLAR)


async def record_usage(
    *,
    feature: AiFeature,
    model: str,
    user_id: Optional[uuid.UUID],
    input_tokens: int,
    output_tokens: int,
    latency_ms: int,
    outcome: str,
) -> None:
    try:
        async with AsyncSessionLocal() as session:
            session.add(
                AiUsageEvent(
                    feature=feature,
                    model=model,
                    user_id=user_id,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cost_micros=calculate_cost_micros(model, input_tokens, output_tokens),
                    latency_ms=latency_ms,
                    outcome=outcome,
                )
            )
            await session.commit()
    except Exception as error:
        logger.warning("Could not record AI usage for %s: %s", feature, type(error).__name__)


async def spent_this_month_micros() -> int:
    """What AI calls have cost since the first of this month, local time."""
    month_start = (
        now_utc().astimezone(local_tz()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    )
    async with AsyncSessionLocal() as session:
        spent = await session.scalar(
            select(func.coalesce(func.sum(AiUsageEvent.cost_micros), 0)).where(
                AiUsageEvent.created_at >= month_start
            )
        )
    return int(spent or 0)


async def is_monthly_budget_spent() -> bool:
    try:
        spent = await spent_this_month_micros()
    except Exception as error:
        # Without the ledger the budget cannot be checked; failing closed would turn every
        # database hiccup into "AI unavailable", so the call goes ahead and is logged.
        logger.warning("Could not read AI spending: %s", type(error).__name__)
        return False
    return spent >= settings.AI_MONTHLY_BUDGET_USD * MICROS_PER_DOLLAR
