"""The server's own account held after Atlas refused it: no wrong password is sent again
and again until a directory locks the account."""

import logging

from akko_mcp_atlas.atlas.account import FIRST_HOLD_SECONDS, MOST_HOLD_SECONDS, AccountGuard


class Clock:
    """A monotonic clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _guard(stamp="s1", trial=30.0):
    clock, heard, current = Clock(), [], [stamp]
    guard = AccountGuard(lambda: current[0], trial_seconds=trial, clock=clock, observe=heard.append)
    return guard, clock, heard, current


def test_nothing_is_held_before_a_refusal():
    guard, _, heard, _ = _guard()
    assert guard.held() == 0.0
    guard.accepted()
    assert heard == []


def test_each_refusal_in_a_row_holds_twice_as_long_up_to_fifteen_minutes(caplog):
    guard, clock, heard, _ = _guard()
    holds = []
    with caplog.at_level(logging.ERROR, logger="akko_mcp_atlas.atlas.account"):
        for _ in range(7):
            guard.refused(401)
            holds.append(guard.held())
            clock.now += holds[-1]  # the hold ends
            assert guard.held() == 0.0  # one request goes to try the account
    assert holds == [60.0, 120.0, 240.0, 480.0, 900.0, 900.0, 900.0]
    assert (FIRST_HOLD_SECONDS, MOST_HOLD_SECONDS) == (60.0, 900.0)
    assert heard == [1.0] * 7
    message = caplog.records[0].getMessage()
    assert "refused the server's account (401)" in message and "ATLAS_USER" in message
    assert "60 s" in message


def test_when_a_hold_ends_one_request_tries_the_account_and_the_others_wait():
    guard, clock, _, _ = _guard(trial=30.0)
    guard.refused(401)
    clock.now += 60.0
    assert guard.held() == 0.0  # the trial
    assert guard.held() == 30.0  # the others wait for its answer
    clock.now += 30.0
    assert guard.held() == 0.0  # a trial that got no answer: another goes


def test_a_refusal_of_a_request_sent_before_the_hold_changes_nothing():
    guard, clock, heard, _ = _guard()
    guard.refused(401)
    clock.now += 10.0
    guard.refused(401)  # sent with the first one, answered after it
    assert guard.held() == 50.0 and heard == [1.0]


def test_an_answer_served_releases_the_account(caplog):
    guard, clock, heard, _ = _guard()
    guard.refused(401)
    clock.now += 60.0
    assert guard.held() == 0.0
    with caplog.at_level(logging.WARNING, logger="akko_mcp_atlas.atlas.account"):
        guard.accepted()
    assert guard.held() == 0.0 and heard == [1.0, 0.0]
    assert "accepts the server's account again" in caplog.text
    guard.refused(401)  # a new fault starts again at the first hold
    assert guard.held() == 60.0


def test_a_rotated_secret_is_tried_at_once(caplog):
    guard, _, heard, current = _guard()
    guard.refused(401)
    assert guard.held() == 60.0
    current[0] = "s2"
    with caplog.at_level(logging.WARNING, logger="akko_mcp_atlas.atlas.account"):
        assert guard.held() == 0.0
    assert heard == [1.0, 0.0] and "secret file changed" in caplog.text


def test_the_default_guard_reads_no_file_and_hears_nobody():
    guard = AccountGuard()
    guard.refused(401)
    # (now + 60) - now may round a hair above 60 when the clock did not move (Windows ticks
    # every ~15 ms): the bound allows for it.
    assert 0 < guard.held() <= FIRST_HOLD_SECONDS + 1e-6
