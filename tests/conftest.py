import sys

# The tests rewrite .py files within a second; a cached .pyc keyed on mtime could hide the change.
sys.dont_write_bytecode = True

from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

try:  # Home Assistant's own harness, from 2026.11
    from pytest_homeassistant.common import MockConfigEntry
except ImportError:  # the community one, for older versions
    from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hot_reload_example.const import DOMAIN  # noqa: E402

PACKAGE = Path(__file__).parents[1] / "custom_components" / "hot_reload_example"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def code():
    """Rewrite the example's files during a test; they are put back afterwards."""
    saved: dict[Path, str] = {}

    def write(name: str, text: str) -> None:
        path = PACKAGE / name
        saved.setdefault(path, path.read_text())
        path.write_text(text)

    yield write
    for path, text in saved.items():
        path.write_text(text)
    # A reload in the test imported the edited code; the next test must import the restored files.
    for name in [m for m in sys.modules if m.startswith("custom_components.hot_reload_example")]:
        del sys.modules[name]


@pytest.fixture
async def entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, title="Hot reload example")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry
