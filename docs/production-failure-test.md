# Breaking it on purpose in production

The tests in `tests/` run a real Home Assistant, but a test install is not a house. On
2026-11-27 I broke a live integration three ways on my own Home Assistant (2026.11) and called
`reload_code` each time, to check that the rollback keeps the house running.

The integration was [Clowder](https://github.com/davidcoulson/ha-clowder), which tracks the cats'
litter robot visits: 65 entities and a hub that listens to the robots' events. It has one
config entry. I backed up its folder first and edited the installed files over SSH.

## Results

| Break | What `reload_code` reported | Afterwards |
| --- | --- | --- |
| **Syntax error.** `BROKEN = (` added to the end of `const.py` | `clowder was not reloaded: const.py line 13: '(' was never closed. The running code is unchanged` | Nothing was unloaded. All 65 entities stayed up. |
| **Import error.** `BROKEN = no_such_name`: compiles, but fails on import | `clowder's new code did not load (name 'no_such_name' is not defined), so the previous code is running again. Fix it and call clowder.reload_code again` | 65 entities, none unavailable. The data was intact (last cat and today's visit count unchanged). |
| **Late setup error.** `1 / 0` in `async_setup_entry`, after the hub started and the four platforms were set up | `clowder's new code did not set up ['Clowder'], so the previous code is running again; see the log` | 65 entities, none unavailable. The log has the `ZeroDivisionError` with its traceback, and no "already exists" or duplicate unique ID errors. |

Then I restored the real files, confirmed they matched the backup (`diff -r`), and called
`reload_code` once more. It succeeded with all 65 entities available.

## Why the third case is the hard one

Home Assistant never calls `async_unload_entry` for an entry whose setup raised. By the time
the `1 / 0` ran, the new code had already started a hub and set up four platforms' entities.
Without cleanup, those would outlive the rollback, and the old code's setup would either fail on
duplicate entities or run a second hub next to the first. The rollback handles this:

- It unloads each platform of an entry in `SETUP_ERROR` before unloading the entry.
- The integration stops its hub when anything after `hub.async_start()` raises.

`tests/test_hot_reload.py::test_a_late_setup_error_leaves_no_new_entities` covers the first part.

## What this did not check

- **That only one hub is left running.** A second hub would count each robot visit twice. The
  integration's own test asserts one subscribed hub after a rollback, but on the box I only
  checked that entities and the log looked right.
- **A failing rollback.** For example, the old code failing to set up again. Then the action says
  to restart Home Assistant. I didn't stage that in production.
- **Several config entries.** Clowder has one.

## Doing it yourself

1. Back up the integration's folder: `cp -a custom_components/<domain> /config/<domain>.bak`.
2. Break one file, call `<domain>.reload_code`, and check the integration's entities and the log.
3. Restore the file from the backup before the next break, so each test starts from working code.
4. At the end, confirm with `diff -r -x __pycache__` that the files match the backup, then call
   `reload_code` once more. It should succeed.
