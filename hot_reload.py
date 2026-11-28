"""Hot reload for a Home Assistant custom integration: run new Python without a restart.

Copy this file into your integration's folder, next to ``__init__.py`` and ``manifest.json``,
and call it from ``async_setup_entry`` and ``async_unload_entry`` (see README.md):

    from . import hot_reload

    async def async_setup_entry(hass, entry):
        hot_reload.async_register(hass)
        ...  # your setup
        await hot_reload.async_setup_entry_done(hass)
        return True

    async def async_unload_entry(hass, entry):
        if ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
            hot_reload.unload_entry_done(hass, entry)
        return ok

That adds the admin action ``<domain>.reload_code``. It unloads every config entry, makes
Python forget the integration's modules, imports them again from disk and sets the entries
up again. It also clears the Marketplace's "Restart required" repair once the new code runs.

Broken new code doesn't take the integration down. A syntax error is found before anything is
unloaded. An error while importing or setting up puts the previous code back.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Event, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.loader import BASE_PRELOAD_PLATFORMS

SERVICE = "reload_code"

_ROOT = Path(__file__).parent
_PACKAGE = __name__.rpartition(".")[0]  # "custom_components.<domain>"
_MANIFEST = json.loads((_ROOT / "manifest.json").read_text())
DOMAIN: str = _MANIFEST["domain"]
_CODE_VERSION: str = _MANIFEST["version"]
_DATA = f"{DOMAIN}_hot_reload"  # our own hass.data key, so the integration's stays untouched


def _code_signature() -> str | None:
    """sha256 of the package's .py files and the manifest's requirements (blocking)."""
    try:
        digest = hashlib.sha256()
        for path in sorted(p for p in _ROOT.rglob("*.py") if "__pycache__" not in p.parts):
            digest.update(str(path.relative_to(_ROOT)).encode())
            digest.update(path.read_bytes())
        manifest = json.loads((_ROOT / "manifest.json").read_text())
        # New requirements are installed only when an integration first loads: that needs a restart.
        digest.update(json.dumps(manifest.get("requirements", [])).encode())
    except OSError:
        return None
    return digest.hexdigest()


# The code this import is. Home Assistant imports integrations in an executor, so reading the
# files here does not block the event loop; reload_code imports a fresh copy, hashed again.
_RUNNING_CODE: str | None = _code_signature()


def _syntax_error() -> str | None:
    """The first .py file that does not compile, as "file line N: message" (blocking)."""
    for path in sorted(p for p in _ROOT.rglob("*.py") if "__pycache__" not in p.parts):
        try:
            compile(path.read_bytes(), str(path), "exec")
        except (SyntaxError, ValueError) as err:
            line = getattr(err, "lineno", None)
            return f"{path.relative_to(_ROOT)} line {line}: {getattr(err, 'msg', err)}"
    return None


def _forget_code(hass: HomeAssistant) -> list[tuple[dict, str, object]]:
    """Drop the package's modules so the next import reads them from disk again.

    Home Assistant keeps its own copy of each integration module (loader.py,
    hass.data["components"], keyed "<domain>" and "<domain>.<platform>") next to
    Python's sys.modules; both have to go. Returns what was dropped, for _restore_code.
    """
    dropped = []
    for cache, root in (
        (sys.modules, _PACKAGE),
        (hass.data.get("components", {}), DOMAIN),
        (hass.data.get("missing_platforms", {}), DOMAIN),
    ):
        for name in [n for n in cache if n == root or n.startswith(root + ".")]:
            dropped.append((cache, name, cache.pop(name)))
    importlib.invalidate_caches()  # or a file added since the last import may not be found
    return dropped


def _restore_code(hass: HomeAssistant, dropped: list[tuple[dict, str, object]]) -> None:
    """Swap the new modules out and the ones _forget_code dropped back in."""
    _forget_code(hass)
    for cache, name, module in dropped:
        cache[name] = module


async def _async_setup_component(hass: HomeAssistant) -> None:
    component = sys.modules[_PACKAGE]
    if hasattr(component, "async_setup"):  # registers the integration's services again
        await component.async_setup(hass, {})


def _import_code() -> None:
    """Import the new code (blocking: runs in the import executor).

    After an unload Home Assistant still lists "<domain>.<platform>" as loaded, so it would
    import the new platform modules in the event loop and warn; importing them here first
    makes its own import a cache hit.
    """
    module = importlib.import_module(_PACKAGE)
    for name in (*getattr(module, "PLATFORMS", ()), *BASE_PRELOAD_PLATFORMS):
        if importlib.util.find_spec(f"{_PACKAGE}.{name}") is not None:
            importlib.import_module(f"{_PACKAGE}.{name}")


def async_register(hass: HomeAssistant) -> None:
    """Add the admin action <domain>.reload_code. Safe to call from every entry's setup.

    Registering again replaces the handler, so after a reload the new code's handler runs.
    """

    async def _reload_code(call: ServiceCall) -> None:
        # Checked before anything is unloaded, so a typo costs nothing.
        if problem := await hass.async_add_executor_job(_syntax_error):
            raise HomeAssistantError(
                f"{DOMAIN} was not reloaded: {problem}. The running code is unchanged"
            )
        # Disabled and ignored entries are never set up, so they are not ours to reload.
        entries = hass.config_entries.async_entries(
            DOMAIN, include_ignore=False, include_disabled=False
        )
        for entry in entries:
            if not await hass.config_entries.async_unload(entry.entry_id):
                raise HomeAssistantError(f"{DOMAIN} did not unload; restart Home Assistant")
        _stop_listening(hass)  # in case async_unload_entry does not call unload_entry_done
        previous = _forget_code(hass)
        try:
            await hass.async_add_import_executor_job(_import_code)
            await _async_setup_component(hass)
        except Exception as err:
            await _async_roll_back(entries, previous)
            raise HomeAssistantError(
                f"{DOMAIN}'s new code did not load ({err}), so the previous code is running "
                f"again. Fix it and call {DOMAIN}.{SERVICE} again"
            ) from err
        for entry in entries:
            await hass.config_entries.async_setup(entry.entry_id)
        # A setup error is the new code's fault; a retry (the device is offline) is not.
        if broken := [e.title for e in entries if e.state is ConfigEntryState.SETUP_ERROR]:
            await _async_roll_back(entries, previous)
            raise HomeAssistantError(
                f"{DOMAIN}'s new code did not set up {broken}, so the previous code is running "
                "again; see the log"
            )
        if waiting := [e.title for e in entries if e.state is not ConfigEntryState.LOADED]:
            raise HomeAssistantError(f"{DOMAIN} is not set up yet for {waiting}; see the log")

    async def _async_roll_back(entries: list[ConfigEntry], previous: list) -> None:
        """Put the code that ran before back and set the entries up on it."""
        for entry in entries:
            await hass.config_entries.async_unload(entry.entry_id)
        _stop_listening(hass)
        _restore_code(hass, previous)
        await _async_setup_component(hass)
        failed = [e.title for e in entries if not await hass.config_entries.async_setup(e.entry_id)]
        if failed:
            raise HomeAssistantError(
                f"{DOMAIN}'s new code failed, and the previous code did not set up {failed} "
                "again either; restart Home Assistant"
            )

    async_register_admin_service(hass, DOMAIN, SERVICE, _reload_code)


def _clear_restart_repairs(hass: HomeAssistant, *, any_version: bool = False) -> None:
    """Drop the Marketplace's "Restart required" repairs for this integration.

    Without ``any_version``, only the repair for the version that is running: a repair for an
    update downloaded after this code was imported still waits for a reload.
    """
    for (domain, issue_id), issue in list(ir.async_get(hass).issues.items()):
        if (
            domain == "marketplace"
            and issue_id.startswith("restart_required_")
            and issue.issue_domain == DOMAIN
            and (any_version or issue_id.rsplit("/", 1)[-1].removeprefix("v") == _CODE_VERSION)
        ):
            ir.async_delete_issue(hass, domain, issue_id)


async def _async_clear_if_same_code(hass: HomeAssistant) -> None:
    """If the Python on disk is the code running, the update changed nothing to restart for."""
    if _RUNNING_CODE is None or await hass.async_add_executor_job(_code_signature) != _RUNNING_CODE:
        return
    _clear_restart_repairs(hass, any_version=True)
    if on_same_code := hass.data.get(_DATA, {}).get("on_same_code"):
        await on_same_code(hass)


async def async_setup_entry_done(
    hass: HomeAssistant,
    on_same_code: Callable[[HomeAssistant], Awaitable[None]] | None = None,
) -> None:
    """Call at the end of a successful async_setup_entry.

    ``on_same_code`` runs after an update that changed no Python (only frontend files, say):
    use it to point dashboards at the new card, for example.
    """
    data = hass.data.setdefault(_DATA, {})
    data["on_same_code"] = on_same_code
    if "unsub" not in data:  # one listener for the integration, however many entries

        async def _on_issue(event: Event) -> None:
            if (
                event.data.get("action") in ("create", "update")
                and event.data.get("domain") == "marketplace"
                and str(event.data.get("issue_id", "")).startswith("restart_required_")
            ):
                await _async_clear_if_same_code(hass)

        # Listen before the sweep below, so a repair raised in between is not missed.
        data["unsub"] = hass.bus.async_listen(ir.EVENT_REPAIRS_ISSUE_REGISTRY_UPDATED, _on_issue)
    _clear_restart_repairs(hass)
    await _async_clear_if_same_code(hass)


def unload_entry_done(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Call after a successful async_unload_entry: the last entry stops the listener."""
    if not any(
        e is not entry and e.state is ConfigEntryState.LOADED
        for e in hass.config_entries.async_entries(DOMAIN)
    ):
        _stop_listening(hass)


def _stop_listening(hass: HomeAssistant) -> None:
    if unsub := hass.data.get(_DATA, {}).pop("unsub", None):
        unsub()
