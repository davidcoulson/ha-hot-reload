"""reload_code runs the code on disk, and the Marketplace's restart repair goes once it does."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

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


# --- rollback gaps: several entries, handler snapshot, entries that will not unload ---

from unittest.mock import patch  # noqa: E402

from homeassistant import config_entries  # noqa: E402
from homeassistant.config_entries import OperationNotAllowed  # noqa: E402

from tests.conftest import MockConfigEntry  # noqa: E402


async def second_entry(hass, entry) -> MockConfigEntry:
    """A second entry of the domain, set up (the first setup already did it for both)."""
    second = MockConfigEntry(domain=DOMAIN, title="Second", entry_id="second_entry_id")
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()
    return second


def refuse_unload(hass, entry_id: str, failure, when=lambda: True):
    """Make async_unload fail for one entry: return False, or raise `failure`."""
    real = hass.config_entries.async_unload

    async def unload(eid, *args, **kwargs):
        if eid == entry_id and when():
            if isinstance(failure, Exception):
                raise failure
            return failure
        return await real(eid, *args, **kwargs)

    return patch.object(hass.config_entries, "async_unload", unload)


@pytest.mark.parametrize(
    ("failure", "message"),
    [(False, "Second did not unload"), (OperationNotAllowed("nope"), "nope")],
)
async def test_a_refused_unload_sets_the_earlier_entries_up_again(
    hass, entry, failure, message
) -> None:
    second = await second_entry(hass, entry)
    old = sys.modules["custom_components.hot_reload_example"]
    with (
        refuse_unload(hass, second.entry_id, failure),
        pytest.raises(HomeAssistantError, match=message),
    ):
        await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert sys.modules["custom_components.hot_reload_example"] is old
    with pytest.raises(HomeAssistantError, match="last rollback left"):
        await reload(hass)  # latched: the stuck entry may be partly torn down


async def test_a_refused_unload_names_entries_that_stay_down(hass, entry) -> None:
    second = await second_entry(hass, entry)
    real_setup = hass.config_entries.async_setup

    async def setup(eid):
        if eid == entry.entry_id:
            raise RuntimeError("boom")
        return await real_setup(eid)

    with (
        refuse_unload(hass, second.entry_id, False),
        patch.object(hass.config_entries, "async_setup", setup),
        pytest.raises(HomeAssistantError, match=r"\['Hot reload example'\] did not set up"),
    ):
        await reload(hass)


async def test_a_rollback_puts_the_config_flow_handler_back(hass, entry, code) -> None:
    old_flow = config_entries.HANDLERS[DOMAIN]
    code("const.py", 'DOMAIN = "hot_reload_example"\nMESSAGE = no_such_name\n')
    with pytest.raises(HomeAssistantError, match="previous code is running again"):
        await reload(hass)
    assert config_entries.HANDLERS[DOMAIN] is old_flow


async def test_a_rollback_removes_a_handler_that_was_not_registered(hass, entry, code) -> None:
    code("const.py", 'DOMAIN = "hot_reload_example"\nMESSAGE = no_such_name\n')
    real_get = config_entries.HANDLERS.get
    # The snapshot sees none; the import then registers the new class, and the rollback removes it.
    with (
        patch.object(
            config_entries.HANDLERS,
            "get",
            lambda k, d=None: None if k == DOMAIN else real_get(k, d),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await reload(hass)
    assert DOMAIN not in config_entries.HANDLERS


async def test_a_refused_unload_in_the_rollback_keeps_the_other_entries_running(
    hass, entry, code
) -> None:
    second = await second_entry(hass, entry)
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    # The new code sets the first entry up, then fails on the second
    code(
        "__init__.py",
        init.replace(
            "    hot_reload.async_register(hass)\n",
            "    hot_reload.async_register(hass)\n    if entry.title == 'Second':\n        1 / 0\n",
        ),
    )
    old = sys.modules["custom_components.hot_reload_example"]
    with (
        refuse_unload(
            hass,
            second.entry_id,
            False,
            when=lambda: sys.modules["custom_components.hot_reload_example"] is not old,
        ),
        pytest.raises(HomeAssistantError, match=r"\['Second'\] did not unload") as raised,
    ):
        await reload(hass)
    new_code = sys.modules["custom_components.hot_reload_example"]
    assert new_code is not old

    assert "new code is still running" in str(raised.value)
    assert "did not set up again" not in str(raised.value)
    assert entry.state is ConfigEntryState.LOADED  # brought back, on the new code
    assert new_code.__file__  # the new package stays in place: nothing was swapped
    assert hass.services.has_service(DOMAIN, "reload_code")


async def test_failed_platform_cleanup_blocks_the_module_swap(hass, entry, code) -> None:
    old = sys.modules["custom_components.hot_reload_example"]
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace("    await hot_reload.async_setup_entry_done(hass)\n", "    1 / 0\n"),
    )
    real = hass.config_entries.async_forward_entry_unload

    async def forward_unload(entry, platform):
        # Only the rollback's cleanup of the failed entry fails, not the first unload
        new = sys.modules["custom_components.hot_reload_example"] is not old
        return False if new else await real(entry, platform)

    with (
        patch.object(hass.config_entries, "async_forward_entry_unload", forward_unload),
        pytest.raises(HomeAssistantError, match="new code is still running"),
    ):
        await reload(hass)
    stuck_code = sys.modules["custom_components.hot_reload_example"]
    assert stuck_code is not old

    with pytest.raises(HomeAssistantError, match="restart Home Assistant"):
        await reload(hass)  # refused before anything is torn down
    assert sys.modules["custom_components.hot_reload_example"] is stuck_code


async def test_a_retrying_entry_is_set_up_again_when_the_rollback_keeps_the_new_code(
    hass, entry, code
) -> None:
    broken = await second_entry(hass, entry)
    retrying = MockConfigEntry(domain=DOMAIN, title="Retrying", entry_id="retrying_entry_id")
    retrying.add_to_hass(hass)
    assert await hass.config_entries.async_setup(retrying.entry_id)
    old = sys.modules["custom_components.hot_reload_example"]
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace(
            "    hot_reload.async_register(hass)\n",
            "    hot_reload.async_register(hass)\n"
            "    if entry.title == 'Second':\n        1 / 0\n"
            "    if entry.title == 'Retrying':\n"
            "        from homeassistant.exceptions import ConfigEntryNotReady\n"
            "        raise ConfigEntryNotReady\n",
        ),
    )
    with (
        refuse_unload(
            hass,
            broken.entry_id,
            False,
            when=lambda: sys.modules["custom_components.hot_reload_example"] is not old,
        ),
        pytest.raises(HomeAssistantError, match="new code is still running") as raised,
    ):
        await reload(hass)

    assert "did not set up again" not in str(raised.value)
    assert retrying.state is ConfigEntryState.SETUP_RETRY  # unloading reset it; set up again
    assert entry.state is ConfigEntryState.LOADED


async def test_a_retrying_entry_that_forwarded_a_platform_is_cleaned_up(hass, entry, code) -> None:
    await second_entry(hass, entry)
    retrying = MockConfigEntry(domain=DOMAIN, title="Retrying", entry_id="retrying_entry_id")
    retrying.add_to_hass(hass)
    assert await hass.config_entries.async_setup(retrying.entry_id)
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace(
            "    await hot_reload.async_setup_entry_done(hass)\n",
            "    if entry.title == 'Second':\n        1 / 0\n"
            "    if entry.title == 'Retrying':\n"
            "        from homeassistant.exceptions import ConfigEntryNotReady\n"
            "        raise ConfigEntryNotReady\n"
            "    await hot_reload.async_setup_entry_done(hass)\n",
        ),
    )
    with pytest.raises(HomeAssistantError, match="previous code is running again"):
        await reload(hass)

    assert retrying.state is ConfigEntryState.LOADED
    assert len(hass.states.async_entity_ids("sensor")) == 3  # none left over from the new code


async def test_an_entry_whose_platform_cleanup_failed_is_not_set_up_again(
    hass, entry, code
) -> None:
    broken = await second_entry(hass, entry)
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace(
            "    await hot_reload.async_setup_entry_done(hass)\n",
            "    if entry.title == 'Second':\n        1 / 0\n"
            "    await hot_reload.async_setup_entry_done(hass)\n",
        ),
    )
    old = sys.modules["custom_components.hot_reload_example"]
    real = hass.config_entries.async_forward_entry_unload

    async def forward_unload(e, platform):
        new = sys.modules["custom_components.hot_reload_example"] is not old
        return False if new and e is broken else await real(e, platform)

    with (
        patch.object(hass.config_entries, "async_forward_entry_unload", forward_unload),
        patch.object(
            hass.config_entries, "async_setup", wraps=hass.config_entries.async_setup
        ) as setup,
        pytest.raises(HomeAssistantError, match="new code is still running"),
    ):
        await reload(hass)

    # once for the new code's failed setup, not again by the fallback
    assert [c.args[0] for c in setup.call_args_list].count(broken.entry_id) == 1


async def test_entries_with_the_same_title_are_told_apart(hass, entry, code) -> None:
    """Only the entry whose platform cleanup failed is held back; its namesake is set up again."""
    entry_title = entry.title
    twin = MockConfigEntry(domain=DOMAIN, title=entry_title, entry_id="twin_entry_id")
    twin.add_to_hass(hass)
    assert await hass.config_entries.async_setup(twin.entry_id)
    old = sys.modules["custom_components.hot_reload_example"]
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    # The new code fails for the first entry only, after its platform is up
    code(
        "__init__.py",
        init.replace(
            "    await hot_reload.async_setup_entry_done(hass)\n",
            f"    if entry.entry_id == {entry.entry_id!r}:\n        1 / 0\n"
            "    await hot_reload.async_setup_entry_done(hass)\n",
        ),
    )
    real = hass.config_entries.async_forward_entry_unload

    async def forward_unload(e, platform):
        new = sys.modules["custom_components.hot_reload_example"] is not old
        return False if new and e is entry else await real(e, platform)

    with (
        refuse_unload(
            hass,
            "unused",
            False,
        ),
        patch.object(hass.config_entries, "async_forward_entry_unload", forward_unload),
        pytest.raises(HomeAssistantError, match="new code is still running") as raised,
    ):
        await reload(hass)

    assert "did not set up again" not in str(raised.value)
    assert twin.state is ConfigEntryState.LOADED  # set up again, though it shares a title
    assert entry.state is not ConfigEntryState.LOADED


async def test_entities_left_after_an_apparent_unload_block_the_swap(hass, entry, code) -> None:
    old = sys.modules["custom_components.hot_reload_example"]
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace("    await hot_reload.async_setup_entry_done(hass)\n", "    1 / 0\n"),
    )

    real = hass.config_entries.async_forward_entry_unload

    async def pretend(e, platform):
        if sys.modules["custom_components.hot_reload_example"] is old:
            return await real(e, platform)  # the first unload is real
        return True  # the rollback's cleanup reports success, removes nothing

    with (
        patch.object(hass.config_entries, "async_forward_entry_unload", pretend),
        pytest.raises(HomeAssistantError, match="new code is still running"),
    ):
        await reload(hass)
    assert sys.modules["custom_components.hot_reload_example"] is not old


async def test_a_loaded_entry_whose_entities_survive_its_unload_blocks_the_swap(
    hass, entry, code
) -> None:
    other = await second_entry(hass, entry)
    old = sys.modules["custom_components.hot_reload_example"]
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace(
            "    await hot_reload.async_setup_entry_done(hass)\n",
            "    if entry.title == 'Second':\n        1 / 0\n"
            "    await hot_reload.async_setup_entry_done(hass)\n",
        ),
    )
    real = hass.config_entries.async_unload_platforms

    async def keep_entities(e, platforms):
        # Reports success without removing the first entry's entities
        if e is entry and sys.modules["custom_components.hot_reload_example"] is not old:
            return True
        return await real(e, platforms)

    with (
        patch.object(hass.config_entries, "async_unload_platforms", keep_entities),
        pytest.raises(HomeAssistantError, match="new code is still running"),
    ):
        await reload(hass)
    assert other.entry_id  # the sibling failed, the loaded entry's entities survived


async def test_entities_left_by_the_first_unload_stop_the_reload(hass, entry) -> None:
    second = await second_entry(hass, entry)
    old = sys.modules["custom_components.hot_reload_example"]
    real = hass.config_entries.async_unload_platforms

    async def keep_entities(e, platforms):
        return True if e is second else await real(e, platforms)

    with (
        patch.object(hass.config_entries, "async_unload_platforms", keep_entities),
        pytest.raises(HomeAssistantError, match="left entities behind"),
    ):
        await reload(hass)
    assert sys.modules["custom_components.hot_reload_example"] is old
    assert entry.state is ConfigEntryState.LOADED
    with pytest.raises(HomeAssistantError, match="restart Home Assistant"):
        await reload(hass)  # latched: a retry leaves the modules in place too
    assert sys.modules["custom_components.hot_reload_example"] is old


async def test_an_entry_added_during_the_reload_is_rolled_back_too(hass, entry, code) -> None:
    other = await second_entry(hass, entry)
    old = sys.modules["custom_components.hot_reload_example"]
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace(
            "    hot_reload.async_register(hass)\n",
            "    hot_reload.async_register(hass)\n    if entry.title == 'Second':\n        1 / 0\n",
        ),
    )
    added = MockConfigEntry(domain=DOMAIN, title="Added", entry_id="added_entry_id")
    real_setup = hass.config_entries.async_setup

    async def setup(entry_id):
        if (
            entry_id == other.entry_id
            and sys.modules["custom_components.hot_reload_example"] is not old
        ):
            added.add_to_hass(hass)  # the user adds a server, set up on the new code
            await real_setup(added.entry_id)
        return await real_setup(entry_id)

    with (
        patch.object(hass.config_entries, "async_setup", setup),
        pytest.raises(HomeAssistantError, match="previous code is running again"),
    ):
        await reload(hass)
    assert sys.modules["custom_components.hot_reload_example"] is old
    assert added.state is ConfigEntryState.LOADED


async def test_an_entry_removed_during_the_reload_is_skipped(hass, entry, code) -> None:
    other = await second_entry(hass, entry)
    real_setup = hass.config_entries.async_setup

    async def setup(entry_id):
        if entry_id == entry.entry_id:  # first to be set up: the other goes away meanwhile
            await hass.config_entries.async_remove(other.entry_id)
        return await real_setup(entry_id)

    code("const.py", CONST.format("Hello from the second, edited version"))
    with patch.object(hass.config_entries, "async_setup", setup):
        await reload(hass)

    assert hass.config_entries.async_get_entry(other.entry_id) is None
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR).state == "Hello from the second, edited version"


async def test_a_setup_that_raises_after_the_swap_puts_the_previous_code_back(
    hass, entry, code
) -> None:
    other = await second_entry(hass, entry)
    old = sys.modules["custom_components.hot_reload_example"]
    real_setup = hass.config_entries.async_setup

    async def setup(entry_id):
        if (
            entry_id == entry.entry_id
            and sys.modules["custom_components.hot_reload_example"] is not old
        ):
            raise OperationNotAllowed("state changed")
        return await real_setup(entry_id)

    code("const.py", CONST.format("Hello from the second, edited version"))
    with (
        patch.object(hass.config_entries, "async_setup", setup),
        pytest.raises(HomeAssistantError, match="previous code is running again"),
    ):
        await reload(hass)

    assert sys.modules["custom_components.hot_reload_example"] is old
    assert entry.state is ConfigEntryState.LOADED
    assert other.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR).state == FIRST


def manifest_text(**changes) -> str:
    manifest = json.loads((hot_reload()._ROOT / "manifest.json").read_text())
    return json.dumps(manifest | changes)


async def test_a_rollback_leaves_the_restart_repair(hass, entry, code) -> None:
    await second_entry(hass, entry)
    init = (hot_reload()._ROOT / "__init__.py").read_text()
    code(
        "__init__.py",
        init.replace(
            "    hot_reload.async_register(hass)\n",
            "    hot_reload.async_register(hass)\n    if entry.title == 'Second':\n        1 / 0\n",
        ),
    )
    code("manifest.json", manifest_text(version="2.0.0"))
    waiting = restart_repair(hass, "v2.0.0")
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError, match="previous code is running again"):
        await reload(hass)

    assert waiting in repairs(hass)  # the first entry's setup did not clear it


@pytest.mark.parametrize("text", ["{", "[]"])
async def test_an_unreadable_manifest_clears_nothing(hass, entry, code, text) -> None:
    code("manifest.json", text)
    assert hot_reload()._code_signature() is None
    waiting = restart_repair(hass, "1.0.1")
    await hass.async_block_till_done()
    assert waiting in repairs(hass)


async def test_a_repair_raised_during_the_check_is_not_cleared(hass, entry) -> None:
    late: list[str] = []
    real = hass.async_add_executor_job

    async def job(func, *args):
        result = await real(func, *args)
        late.append(restart_repair(hass, "9.9.9"))  # raised while the check ran
        return result

    first = restart_repair(hass, "1.0.1")
    with patch.object(hass, "async_add_executor_job", job):
        await hot_reload()._async_clear_if_same_code(hass)

    assert repairs(hass) == set(late)
    assert first not in repairs(hass)


async def test_changed_requirements_leave_the_restart_repair(hass, entry, code) -> None:
    code("manifest.json", manifest_text(requirements=["some-new-package==1.0"]))
    waiting = restart_repair(hass, "1.0.1")
    await hass.async_block_till_done()
    assert waiting in repairs(hass)


async def test_a_reload_with_new_requirements_leaves_the_restart_repair(hass, entry, code) -> None:
    code("manifest.json", manifest_text(version="2.0.0", requirements=["some-new-package==1.0"]))
    waiting = restart_repair(hass, "v2.0.0")
    await hass.async_block_till_done()

    await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert waiting in repairs(hass)  # the new package is installed only by a restart


async def test_a_reload_sweeps_a_frontend_only_repair_raised_during_it(hass, entry, code) -> None:
    called = []

    async def on_same_code(hass) -> None:
        called.append(True)

    await hot_reload().async_setup_entry_done(hass, on_same_code)
    code("const.py", CONST.format("Version two"))
    real_setup = hass.config_entries.async_setup

    async def setup(entry_id):
        restart_repair(hass, "1.0.1")  # raised while the new code is being set up
        return await real_setup(entry_id)

    with patch.object(hass.config_entries, "async_setup", setup):
        await reload(hass)

    assert repairs(hass) == set()
    assert called


async def test_a_check_started_before_a_reload_does_not_clear_during_it(hass, entry) -> None:
    hass.data[hot_reload()._RELOADING] = True  # keeps the listener from clearing it on creation
    waiting = restart_repair(hass, "1.0.1")
    await hass.async_block_till_done()
    hass.data.pop(hot_reload()._RELOADING)
    real = hass.async_add_executor_job

    async def job(func, *args):
        result = await real(func, *args)
        hass.data[hot_reload()._RELOADING] = True  # a reload begins while the check runs
        return result

    with patch.object(hass, "async_add_executor_job", job):
        await hot_reload()._async_clear_if_same_code(hass)

    assert waiting in repairs(hass)


async def test_a_later_entry_setup_after_new_requirements_keeps_the_repair(
    hass, entry, code
) -> None:
    code("manifest.json", manifest_text(version="2.0.0", requirements=["some-new-package==1.0"]))
    waiting = restart_repair(hass, "v2.0.0")
    await hass.async_block_till_done()
    await reload(hass)

    await hot_reload().async_setup_entry_done(hass)  # say, a retrying entry that finally loads

    assert waiting in repairs(hass)


async def test_a_repair_raised_during_the_final_check_is_checked_again(hass, entry, code) -> None:
    code("const.py", CONST.format("Version two"))
    real = hass.async_add_executor_job
    late: list[str] = []

    async def job(func, *args):
        result = await real(func, *args)
        if getattr(func, "__name__", "") == "read" and not late:
            late.append(restart_repair(hass, "1.0.1"))  # during the reload's own check
        return result

    with patch.object(hass, "async_add_executor_job", job):
        await reload(hass)
        await hass.async_block_till_done()

    assert repairs(hass) == set()


async def test_reload_refreshes_the_integration_record_and_translations(
    hass, entry, monkeypatch
) -> None:
    """New platform files and entity names need no restart: HA's cached copies are dropped."""
    from homeassistant.helpers.translation import (
        async_get_translations,
        async_invalidate_translations,
    )
    from homeassistant.loader import async_get_integration, async_get_loaded_integration

    name = f"component.{DOMAIN}.entity.sensor.modem.name"
    translations = Path(sys.modules["custom_components.hot_reload_example"].__file__).parent / (
        "translations"
    )
    translations.mkdir()
    (translations / "en.json").write_text(
        json.dumps({"entity": {"sensor": {"modem": {"name": "Modem"}}}})
    )
    try:
        # The folder appeared after this Home Assistant started: its record does not list it.
        integration = await async_get_integration(hass, DOMAIN)
        assert "translations" not in integration._top_level_files  # noqa: SLF001
        async_invalidate_translations(hass, {DOMAIN})
        assert name not in await async_get_translations(hass, "en", "entity", {DOMAIN})

        # Others look the integration up during the reload: it must never be missing.
        import_code = hot_reload()._import_code  # noqa: SLF001

        def look_up_and_import() -> None:
            async_get_loaded_integration(hass, DOMAIN)
            import_code()

        monkeypatch.setattr(hot_reload(), "_import_code", look_up_and_import)
        await reload(hass)

        fresh = await async_get_integration(hass, DOMAIN)
        assert fresh is not integration
        assert "translations" in fresh._top_level_files  # noqa: SLF001
        assert (await async_get_translations(hass, "en", "entity", {DOMAIN}))[name] == "Modem"
    finally:
        shutil.rmtree(translations)


async def test_a_rollback_keeps_the_running_integration_record(hass, entry, monkeypatch) -> None:
    from homeassistant.loader import async_get_loaded_integration

    running = async_get_loaded_integration(hass, DOMAIN)

    def fail() -> None:
        raise ImportError("broken update")

    monkeypatch.setattr(hot_reload(), "_import_code", fail)
    with pytest.raises(HomeAssistantError, match="previous code is running"):
        await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert async_get_loaded_integration(hass, DOMAIN) is running


async def test_a_manifest_home_assistant_rejects_unloads_nothing(hass, entry, monkeypatch) -> None:
    sensor = hass.states.get(SENSOR)

    async def nothing(_hass) -> dict:
        return {}

    monkeypatch.setattr(hot_reload(), "async_get_custom_components", nothing)
    with pytest.raises(HomeAssistantError, match="running code is unchanged"):
        await reload(hass)

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SENSOR) is sensor
