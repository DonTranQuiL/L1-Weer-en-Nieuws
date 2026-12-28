"""HACS review fixes: executor offloading and the stored last-update time."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components import l1_weer
from custom_components.l1_weer import _clear_debug_file
from custom_components.l1_weer.const import DEBUG_FILE_NAME, DOMAIN
from custom_components.l1_weer.coordinator import (
    L1WeerCoordinator,
    _parse_news,
    _parse_weather,
)
from custom_components.l1_weer.parser import L1WeerParser
from custom_components.l1_weer.sensor import L1UpdateDiagnostic


class _FakeResponse:
    def __init__(self, text: str, status: int = 200) -> None:
        self._text = text
        self.status = status

    async def text(self) -> str:
        return self._text

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _FakeSession:
    """aiohttp.ClientSession stand-in returning the saved fixture pages."""

    def __init__(self, pages: dict[str, _FakeResponse], *args, **kwargs) -> None:
        self._pages = pages

    def get(self, url: str, timeout=None):
        if "nieuws?" in url:
            return self._pages["nieuws"]
        return self._pages["weer"]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _spy_executor(hass: HomeAssistant, calls: list):
    original = hass.async_add_executor_job

    async def spy(func, *args):
        calls.append(func)
        return await original(func, *args)

    return patch.object(hass, "async_add_executor_job", side_effect=spy)


async def _run_update(hass, weer_html, nieuws_html, *, debug_mode, calls, last=None):
    coordinator = L1WeerCoordinator(hass, debug_mode=debug_mode)
    if last is not None:
        coordinator._last_data = last
    pages = {"weer": _FakeResponse(weer_html), "nieuws": _FakeResponse(nieuws_html)}
    with (
        patch("custom_components.l1_weer.coordinator.asyncio.sleep", new=AsyncMock()),
        patch(
            "custom_components.l1_weer.coordinator.aiohttp.ClientSession",
            side_effect=lambda *a, **k: _FakeSession(pages, *a, **k),
        ),
        _spy_executor(hass, calls),
    ):
        return coordinator, await coordinator._async_update_data()


async def test_parsing_and_debug_writes_run_in_executor(
    hass: HomeAssistant, weer_html: str, nieuws_html: str, tmp_path
) -> None:
    hass.config.config_dir = str(tmp_path)
    debug_file = os.path.join(os.path.dirname(l1_weer.__file__), DEBUG_FILE_NAME)
    calls: list = []
    try:
        coordinator, data = await _run_update(
            hass, weer_html, nieuws_html, debug_mode=True, calls=calls
        )
        assert data["current"]["temperature"] == "7"
        assert len(data["nieuws"]) == 5
        assert "laatste_scrape_tijd" in data
        # BeautifulSoup parsing ran in the executor
        assert _parse_weather in calls
        assert _parse_news in calls
        # Debug file writes ran in the executor
        assert coordinator._save_debug_output in calls
        assert os.path.exists(debug_file)
    finally:
        if os.path.exists(debug_file):
            os.remove(debug_file)


async def test_missing_forecast_snapshot_runs_in_executor(
    hass: HomeAssistant, tmp_path
) -> None:
    hass.config.config_dir = str(tmp_path)
    calls: list = []
    coordinator, _ = await _run_update(
        hass,
        "<html><body>nothing</body></html>",
        "<html></html>",
        debug_mode=True,
        calls=calls,
    )
    assert coordinator._save_snapshot in calls
    assert (tmp_path / "l1_weer_debug_missing_forecast.html").exists()
    debug_file = os.path.join(os.path.dirname(l1_weer.__file__), DEBUG_FILE_NAME)
    if os.path.exists(debug_file):
        os.remove(debug_file)


async def test_no_debug_writes_when_debug_off(
    hass: HomeAssistant, weer_html: str, nieuws_html: str
) -> None:
    calls: list = []
    coordinator, _ = await _run_update(
        hass, weer_html, nieuws_html, debug_mode=False, calls=calls
    )
    assert coordinator._save_debug_output not in calls
    assert coordinator._save_snapshot not in calls
    assert _parse_weather in calls


async def test_failed_scrape_keeps_last_scrape_time(
    hass: HomeAssistant, weer_html: str
) -> None:
    old = (datetime.now() - timedelta(hours=3)).replace(microsecond=0)
    last = L1WeerParser(weer_html).extract_data()
    last["laatste_scrape_tijd"] = old.isoformat()
    coordinator = L1WeerCoordinator(hass, initial_data=last)

    class _Boom:
        def __init__(self, *a, **k):
            raise OSError("network down")

    with (
        patch("custom_components.l1_weer.coordinator.asyncio.sleep", new=AsyncMock()),
        patch("custom_components.l1_weer.coordinator.aiohttp.ClientSession", _Boom),
    ):
        data = await coordinator._async_update_data()

    assert data is last
    assert data["laatste_scrape_tijd"] == old.isoformat()
    sensor = L1UpdateDiagnostic(SimpleNamespace(data=data, _last_data=data))
    assert sensor.native_value == old.strftime("%Y-%m-%d %H:%M:%S")


def test_last_update_sensor_returns_stored_time() -> None:
    stored = "2026-11-11T14:05:09.123456"
    sensor = L1UpdateDiagnostic(
        SimpleNamespace(data={"laatste_scrape_tijd": stored}, _last_data={})
    )
    with patch("custom_components.l1_weer.sensor.datetime") as fake_dt:
        fake_dt.now.return_value = datetime(2030, 1, 1, 0, 0, 0)
        fake_dt.fromisoformat.side_effect = datetime.fromisoformat
        assert sensor.native_value == "2026-11-11 14:05:09"
        fake_dt.now.assert_not_called()


def test_last_update_sensor_without_data_or_timestamp() -> None:
    assert (
        L1UpdateDiagnostic(SimpleNamespace(data=None, _last_data={})).native_value
        == "Uit Cache (Wacht op timer)"
    )
    # Old cache without a stored timestamp must not invent "now"
    assert (
        L1UpdateDiagnostic(
            SimpleNamespace(data={"current": {"temperature": "7"}}, _last_data={})
        ).native_value
        == "Uit Cache (Wacht op timer)"
    )


def test_clear_debug_file_helper(tmp_path) -> None:
    target = tmp_path / DEBUG_FILE_NAME
    target.write_text("x", "utf-8")
    _clear_debug_file(str(target))
    assert not target.exists()
    _clear_debug_file(str(target))  # missing file is fine


async def test_clear_debug_file_service_runs_in_executor(
    hass: HomeAssistant, weer_html: str
) -> None:
    data = L1WeerParser(weer_html).extract_data()
    entry = MockConfigEntry(domain=DOMAIN, data={"enable_news": False})
    entry.add_to_hass(hass)
    with patch(
        "custom_components.l1_weer.coordinator.L1WeerCoordinator._async_update_data",
        return_value=data,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    calls: list = []
    with _spy_executor(hass, calls):
        await hass.services.async_call(DOMAIN, "clear_debug_file", blocking=True)
    assert _clear_debug_file in calls
    assert er.async_get(hass) is not None


@pytest.mark.parametrize("bad", ["not-a-date"])
def test_last_update_sensor_unparsable_value(bad: str) -> None:
    sensor = L1UpdateDiagnostic(
        SimpleNamespace(data={"laatste_scrape_tijd": bad}, _last_data={})
    )
    assert sensor.native_value == bad
