import itertools

import pytest

from app.workflow.state_machine import (TERMINAL, TRANSITIONS, InvalidTransition,
                                        State, check_transition)


def test_happy_path():
    path = ["DRAFT", "VALIDATED", "PENDING_APPROVAL", "APPROVED", "EXECUTING", "COMPLETED"]
    for a, b in zip(path, path[1:]):
        check_transition(State(a), State(b))


def test_cannot_skip_approval():
    with pytest.raises(InvalidTransition):
        check_transition(State.VALIDATED, State.APPROVED)
    with pytest.raises(InvalidTransition):
        check_transition(State.DRAFT, State.EXECUTING)


def test_terminal_states_have_no_exits():
    for s, t in itertools.product(TERMINAL, State):
        with pytest.raises(InvalidTransition):
            check_transition(s, t)


def test_failed_can_retry_but_not_complete_directly():
    check_transition(State.FAILED, State.EXECUTING)
    with pytest.raises(InvalidTransition):
        check_transition(State.FAILED, State.COMPLETED)


def test_python_table_matches_database_trigger():
    """Keep app and DB transition tables from drifting apart."""
    import re
    from pathlib import Path
    sql = (Path(__file__).parents[1] / "migrations" / "001_init.sql").read_text()
    body = sql.split("IF (OLD.state, NEW.state) IN (")[1].split(") THEN")[0]
    db_pairs = set(re.findall(r"\('([A-Z_]+)','([A-Z_]+)'\)", body))
    py_pairs = {(a.value, b.value) for a, bs in TRANSITIONS.items() for b in bs}
    assert db_pairs == py_pairs
