"""Deterministic state-machine transition guards for research cycles and order lifecycles."""

from __future__ import annotations

from enum import StrEnum


class InvalidStateTransitionError(ValueError):
    """Raised whenever an agent or broker attempts an illegal state transition."""


class CyclePhase(StrEnum):
    """Deterministic research-to-execution state machine phases."""

    IDLE = "IDLE"
    INGESTED = "INGESTED"
    CATALYST_ANALYZED = "CATALYST_ANALYZED"
    SIGNAL_PROPOSED = "SIGNAL_PROPOSED"
    NO_SIGNAL_SKIP = "NO_SIGNAL_SKIP"
    RISK_EVALUATED = "RISK_EVALUATED"
    ORDER_ROUTED = "ORDER_ROUTED"
    SETTLED = "SETTLED"
    HALTED_CIRCUIT_BREAKER = "HALTED_CIRCUIT_BREAKER"


class OrderState(StrEnum):
    """Deterministic order lifecycle states."""

    PROPOSED = "PROPOSED"
    RISK_APPROVED = "RISK_APPROVED"
    RISK_REJECTED = "RISK_REJECTED"
    ROUTED = "ROUTED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    CLOSED = "CLOSED"


ALLOWED_CYCLE_TRANSITIONS: dict[CyclePhase, set[CyclePhase]] = {
    CyclePhase.IDLE: {CyclePhase.INGESTED, CyclePhase.HALTED_CIRCUIT_BREAKER},
    CyclePhase.INGESTED: {CyclePhase.CATALYST_ANALYZED, CyclePhase.HALTED_CIRCUIT_BREAKER},
    CyclePhase.CATALYST_ANALYZED: {
        CyclePhase.SIGNAL_PROPOSED,
        CyclePhase.NO_SIGNAL_SKIP,
        CyclePhase.HALTED_CIRCUIT_BREAKER,
    },
    CyclePhase.SIGNAL_PROPOSED: {CyclePhase.RISK_EVALUATED, CyclePhase.HALTED_CIRCUIT_BREAKER},
    CyclePhase.RISK_EVALUATED: {
        CyclePhase.ORDER_ROUTED,
        CyclePhase.SETTLED,
        CyclePhase.HALTED_CIRCUIT_BREAKER,
    },
    CyclePhase.ORDER_ROUTED: {CyclePhase.SETTLED, CyclePhase.HALTED_CIRCUIT_BREAKER},
    CyclePhase.NO_SIGNAL_SKIP: {CyclePhase.IDLE, CyclePhase.CATALYST_ANALYZED},
    CyclePhase.SETTLED: {CyclePhase.IDLE, CyclePhase.CATALYST_ANALYZED},
    CyclePhase.HALTED_CIRCUIT_BREAKER: {CyclePhase.IDLE},
}

ALLOWED_ORDER_TRANSITIONS: dict[OrderState, set[OrderState]] = {
    OrderState.PROPOSED: {OrderState.RISK_APPROVED, OrderState.RISK_REJECTED},
    OrderState.RISK_APPROVED: {OrderState.ROUTED, OrderState.CANCELLED},
    OrderState.ROUTED: {OrderState.FILLED, OrderState.CANCELLED},
    OrderState.FILLED: {OrderState.CLOSED},
    OrderState.RISK_REJECTED: set(),
    OrderState.CANCELLED: set(),
    OrderState.CLOSED: set(),
}


def transition_cycle(current: CyclePhase, target: CyclePhase) -> CyclePhase:
    """Validate and advance a cycle phase transition."""
    allowed = ALLOWED_CYCLE_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"Illegal cycle transition: {current.value} -> {target.value}"
        )
    return target


def transition_order(current: OrderState, target: OrderState) -> OrderState:
    """Validate and advance an order lifecycle state transition."""
    allowed = ALLOWED_ORDER_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"Illegal order transition: {current.value} -> {target.value}"
        )
    return target
