"""Explicit workflow transitions. Mirrors the DB trigger in 001_init.sql
(defense in depth: the app rejects early, the database rejects always)."""
from __future__ import annotations

from enum import Enum


class State(str, Enum):
    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TRANSITIONS: dict[State, frozenset[State]] = {
    State.DRAFT: frozenset({State.VALIDATED, State.CANCELLED}),
    State.VALIDATED: frozenset({State.PENDING_APPROVAL, State.CANCELLED}),
    State.PENDING_APPROVAL: frozenset({State.APPROVED, State.REJECTED, State.CANCELLED}),
    State.APPROVED: frozenset({State.EXECUTING, State.CANCELLED}),
    State.EXECUTING: frozenset({State.COMPLETED, State.FAILED}),
    State.FAILED: frozenset({State.EXECUTING}),  # retry
    State.COMPLETED: frozenset(),
    State.REJECTED: frozenset(),
    State.CANCELLED: frozenset(),
}

TERMINAL = {s for s, nxt in TRANSITIONS.items() if not nxt}


class InvalidTransition(Exception):
    pass


def check_transition(current: State, target: State) -> None:
    if target not in TRANSITIONS[current]:
        raise InvalidTransition(f"{current.value} -> {target.value} is not allowed")


# Sensitive operations: who may trigger which transition.
REQUIRED_ROLE: dict[State, str] = {
    State.APPROVED: "approver",
    State.REJECTED: "approver",
}
