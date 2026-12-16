"""What an error means for an agent: the kind that says what to do about it."""

import pytest

from akko_mcp_atlas.atlas.errors import (
    AtlasAnswerTooLarge,
    AtlasBadRequest,
    AtlasError,
    AtlasNotFound,
    AtlasRefused,
    AtlasUnavailable,
)
from akko_mcp_atlas.audit import CallTimeout, error_code
from akko_mcp_atlas.errors import MAX_ERROR_CHARS, explain_error


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (CallTimeout("the call ran out of its time budget"), "time_budget"),
        (TimeoutError("late"), "time_budget"),
        (AtlasRefused("refused"), "permission"),
        (PermissionError("no verified caller"), "permission"),
        (AtlasNotFound("no such entity", "ATLAS-404-00-005"), "not_found"),
        (AtlasAnswerTooLarge("too large"), "too_large"),
        (AtlasUnavailable("no address answered"), "unavailable"),
        (ConnectionResetError("reset"), "unavailable"),
        (AtlasBadRequest("bad query", "ATLAS-400-00-014"), "invalid_argument"),
        (ValueError("guid must be an Atlas GUID"), "invalid_argument"),
        (AtlasError("other"), "other"),
    ],
)
def test_each_error_has_the_kind_an_agent_acts_on(exc, kind):
    assert explain_error(exc) == {"error": str(exc), "kind": kind}


def test_an_error_without_a_message_is_named_by_its_class():
    assert explain_error(ValueError())["error"] == "ValueError"


def test_an_unforeseen_failure_names_its_type_never_its_text():
    """Its text may hold an address, a path or a token's piece: only the type is said."""
    out = explain_error(RuntimeError("https://idp.internal/token refused s3cret"))
    assert out == {"error": "the call failed (RuntimeError)", "kind": "other"}


def test_a_long_message_is_cut_and_says_so():
    out = explain_error(ValueError("x" * (MAX_ERROR_CHARS + 10)))
    assert out["error"] == "x" * MAX_ERROR_CHARS + "... (message cut)"


def test_the_audit_keeps_atlas_code_else_the_class():
    assert error_code(AtlasNotFound("gone", "ATLAS-404-00-005")) == "ATLAS-404-00-005"
    assert error_code(AtlasNotFound("gone")) == "AtlasNotFound"
    assert error_code(ValueError("x")) == "ValueError"


def test_the_errors_are_the_builtin_kinds_too():
    """A caller that catches the built-in classes catches Atlas's."""
    assert isinstance(AtlasRefused("x"), PermissionError)
    assert isinstance(AtlasNotFound("x"), LookupError)
    assert isinstance(AtlasBadRequest("x"), ValueError)
    assert AtlasError("x").atlas_code == ""
