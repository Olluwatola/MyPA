"""Model price table + cost computation (Feature 1.14).

Input and output are priced separately (industry standard). Cost is computed once, at write
time, and frozen onto the ledger row together with `PRICE_VERSION` — so a later rate change never
rewrites old money. Bump `PRICE_VERSION` whenever any rate below changes; only new rows then use
the new rate.

shortcut: prices live in code + redeploy. Promote to a DB price table only if prices ever need
editing without a deploy.

Rates read from the providers' pricing pages on 2026-12-28. OpenRouter calls are stored with the cost the
reply reports (usage.py), so their rows here are only the fallback. Unknown model -> cost 0 + a warning.

shortcut: base rates only. Haiku 5.5 costs more above 100k prompt tokens and Gemini Pro above 200k; our inputs
are capped far below that. Add tiers if the caps ever rise that high.
"""

from decimal import Decimal
from typing import NamedTuple

from ..logger import logging

logger = logging.getLogger(__name__)

PRICE_VERSION = "2026-12-28"  # bump whenever a rate below changes

_MTOK = Decimal(1_000_000)


class ModelPrice(NamedTuple):
    prompt_per_mtok: Decimal  # USD per 1M input tokens
    completion_per_mtok: Decimal  # USD per 1M output tokens


# Keys are the real model strings that come back on `result.model` (see config LlmTierSettings).
MODEL_PRICES: dict[str, ModelPrice] = {
    "claude-opus-5": ModelPrice(Decimal("5"), Decimal("25")),
    "claude-sonnet-5": ModelPrice(Decimal("2"), Decimal("10")),
    "claude-haiku-5-5": ModelPrice(Decimal("0.10"), Decimal("0.50")),
    "claude-haiku-4-5": ModelPrice(Decimal("1"), Decimal("5")),
    "gpt-5": ModelPrice(Decimal("1.25"), Decimal("10")),
    "gpt-5-mini": ModelPrice(Decimal("0.25"), Decimal("2")),
    "gpt-5-nano": ModelPrice(Decimal("0.05"), Decimal("0.40")),
    "gemini-3.1-pro-preview": ModelPrice(Decimal("2"), Decimal("12")),
    # Not on the pricing page on 2026-12-28; kept as it was.
    "gemini-3.5-flash": ModelPrice(Decimal("0.30"), Decimal("2.50")),
    "gemini-3.5-flash-lite": ModelPrice(Decimal("0.30"), Decimal("2.50")),
    # OpenRouter reports its own "vendor/model" ids; same rates as the vendor's direct price.
    "anthropic/claude-opus-5": ModelPrice(Decimal("5"), Decimal("25")),
    "anthropic/claude-haiku-5.5": ModelPrice(Decimal("0.10"), Decimal("0.50")),
    "google/gemma-4-26b-a4b-it:free": ModelPrice(Decimal(0), Decimal(0)),
    "openai/gpt-5-mini": ModelPrice(Decimal("0.25"), Decimal("2")),
    "openai/gpt-5-nano": ModelPrice(Decimal("0.05"), Decimal("0.40")),
    # Self-hosted Ollama models cost nothing to call; tokens are still recorded, cost 0.
    "llama3.1:70b": ModelPrice(Decimal(0), Decimal(0)),
    "llama3.1:8b": ModelPrice(Decimal(0), Decimal(0)),
}


def cost_for(model: str, prompt_tokens: int, completion_tokens: int) -> Decimal:
    """USD cost of one call. Unknown model -> 0 + a warning (a new model name must never break
    the user's call or the ledger — add it to MODEL_PRICES and bump PRICE_VERSION)."""
    price = MODEL_PRICES.get(model)
    if price is None:
        logger.warning("No price for model %s — recording cost 0; add it to MODEL_PRICES.", model)
        return Decimal(0)
    return (price.prompt_per_mtok * prompt_tokens + price.completion_per_mtok * completion_tokens) / _MTOK
