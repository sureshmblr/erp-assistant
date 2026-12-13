"""Smart model routing: a quick, cheap classification picks the model for each question.

simple   -> one direct lookup or count, a fixed report, a greeting      (default: Haiku, low effort)
standard -> a few queries, filtering, grouping, short comparisons      (default: Sonnet, medium effort)
complex  -> multi-entity analysis, reconciliation, trends, root cause  (default: Opus, high effort)

Everything is configurable in .env; if the classifier fails, the question goes to 'standard'.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("router")

TIERS = ("simple", "standard", "complex")

ROUTER_PROMPT = """You route questions for an ERP assistant to the cheapest model that can answer them well.
Classify the user's latest question into exactly one tier:

simple: a greeting or help question; one direct lookup, list or count from one record type with obvious
  filters (e.g. "open quotations for Acme", "stock of item X"); or running a named fixed report.
standard: needs a few queries, grouping or totals, a short comparison, joining two record types, or
  reading an uploaded file; most everyday business questions.
complex: multi-step analysis across several record types, reconciliations, margin or allocation logic,
  trends with explanations, "why" questions, or anything where a careful plan is needed.

Reply with one word only: simple, standard or complex."""


@dataclass
class Route:
    tier: str
    model: str
    effort: str
    reason: str = ""


def _env(name: str, default: str) -> str:
    return (os.getenv(name) or default).strip()


class ModelRouter:
    def __init__(self, client: Any, default_model: str, default_effort: str):
        self.client = client
        self.enabled = _env("ROUTER_ENABLED", "true").lower() in ("1", "true", "yes", "on")
        self.router_model = _env("ROUTER_MODEL", "claude-haiku-5-5")
        self.models = {
            "simple": _env("MODEL_SIMPLE", "claude-haiku-5-5"),
            "standard": _env("MODEL_STANDARD", default_model),
            "complex": _env("MODEL_COMPLEX", "claude-opus-5-5"),
        }
        self.efforts = {
            "simple": _env("EFFORT_SIMPLE", "low"),
            "standard": _env("EFFORT_STANDARD", default_effort),
            "complex": _env("EFFORT_COMPLEX", "high"),
        }
        # Highest tier allowed (e.g. "standard" to never use Opus).
        max_tier = _env("ROUTER_MAX_TIER", "complex")
        self.max_index = TIERS.index(max_tier) if max_tier in TIERS else 2
        self.default_model, self.default_effort = default_model, default_effort

    def _route(self, tier: str, reason: str) -> Route:
        tier = TIERS[min(TIERS.index(tier), self.max_index)]
        return Route(tier, self.models[tier], self.efforts[tier], reason)

    async def choose(self, question: str, previous_question: str | None = None) -> Route:
        if not self.enabled:
            return Route("standard", self.default_model, self.default_effort, "router disabled")
        context = f"Previous question (for context): {previous_question[:500]}\n" if previous_question else ""
        try:
            resp = await self.client.messages.create(
                model=self.router_model,
                max_tokens=1024,
                system=ROUTER_PROMPT,
                messages=[{"role": "user", "content": f"{context}Latest question: {question[:2000]}"}],
                output_config={"effort": "low"},
            )
            text = "".join(getattr(b, "text", "") for b in resp.content
                           if getattr(b, "type", "") == "text").strip().lower()
            tier = next((t for t in TIERS if t in text), None)
            if tier is None:
                return self._route("standard", f"unclear classifier reply: {text[:40]!r}")
            return self._route(tier, "classified")
        except Exception as e:  # noqa: BLE001 - routing must never break the chat
            log.warning("router failed (%s); using standard tier", e.__class__.__name__)
            return self._route("standard", "router error")


def supports_server_fallbacks(model: str) -> bool:
    """Server-side refusal fallbacks exist for the Opus/Sonnet 5.5-era models, not for Haiku."""
    return not model.startswith("claude-haiku")
