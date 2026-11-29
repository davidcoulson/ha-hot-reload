"""reload_code runs the code on disk, and the Marketplace's restart repair goes once it does."""

from __future__ import annotations

import sys

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir

from custom_components.hot_reload_example.const import DOMAIN

SENSOR = "sensor.hot_reload_example"
CONST = 'DOMAIN = "hot_reload_example"\nMESSAGE = "{}"\n'


async def reload(hass) -> None:
    await hass.services.async_call(DOMAIN, "reload_code", {}, blocking=True)
    await hass.async_block_till_done()


def hot_reload():
    return sys.modules["custom_components.hot_reload_example.hot_reload"]


def restart_repair(hass, version: str, issue_domain: str = DOMAIN) -> str:
    issue_id = f"restart_required_123_tags/{version}"
    ir.async_create_issue(
        hass,
        "marketplace",
        issue_id,
        is_fixable=True,
        issue_domain=issue_domain,
        severity=ir.IssueSeverity.WARNING,
        translation_key="restart_required",
    )
    return issue_id


def repairs(hass) -> set[str]:
    return {i for (d, i) in ir.async_get(hass).issues if d == "marketplace"}


async def test_reload_code_runs_the_new_code(hass, entry, code) -> None:
    assert hass.states.get(SENSOR).state == "Hello from the first version"
    old = sys.modules["custom_components.hot_reload_example"]

    code("const.py", CONST.format("Hello from the second, edited version"))
    await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR).state == "Hello from the second, edited version"
    assert sys.modules["custom_components.hot_reload_example"] is not old


FIRST = "Hello from the first version"


async def test_a_syntax_error_unloads_nothing(hass, entry, code) -> None:
    old = sys.modules["custom_components.hot_reload_example"]
    code("const.py", "MESSAGE = (\n")
    with pytest.raises(HomeAssistantError, match=r"const\.py line 1.*unchanged"):
        await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert sys.modules["custom_components.hot_reload_example"] is old
    assert hass.states.get(SENSOR).state == FIRST


async def test_an_import_error_puts_the_previous_code_back(hass, entry, code) -> None:
    code("const.py", 'DOMAIN = "hot_reload_example"\nMESSAGE = no_such_name\n')
    with pytest.raises(HomeAssistantError, match="previous code is running again"):
        await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR).state == FIRST
    import custom_components  # noqa: PLC0415

    restored = sys.modules["custom_components.hot_reload_example"]
    assert custom_components.hot_reload_example is restored

    code("const.py", CONST.format("Fixed"))  # the action still works once the code is fixed
    await reload(hass)
    assert hass.states.get(SENSOR).state == "Fixed"


async def test_a_setup_error_puts_the_previous_code_back(hass, entry, code) -> None:
    code("const.py", CONST.format("The broken version"))
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code("__init__.py", init.replace("    hot_reload.async_register(hass)\n", "    1 / 0\n"))
    with pytest.raises(HomeAssistantError, match="did not set up.*previous code"):
        await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR).state == FIRST
    listeners = hass.bus.async_listeners().get(ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, 0)
    assert listeners == 1


async def test_reload_clears_the_new_versions_restart_repair(hass, entry, code) -> None:
    # An update downloaded: new Python on disk, and the Marketplace asks for a restart.
    code("const.py", CONST.format("Version two"))
    code(
        "manifest.json",
        (hot_reload()._ROOT / "manifest.json")
        .read_text()
        .replace('"version": "1.0.0"', '"version": "2.0.0"'),
    )
    new = restart_repair(hass, "v2.0.0")
    other = restart_repair(hass, "2.0.0", issue_domain="some_other_integration")
    await hass.async_block_till_done()
    assert new in repairs(hass)  # the running code is still 1.0.0

    await reload(hass)

    assert repairs(hass) == {other}


async def test_a_repair_for_code_not_yet_loaded_waits(hass, entry, code) -> None:
    code("sensor.py", (hot_reload()._ROOT / "sensor.py").read_text() + "\n# changed\n")
    waiting = restart_repair(hass, "1.0.1")
    await hass.async_block_till_done()
    assert waiting in repairs(hass)


async def test_an_update_with_no_python_change_clears_its_repair(hass, entry) -> None:
    called = []

    async def on_same_code(hass) -> None:
        called.append(True)

    await hot_reload().async_setup_entry_done(hass, on_same_code)
    restart_repair(hass, "1.0.1")  # say, only the dashboard card changed
    await hass.async_block_till_done()

    assert repairs(hass) == set()
    assert called


async def test_one_listener_and_it_goes_with_the_last_entry(hass, entry) -> None:
    listeners = lambda: hass.bus.async_listeners().get(ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, 0)  # noqa: E731
    before = listeners()
    await hot_reload().async_setup_entry_done(hass)  # as a second entry's setup would
    assert listeners() == before

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert listeners() == before - 1


async def test_a_late_setup_error_leaves_no_new_entities(hass, entry, code) -> None:
    # Fails after the new code's sensor platform is already set up.
    code("const.py", CONST.format("The broken version"))
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace("    await hot_reload.async_setup_entry_done(hass)\n", "    1 / 0\n"),
    )
    with pytest.raises(HomeAssistantError, match="previous code"):
        await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR).state == FIRST
    assert len(hass.states.async_entity_ids("sensor")) == 1


async def test_overlapping_reloads_are_refused(hass, entry) -> None:
    hass.data["hot_reload_example_hot_reload_running"] = True  # as while another call imports
    with pytest.raises(HomeAssistantError, match="already reloading"):
        await reload(hass)
    assert entry.state is ConfigEntryState.LOADED


def capture(hass) -> list[dict]:
    events: list[dict] = []
    hass.bus.async_listen("hot_reload", lambda event: events.append(event.data))
    return events


async def test_a_reload_fires_an_event_with_the_new_version(hass, entry, code) -> None:
    events = capture(hass)
    code(
        "manifest.json",
        (hot_reload()._ROOT / "manifest.json")
        .read_text()
        .replace('"version": "1.0.0"', '"version": "2.0.0"'),
    )
    await reload(hass)

    assert events == [
        {
            "domain": DOMAIN,
            "ok": True,
            "version": "2.0.0",
            "previous_version": "1.0.0",
            "error": None,
        }
    ]


async def test_a_rollback_fires_an_event_with_the_old_version(hass, entry, code) -> None:
    events = capture(hass)
    code("const.py", 'DOMAIN = "hot_reload_example"\nMESSAGE = no_such_name\n')
    code(
        "manifest.json",
        (hot_reload()._ROOT / "manifest.json")
        .read_text()
        .replace('"version": "1.0.0"', '"version": "2.0.0"'),
    )
    with pytest.raises(HomeAssistantError):
        await reload(hass)
    await hass.async_block_till_done()

    [event] = events
    assert (
        event["ok"] is False
        and event["version"] == "1.0.0"
        and event["previous_version"] == "1.0.0"
    )
    assert "previous code is running again" in event["error"]


async def test_a_syntax_error_fires_an_event(hass, entry, code) -> None:
    events = capture(hass)
    code("const.py", "MESSAGE = (\n")
    with pytest.raises(HomeAssistantError):
        await reload(hass)
    await hass.async_block_till_done()

    [event] = events
    assert (
        event["ok"] is False
        and event["version"] == "1.0.0"
        and event["previous_version"] == "1.0.0"
    )
    assert "const.py line 1" in event["error"]
