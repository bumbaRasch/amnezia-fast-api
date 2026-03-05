"""Unit tests — Pydantic schema validation (name regex)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas import ClientIssueRequest


def test_name_rejects_path_traversal():
    for bad in [
        "../etc/passwd",
        "foo/bar",
        "a b",
        "-startswithdash",
        ".hidden",
        "a;cmd",
    ]:
        with pytest.raises(ValidationError):
            ClientIssueRequest(name=bad)


def test_name_accepts_valid():
    for good in ["alice", "user-01", "device_2", "john.doe", "A123"]:
        req = ClientIssueRequest(name=good)
        assert req.name == good
