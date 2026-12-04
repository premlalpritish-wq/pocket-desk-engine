"""Multi-agent research schemas and quantitative/catalyst agents."""

from .catalyst_agent import CatalystRegimeAgent
from .quant_signal_agent import QuantSignalAgent
from .schemas import (
    CatalystRegimeReport,
    CitationGroundingError,
    GroundedCitation,
    RegimeLabel,
    TradeProposal,
    verify_zero_hallucinated_numbers,
)

__all__ = [
    "CatalystRegimeAgent",
    "CatalystRegimeReport",
    "CitationGroundingError",
    "GroundedCitation",
    "QuantSignalAgent",
    "RegimeLabel",
    "TradeProposal",
    "verify_zero_hallucinated_numbers",
]
