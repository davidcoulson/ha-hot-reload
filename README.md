# Hot reload for Home Assistant integrations

Run the new Python of a custom integration **without restarting Home Assistant**.

## About 44× faster than a restart

Real numbers from one Home Assistant install over two weeks, loading new versions of
[Sextant](https://github.com/davidcoulson/sextant), an indoor-positioning integration:

| | Restart Home Assistant | Hot reload |
| --- | --- | --- |
| Typical (median) | **97 s** | **2.2 s** · ***44× faster*** |
| Fastest | 82 s | 1.6 s · ***51× faster*** |
| Slowest | 398 s | 5.6 s · ***71× faster*** |
| What goes down | Every integration, automation and dashboard | Only Sextant's own entities |
| Samples | 158 restarts | 33 `reload_code` calls |

A restart is timed from Home Assistant's `homeassistant_stop` event to `homeassistant_started`.
A hot reload is timed from the `reload_code` call until one of Sextant's sensors had a state
again. Both come from the recorder database.

### Two weeks on one install

The same install, day by day, before and after hot reload arrived on 26 November:

| Date | HA restarts | Hot reloads | Downtime (min) | Uptime |
| --- | ---: | ---: | ---: | ---: |
| 17 Nov | 12 | 0 | 23 | 98.4% |
| 18 Nov | 12 | 0 | 23 | 98.4% |
| 19 Nov | 12 | 0 | 27 | 98.1% |
| 20 Nov | 8 | 0 | 17 | 98.8% |
| 21 Nov | 13 | 0 | 24 | 98.3% |
| 22 Nov | 7 | 0 | 12 | 99.2% |
| 23 Nov | 5 | 0 | 10 | 99.3% |
| 24 Nov | 9 | 0 | 17 | 98.8% |
| 25 Nov | 13 | 0 | 24 | 98.4% |
| 26 Nov | 21 | 11 | 42 | 97.1% |
| 27 Nov | 1 | 51 | 2 | 99.9% |
| 28 Nov | 3 | 23 | 6 | 99.6% |
| 29 Nov | 0 | 32 | 0 | 100% |
| 30 Nov | 0 | 17 | 0 | 100% |
| **Total** | **116** | **134** | **226** | **98.9%** |

Downtime counts restarts only, each timed from `homeassistant_stop` until Sextant's sensors
had a state again, so it includes the integrations that were still setting up after
`homeassistant_started`. Uptime is out of 1,440 minutes a day. Hot reloads count every
`reload_code` call, for Sextant and the other integrations that carry `hot_reload.py`.
Days are in US Eastern time.

## The problem

You update an integration (or edit its code while you develop it). Home Assistant says
**"Restart required"**. A restart takes every integration down for a minute or more, just to
load one folder of new code.

`hot_reload.py` is one file you copy into your integration. It adds an action,
`<your_domain>.reload_code`, that loads your integration's code again from disk while the rest
of Home Assistant keeps running. When the new code is running it also clears the
"Restart required" repair. If the new code is broken, your integration keeps running the old
code.

**Tested on Home Assistant 2025.6 and later.** CI runs the tests on 2025.6 (the oldest
supported), 2026.11 (the newest release) and the 2026.12 beta, and the timings above come from
2026.11. The Marketplace repair handling only matters from 2026.11, when
the Marketplace replaced HACS. On older versions there is no such repair, and the reload and
rollback work the same.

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
        h0["Check every .py file compiles"] --> h1["Unload this integration's entries"]
        h1 --> h2["Make Python forget this integration's modules"]
        h2 --> h3["Import them again from disk"]
        h3 --> h4["Set the entries up again"]
        h4 --> h5["Clear the 'Restart required' repair"]
        h5 --> h6["✅ new code runs<br/>✅ everything else keeps running"]
    end
```

The trick is in the "forget" step. Home Assistant keeps two copies of each integration module:
Python's `sys.modules` and its own cache in `hass.data["components"]`. Drop both, and the next
import reads the files again.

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

A custom integration may return the `bool`, as above. If yours is a copy of a Home Assistant core
integration (an override), its `async_unload_entry` must return `None`, so on Home Assistant 2026.12 and
later write it like this instead:

```python
async def async_unload_entry(hass, entry) -> None:
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    ...  # your cleanup, as before
    hot_reload.unload_entry_done(hass, entry)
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

### Keep it up to date

This workflow checks for a newer `hot_reload.py` every week and opens a pull request when there is
one. Save it as `.github/workflows/sync-hot-reload.yml` on your default branch:

```yaml
name: Sync hot_reload.py

on:
  schedule:
    - cron: "0 6 * * 1"
  workflow_dispatch:

permissions: {}

jobs:
  sync:
    permissions:
      contents: write
      pull-requests: write
    uses: davidcoulson/ha-hot-reload/.github/workflows/sync.yml@main
    with:
      path: custom_components/your_domain/hot_reload.py
```

- Turn on **Settings → Actions → General → Allow GitHub Actions to create and approve pull requests**.
- Close and reopen the pull request to start its checks. GitHub does not start them for a pull
  request that a workflow opened.
- It replaces the whole file, so keep your own changes out of `hot_reload.py`.
- GitHub turns scheduled workflows off in a public repository after 60 days without activity. Run it
  by hand, or turn it on again, from the **Actions** tab.
- To update a branch other than the default one, add `base: <branch>` under `with:`.

## Use it

After an update downloads, or after you edit the code:

- **Developer tools → Actions →** `your_domain.reload_code` **→ Perform action**, or
- from a script or automation:

  ```yaml
  action: your_domain.reload_code
  ```

Only admins can run it.

## When the new code is broken

A bad update or a typo doesn't take your integration down:

```mermaid
flowchart TD
    a["reload_code"] --> b{"Does every .py file compile?"}
    b -- "no" --> c["❌ Error names the file and line<br/>✅ Nothing was unloaded: the old code keeps running"]
    b -- "yes" --> d["Unload, forget the old modules (but keep them), import the new code"]
    d --> e{"Did it import and set up?"}
    e -- "yes" --> f["✅ New code runs"]
    e -- "no" --> g["Unload the new code and put the old modules back"]
    g --> h["❌ Error says what failed<br/>✅ The old code is running again"]
```

Either way the action reports the error, so a script or automation that calls it knows. Fix the
code and run it again. To go back to an older release instead, reinstall it and run the action.

The rollback works in memory: the old modules are put back, but the files on disk are still the
new ones. If the old code imports a module later that it had not imported before, it gets the
new file. Restart Home Assistant if the rollback itself fails; the error says so.

If one entry will not unload, the entries already unloaded are set up again on the code that was
running, and the error names the entry that is stuck. Home Assistant tears an entry's platforms down
one by one, so that entry may be left partly torn down: only a restart fixes it. If an entry will not
unload during a rollback, the new code is kept (swapping modules under it is unsafe) and the entries
that had been running are set up again on it. The config flow handler is put back with the code.
The restart guard after a stuck rollback only holds while the integration's service handler is this
version of the helper: new code that bundles an older helper registers its own handler. A platform setup already in flight when the rollback starts (an old Home Assistant's retry callback) is not waited for. An entry added by the user while the rollback is unloading, and a platform retry still pending when the first unload starts (a platform with no entities yet), are not caught either. A cancelled call (the service call is aborted midway) is not handled: restart Home Assistant if that
happens between the unload and the setup.

An entry that is *retrying* (its device is offline) is not rolled back. The new code is fine;
the entry will finish setting up by itself when the device comes back.

Setting the entries up on the new code is covered by the rollback too. Each entry is looked up
again by its id first, so an entry removed (or already set up) while the reload ran is skipped,
and if setting one up raises, the old code is put back and every remaining entry is set up on it.

[Breaking it on purpose in production](docs/production-failure-test.md) shows a syntax error, an
import error and a late setup failure, each staged in a live integration, and what happened.

## Get notified

Every `reload_code` call fires a `hot_reload` event when it finishes, whether it worked or
not. Every integration that carries `hot_reload.py` fires the same event type, so one
automation covers all of them:

| Field | |
| --- | --- |
| `domain` | The integration, such as `sextant` |
| `ok` | `true` when the new code is running |
| `version` | The manifest version now running: the new one, or the old one after a rollback |
| `previous_version` | The manifest version that was running when the action was called. The same as `version` when a reload loaded the same version again |
| `error` | Why it failed, the same text the action reports; `null` when `ok` |

```yaml
alias: Hot reload notifications
triggers:
  - trigger: event
    event_type: hot_reload
actions:
  - action: notify.notify
    data:
      title: >-
        {{ trigger.event.data.domain }}
        {{ 'reloaded' if trigger.event.data.ok else 'failed to reload' }}
      message: >-
        {% set e = trigger.event.data %}
        {% if not e.ok %}{{ e.error }}
        {% elif e.version == e.previous_version %}Still {{ e.version }}
        {% else %}{{ e.previous_version }} → {{ e.version }}{% endif %}
```

For one integration only, add a condition on `trigger.event.data.domain`. The event carries
the action's context, so the logbook shows who ran it.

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

The repair is cleared only after a whole `reload_code` has succeeded; a rollback, or a later entry
that fails, leaves it standing. A manifest that cannot be read or parsed gives no fingerprint, and
nothing is cleared. Only repairs that already existed when a fingerprint check began are cleared
by it; one raised meanwhile is judged by its own check.
Requirements are compared with the ones this process started with, not the reloaded code's, so a
reload that changes them never clears the repair: only a restart installs them. A repair raised
while the entries are being set up on the new code is swept at the end of the reload.
Any entry setup afterwards (a retry, a new entry) keeps the same rule. A repair raised during the
reload is checked again once it finishes. Limit: the first hot reload that brings in this version
of the helper from an older one has no earlier requirements to compare with, so it takes the new
code's; restart Home Assistant after an update that changed requirements.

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

The first reload after you update `hot_reload.py` itself still runs the old helper. When an update adds platform files, entities or translations and the running helper is a copy from before December 24, 2026, restart Home Assistant once instead of calling `reload_code` twice: the old helper can register the new entities under wrong entity IDs, and those stay.

Hot reload covers most changes. Restart Home Assistant instead when:

| Change | Why |
| --- | --- |
| New or changed `requirements` | Packages are installed only when an integration first loads. Hot reload sees them in the fingerprint and leaves the repair for a restart. |
| HTTP views or static paths you register | Home Assistant can't unregister them, so the old handlers stay. Static files are still served fresh from disk. |
| YAML configuration in `configuration.yaml` | `async_setup` runs again with an empty config. Integrations set up from the UI are not affected. |
| `services.yaml` text | Home Assistant caches it on first use. New `translations/` text and new platform files do load: the reload refreshes Home Assistant's record of the integration. |
| Tasks or threads your code started and didn't stop on unload | They keep running the old code. Clean them up in `async_unload_entry`. |
| Objects that outlive the unload | An object the old code created keeps its old class, so `isinstance` checks against the new class fail. That covers anything kept in `hass.data` across the unload, or held by another integration. Keep per-entry state in `entry.runtime_data`, which goes with the entry. |
| Code outside your integration's folder | Only `custom_components/<your_domain>/` is reloaded. |

## Tests

The tests run a real Home Assistant (via Home Assistant's `pytest-homeassistant`, or
[pytest-homeassistant-custom-component](https://github.com/MatthewFlamm/pytest-homeassistant-custom-component)
for versions before 2026.11), change the example's code on disk, and check which code runs,
broken versions included:

```bash
uvx --python 3.14 --with-requirements requirements_test.txt pytest
```

Use `requirements_test_beta.txt` for the current beta, or
`--python 3.13 --with-requirements requirements_test_oldest.txt` for the oldest supported
Home Assistant.

## License

MIT
