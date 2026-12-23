# Changelog

## Unreleased

- Security: a command (unlock, lock, disarm, arm, bypass, output...) is no longer sent a second time when it may already have run: after a reply that doesn't decrypt or, with the older GET protocol, a connection that drops part-way. It raises `ProtegeConnectionError` instead, so check the status before trying again. A command is still sent again after a login when the controller clearly turned the session away, and reads are repeated as before.
- Changed: an empty, `<no response>` or garbled reply to a command raises `ProtegeConnectionError` (it may have run). `ProtegeCommandError` now always means the controller refused it.
- Fixed: a garbled number from the controller (such as `--5` or `²`) in a login reply raises `ProtegeConnectionError` instead of `ValueError`, and one in a record or event list is skipped instead of failing the whole list.

## 0.1.7

- New: `disarm_all(area)` disarms an area and its 24-hour part; `set_24_hour(area, armed)` arms or disarms only the 24-hour part.
- New: `lockdown_door(door, mode)` puts a door in lockdown (`entry`, `exit`, `both` or `full`) or clears it (`clear`), and `reset_door_duress(door)` resets a door duress alarm. These are the controller's own door commands, so a lockdown shows on its keypads and in its event log.

## 0.1.6

- New: HTTPS. Start the address with `https://` for a controller whose web interface is HTTPS-only. The certificate isn't checked by default, because controllers ship with a self-signed one; pass `verify_ssl=True` (or `--verify-ssl` on the command line) to check it. Plain HTTP works as before.
- New: `ProtegeClient.url`, the controller's address with its scheme.

## 0.1.5

- Fixed: a reply that doesn't decrypt (for example after the controller restarts) is treated as an expired session, so the client logs in again once. Before, it kept the old session key and every request failed until the client was recreated.
- Changed: after two bare `FAIL` login replies in a row with credentials that worked before, the client waits an hour and tries once more before latching an authentication failure. A session table still full after a controller restart no longer needs the password re-entered.
- CI: actions are pinned by commit, checkouts don't keep the token, and Dependabot keeps the pins current.

## 0.1.4

Released 7 December 2026. Security update.

- Needs aiohttp 3.12.14 or later and cryptography 44.0.1 or later: earlier releases have published CVEs.
- Release workflow: the PyPI publish action is pinned to a commit, and the workflow token is read-only by default.

## 0.1.3

Released 30 November 2026.

- README: new logo and light/dark banner; licence file copyright lines fixed. No code changes.

## 0.1.2

Released 2026-11-24.

- Changed: `set_bypass` raises `ValueError` for an unknown mode, as `arm_area` does, instead of `KeyError`.
- New: the command-line tool reads the password from the `PROTEGE_PASSWORD` environment variable, or asks for it, when `--password` isn't given. `--password` still works, but it shows in your shell history.
- README: badges, and a warning about passwords on the command line.
- CI: `actions/checkout` v5.

## 0.1.1

Released 2026-11-22.

- Fixed: on a controller set to month/day dates, event times from the 1st to the 12th of a month were read as day/month (4 March became 3 April). The weekday the controller prints in front of each event now decides which it is.

## 0.1.0

Released 2026-11-20.

First release, moved out of the [ICT Protege WX integration for Home Assistant](https://github.com/olliemaller/ha-protege-wx) so it can be used on its own.

- `ProtegeClient`: login (both web protocol versions, auto-detected), status for areas, doors, inputs, trouble inputs and outputs, controls, event log, health values and troubles, with `LoginGuard` limits that protect the controller.
- `EventParser`: event log lines into kind, subject, type, user and method.
- Fixed: when two names overlap (doors "Front" and "Front Door"), an event for the longer one is no longer matched to the shorter.
- `aioprotegewx` command-line tool: `status`, `events`.
- Fully typed (`mypy --strict`), 97% test coverage.
