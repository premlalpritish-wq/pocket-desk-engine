"""Structured Pydantic schemas and zero-hallucination numeric grounding checks."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CitationGroundingError(ValueError):
    """Raised when an agent narrative cites a numeric value absent from grounded sources."""


class RegimeLabel(StrEnum):
    """Deterministic market volatility and volume regime classifications."""

    VOL_EXPANSION = "VOL_EXPANSION"
    TREND_BREAKOUT = "TREND_BREAKOUT"
    MEAN_REVERTING = "MEAN_REVERTING"
    QUIET_NORMAL = "QUIET_NORMAL"


class GroundedCitation(BaseModel):
    """Strict source-backed numeric or filing fact cited by the Catalyst & Regime Agent."""

    model_config = ConfigDict(frozen=True)

    citation_id: str
    source_type: Literal["market_bar", "volatility_snapshot", "sec_filing"]
    metric_name: str
    value: float | None = None
    unit: str = ""
    reference: str
    url: str = ""


class CatalystRegimeReport(BaseModel):
    """Output of the Catalyst & Regime Agent with verified numeric citations."""

    model_config = ConfigDict(frozen=True)

    ticker: str
    regime: RegimeLabel
    volume_anomaly: bool
    volume_zscore: float
    realized_vol: float
    implied_vol: float
    iv_rv_spread: float
    latest_close: float
    rolling_vwap: float
    summary_text: str
    citations: list[GroundedCitation] = Field(min_length=1)
    prompt_payload: dict[str, object]


class TradeProposal(BaseModel):
    """Structured trade proposal produced by the Quantitative Signal Agent."""

    model_config = ConfigDict(frozen=True)

    ticker: str
    side: Literal["BUY", "SELL", "HOLD"]
    strategy: Literal["ZSCORE_MEAN_REVERSION", "MOMENTUM_BREAKOUT", "IV_RV_DISPERSION", "NONE"]
    entry_price: float = Field(gt=0.0)
    stop_loss: float = Field(gt=0.0)
    take_profit: float = Field(gt=0.0)
    confidence: float = Field(ge=0.0, le=1.0)
    win_prob_est: float = Field(ge=0.0, le=1.0)
    reward_risk_ratio: float = Field(ge=0.0)
    price_zscore: float
    iv_rv_spread: float
    rationale: str

    @model_validator(mode="after")
    def validate_bracket_geometry(self) -> TradeProposal:
        if self.side == "BUY":
            if not (self.stop_loss < self.entry_price < self.take_profit):
                raise ValueError("BUY proposal requires stop_loss < entry_price < take_profit")
        elif self.side == "SELL":
            if not (self.take_profit < self.entry_price < self.stop_loss):
                raise ValueError("SELL proposal requires take_profit < entry_price < stop_loss")
        return self


_SEC_FORM_STRIP_RE = re.compile(
    r"\b(?:Form\s+(?:8-K|10-Q|10-K|4)|8-K|10-Q|10-K|Items?\s+[0-9]+(?:\.[0-9]+)?(?:,[0-9]+(?:\.[0-9]+)?)*|\d{4}-\d{2}-\d{2}|CIK\d+)\b",
    re.IGNORECASE,
)
_NUMBER_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?")


def verify_zero_hallucinated_numbers(
    summary_text: str,
    citations: list[GroundedCitation],
    *,
    tolerance: float = 0.05,
) -> None:
    """Verify every numeric token in summary_text matches an explicit citation value."""
    scrubbed = _SEC_FORM_STRIP_RE.sub(" ", summary_text)
    allowed_values: list[float] = []
    for cit in citations:
        if cit.value is not None:
            allowed_values.append(float(cit.value))
            if cit.unit in {"ratio", "vol"}:
                allowed_values.append(float(cit.value) * 100.0)
        # Extract any numbers inside reference IDs (e.g. accession numbers)
        for ref_tok in _NUMBER_TOKEN_RE.findall(cit.reference):
            try:
                allowed_values.append(float(ref_tok.rstrip("%")))
            except ValueError:
                pass

    for raw_tok in _NUMBER_TOKEN_RE.findall(scrubbed):
        num = float(raw_tok.rstrip("%"))
        matched = any(
            abs(num - allowed) <= max(tolerance, abs(allowed) * 0.015) for allowed in allowed_values
        )
        if not matched:
            raise CitationGroundingError(
                f"Ungrounded numeric token {raw_tok!r} in summary: {summary_text!r}"
            )
