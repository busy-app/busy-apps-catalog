"""Tests of the permission gate of the manual bar workflow."""

from unittest.mock import Mock

import pytest

from tools.authorize import authorize


def gateway(permission: str) -> Mock:
    """A gateway answering with one permission."""
    mock = Mock()
    mock.collaborator_permission.return_value = permission
    return mock


@pytest.mark.parametrize("permission", ["admin", "maintain", "write"])
@pytest.mark.parametrize("number", ["1", "42", "12345"])
def test_writers_allowed(permission, number):
    assert authorize(gateway(permission), "alice", number, "The bar check") is None


@pytest.mark.parametrize("permission", ["read", "triage", "none", ""])
def test_others_refused(permission):
    reason = authorize(gateway(permission), "bob", "7", "The bar check")
    assert isinstance(reason, str)
    assert "The bar check can only be started by people with write access" in reason


@pytest.mark.parametrize(
    "value",
    [
        "",
        "0",
        "012",
        "abc",
        "-1",
        "1.5",
        "7 ",
        " 7",
        "7\n8",
        "#7",
        "https://x/pull/7",
        "١٢",
    ],
)
def test_bad_number_refused(value):
    assert isinstance(authorize(gateway("admin"), "alice", value, "The bar check"), str)
