"""The desktop launcher starts OmniRoute only when Ultron is configured to use it."""

from __future__ import annotations

import pytest

ultron_desktop = pytest.importorskip("ultron.ultron_desktop")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (None, True),
        ("http://127.0.0.1:20128", True),
        ("http://localhost:20128/", True),
        ("http://127.0.0.1:4000", False),
        ("http://router.example:20128", False),
        ("https://api.example.com/201280", False),
    ],
)
def test_uses_local_omniroute(monkeypatch, url, expected):
    if url is None:
        monkeypatch.delenv("OMNIROUTE_URL", raising=False)
    else:
        monkeypatch.setenv("OMNIROUTE_URL", url)
    assert ultron_desktop._uses_local_omniroute() is expected
