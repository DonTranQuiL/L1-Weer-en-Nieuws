"""Numeric wind force attributes for automations."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.l1_weer.sensor import L1WeatherSensor, _windkracht_range


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2/3", (2, 3)),
        ("4", (4, 4)),
        ("5-6", (5, 6)),
        (0, (0, 0)),
        ("0", (0, 0)),
        (" 2 / 3 ", (2, 3)),
        ("5 - 6 W", (5, 6)),
        ("1/2 NNO", (1, 2)),
        ("3/2", (2, 3)),
        ("", (None, None)),
        ("   ", (None, None)),
        (None, (None, None)),
        ("unknown", (None, None)),
        ("Onbekend", (None, None)),
        ("unavailable", (None, None)),
        ("-", (None, None)),
        ("2/", (None, None)),
        ("2/3/4", (None, None)),
        ("-2", (None, None)),
        (True, (None, None)),
    ],
)
def test_windkracht_range(value, expected) -> None:
    result = _windkracht_range(value)
    assert result == expected
    for number in result:
        assert number is None or type(number) is int


def test_numeric_wind_attributes_keep_existing_values() -> None:
    winds = ["2/3 ZZO", "4 N", "5-6 W", "", "unknown", "5 - 6 W"]
    data = {
        "current": {"temperature": "7", "wind": "2/3 ZZO"},
        "forecast": [{"day": str(i), "wind": wind} for i, wind in enumerate(winds)]
        + [{"day": "missing"}],
    }
    weather = L1WeatherSensor(SimpleNamespace(data=data, _last_data=data))
    attrs = weather.extra_state_attributes

    assert weather.native_value == "7"
    assert attrs["Wind"] == "2/3 ZZO"
    assert [attrs[f"dag_{i}_windkracht"] for i in (1, 2, 3, 5, 6)] == [
        "2/3",
        "4",
        "5-6",
        "unknown",
        "5",
    ]
    assert "dag_4_windkracht" not in attrs
    expected = [(2, 3), (4, 4), (5, 6), (None, None), (None, None), (5, 6)]
    for i, (low, high) in enumerate(expected, start=1):
        assert attrs[f"dag_{i}_windkracht_min"] == low
        assert attrs[f"dag_{i}_windkracht_max"] == high
        assert attrs["forecast"][i - 1]["wind"] == winds[i - 1]
    assert "dag_7_windkracht_min" not in attrs
    assert "dag_7_windkracht_max" not in attrs
