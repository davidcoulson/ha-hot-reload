# Hot reload for Home Assistant integrations

Run the new Python of a custom integration **without restarting Home Assistant**.

You update an integration (or edit its code while you develop it). Home Assistant says
**"Restart required"**. A restart takes every integration down for a minute or more, just to
load one folder of new code.

`hot_reload.py` is one file you copy into your integration. It adds an action,
`<your_domain>.reload_code`, that loads your integration's code again from disk while the rest
of Home Assistant keeps running. When the new code is running it also clears the
"Restart required" repair.

## How much faster?

Real numbers from one Home Assistant install over two weeks, loading new versions of
[Sextant](https://github.com/davidcoulson/sextant), an indoor-positioning integration:

| | Restart Home Assistant | Hot reload |
| --- | --- | --- |
| Samples | 158 restarts | 33 `reload_code` calls |
| Typical (median) | **97 s** | **2.2 s** |
| Fastest | 82 s | 1.6 s |
| Slowest | 398 s | 5.6 s |
| What goes down | Every integration, automation and dashboard | Only Sextant's own entities |

A restart is timed from Home Assistant's `homeassistant_stop` event to `homeassistant_started`.
A hot reload is timed from the `reload_code` call until one of Sextant's sensors had a state
again. Both come from the recorder database.

## Why the normal Reload is not enough

The **Reload** button on an integration's page reloads its *config entries*. It does not
reload its *code*. Python imported your files once, at startup, and keeps them in memory.
Reload runs that same old code again.

```mermaid
flowchart LR
    subgraph normal["Reload (the button on the integration page)"]
        direction TB
        n1["Unload the config entries"] --> n2["Set the entries up again"]
        n2 --> n3["Runs the code already in memory:<br/>❌ your changes on disk are ignored"]
    end

    subgraph restart["Restart Home Assistant"]
        direction TB
        r1["Stop every integration"] --> r2["Start Python again"]
        r2 --> r3["Import everything from disk"]
        r3 --> r4["✅ new code runs<br/>❌ the whole house is down meanwhile"]
    end

    subgraph hot["Hot reload (reload_code)"]
        direction TB
        h1["Unload this integration's entries"] --> h2["Make Python forget this integration's modules"]
        h2 --> h3["Import them again from disk"]
        h3 --> h4["Set the entries up again"]
        h4 --> h5["Clear the 'Restart required' repair"]
        h5 --> h6["✅ new code runs<br/>✅ everything else keeps running"]
    end
```

The trick is in step two. Home Assistant keeps two copies of each integration module: Python's
`sys.modules` and its own cache in `hass.data["components"]`. Drop both, and the next import
reads the files again.

## Add it to your integration

**1.** Copy [`hot_reload.py`](hot_reload.py) into your integration's folder, next to
`__init__.py` and `manifest.json`.

**2.** Call it from `__init__.py`:

```python
from . import hot_reload

async def async_setup_entry(hass, entry):
    hot_reload.async_register(hass)
    ...  # your setup, as before
    await hot_reload.async_setup_entry_done(hass)
    return True

async def async_unload_entry(hass, entry):
    if ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        ...  # your cleanup, as before
        hot_reload.unload_entry_done(hass, entry)
    return ok
```

**3.** Describe the action in `services.yaml`:

```yaml
reload_code:
  name: Reload code
  description: Load this integration's Python files from disk again, without restarting Home Assistant.
```

That's it. [`custom_components/hot_reload_example`](custom_components/hot_reload_example) is a
complete integration that does this. It is one sensor that shows the text in `const.py`: edit
the text, run the action, and the sensor changes.

## Use it

After an update downloads, or after you edit the code:

- **Developer tools → Actions →** `your_domain.reload_code` **→ Perform action**, or
- from a script or automation:

  ```yaml
  action: your_domain.reload_code
  ```

Only admins can run it. If the new code does not load (a syntax error, say), the action says so
and your integration stays unloaded. Fix the code and run the action again; no restart needed.

## The "Restart required" repair

When the Marketplace downloads an update, it raises a **Restart required** repair for that
version. Hot reload handles it like this:

```mermaid
flowchart TD
    a["The Marketplace downloads version 2.0"] --> b["Repair: 'Restart required'"]
    b --> c{"Did any Python change?"}
    c -- "yes" --> d["The repair stays until you run reload_code"]
    d --> e["reload_code imports 2.0"] --> f["✅ The repair for 2.0 is cleared"]
    c -- "no (only frontend files, say)" --> g["✅ The repair is cleared at once:<br/>there is no new code to load"]
```

"Did any Python change?" is a fingerprint: a sha256 of every `.py` file in the integration plus
the manifest's `requirements`. It is taken when the code is imported, and again when a repair
appears. The same fingerprint means the update had nothing to restart for.

### Frontend-only updates

If your integration ships a dashboard card, an update that only changes the card has no Python
to reload, but browsers still have the old card cached. Pass a callback to point them at the new
one:

```python
async def _new_card(hass):
    ...  # register the card's URL again with ?v=<new version>

await hot_reload.async_setup_entry_done(hass, on_same_code=_new_card)
```

## What it can't reload

Hot reload covers most changes. Restart Home Assistant instead when:

| Change | Why |
| --- | --- |
| New or changed `requirements` | Packages are installed only when an integration first loads. Hot reload sees them in the fingerprint and leaves the repair for a restart. |
| HTTP views or static paths you register | Home Assistant can't unregister them, so the old handlers stay. Static files are still served fresh from disk. |
| YAML configuration in `configuration.yaml` | `async_setup` runs again with an empty config. Integrations set up from the UI are not affected. |
| `translations/` and `services.yaml` text | Home Assistant caches them on first use. |
| Tasks or threads your code started and didn't stop on unload | They keep running the old code. Clean them up in `async_unload_entry`. |
| Code outside your integration's folder | Only `custom_components/<your_domain>/` is reloaded. |

A config entry that can't connect (its device is offline) goes into *retrying*, and the action
reports it as not set up. It will finish setting up by itself when the device comes back.

## Tests

The tests run a real Home Assistant (via
[pytest-homeassistant-custom-component](https://github.com/MatthewFlamm/pytest-homeassistant-custom-component)),
change the example's code on disk, and check that the new code runs:

```bash
uvx --python 3.13 --with-requirements requirements_test.txt pytest
```

## License

MIT
