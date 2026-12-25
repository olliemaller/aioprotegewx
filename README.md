<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/olliemaller/aioprotegewx/main/images/banner-dark.png">
    <img src="https://raw.githubusercontent.com/olliemaller/aioprotegewx/main/images/banner.png" alt="aioprotegewx" width="100%">
  </picture>
</p>

# aioprotegewx

[![PyPI](https://img.shields.io/pypi/v/aioprotegewx?style=for-the-badge&color=FFFFFF&labelColor=000000)](https://pypi.org/project/aioprotegewx/)
[![Checks](https://img.shields.io/github/actions/workflow/status/olliemaller/aioprotegewx/ci.yml?branch=main&style=for-the-badge&label=checks&labelColor=000000)](https://github.com/olliemaller/aioprotegewx/actions/workflows/ci.yml)
[![Licence](https://img.shields.io/github/license/olliemaller/aioprotegewx?style=for-the-badge&label=licence&color=FFFFFF&labelColor=000000)](https://github.com/olliemaller/aioprotegewx/blob/main/LICENSE)
[![Read the write-up](https://img.shields.io/badge/Read-the%20write--up-FFFFFF?style=for-the-badge&labelColor=000000)](https://maller.com.au/projects/protege-wx/)
[![maller.com.au](https://img.shields.io/badge/Site-maller.com.au-FFFFFF?style=for-the-badge&labelColor=000000)](https://maller.com.au/)

Async Python client for **ICT Protege WX** alarm and access controllers, through the controller's own **web interface**.

ICT's official integration route, the Automation and Control service, needs a paid licence that many WX controllers don't have. Every WX has a web interface, and this library speaks the same encrypted protocol as its pages. If you can log in to the controller in a browser, you can use this.

It powers the [ICT Protege WX integration for Home Assistant](https://github.com/olliemaller/ha-protege-wx).

- Areas: status, arm (away, stay, instant, force), disarm (with or without the 24-hour part), 24-hour part on and off, silence, walk test.
- Doors: lock state and position, lock, unlock (timed or latched), the controller's own lockdown, duress reset.
- Inputs and trouble inputs: open, closed, tamper, short, bypass (temporary or permanent).
- Outputs: on, off, timed.
- Event log pages, parsed into what happened, to what, and who did it.
- Health values (serial number, firmware, voltages) and health troubles.
- Both web protocol versions, detected automatically: **2.3.x** (HTTP POST with a controller session cookie) and older (HTTP GET with a client session).
- HTTP or HTTPS web interfaces, including the self-signed certificate controllers ship with.

Python 3.12 or later.

## Install

```bash
pip install aioprotegewx
```

## Use

Create an **operator** on the controller for your program, with only the permissions it needs. Set its session timeout to about 15 minutes.

```python
import asyncio
import aiohttp
from aioprotegewx import ProtegeClient


async def main() -> None:
    # The controller issues its own session cookie, so give the client a jar that accepts it.
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as session:
        client = ProtegeClient(session, "192.168.1.10:7377", "homeassistant", "password")
        try:
            areas = await client.area_status()
            for rec_id, area in areas.items():
                print(rec_id, area.state, area.in_alarm)
            await client.arm_area(16, "stay")
        finally:
            await client.close()  # logs out


asyncio.run(main())
```

For a web interface on HTTPS, start the address with `https://`, for example `"https://192.0.2.10"`. Controllers ship with a self-signed certificate, so the client doesn't check it unless you pass `verify_ssl=True` (do that if you've installed a certificate your computer trusts).

The client logs in on first use and keeps one session. Unknown or unreadable states come back as `None` or `unknown_<code>`, never as a reassuring *disarmed*, *locked* or *closed*.

## Being gentle with the controller

A controller whose session table filled with abandoned sessions has been seen to stall and reboot, so the client is careful:

- **One session**, logged out by `close()`.
- **Recovers after a controller restart.** A reply that doesn't decrypt means the controller has forgotten the session key (it usually restarted), so the client treats it as an expired session and logs in again once, instead of failing every request until it's recreated.
- **Commands aren't repeated.** If a command's reply is lost or doesn't decrypt, it may already have run, so it isn't sent again: `ProtegeConnectionError` is raised. Check the status before trying again. `ProtegeCommandError` means the controller refused it.
- **Gentle reconnects.** A dropped session is re-established once. If the controller refuses straight away, logins pause for 30 s, doubling up to 10 minutes, and never exceed 6 in 10 minutes. Share one `LoginGuard` between clients for the same controller so restarts can't get round these limits.
- **No operator lockouts.** A password the controller rejects with a count (`FAIL:<n>`) stops all login attempts at once (`auth_failed` stays set). A bare `FAIL` with credentials that worked before may only be a full session table: the client backs off, tries once more an hour after a second one, and only a third in a row stops all attempts. That slow retry means a session table still full after a controller restart doesn't make you enter the password again.

## Command line

```bash
aioprotegewx status 192.168.1.10:7377 --username homeassistant
aioprotegewx events 192.168.1.10:7377 --username homeassistant
```

For HTTPS, use `https://192.0.2.10` as the address; add `--verify-ssl` to check the certificate.

The tool asks for the password. To run it unattended, set the `PROTEGE_PASSWORD` environment variable instead.

> **Warning:** `--password` still works, but the password then shows in your shell history and, while the tool runs, in the process list that other users on the computer can read. Use the prompt or `PROTEGE_PASSWORD` instead.

## Development

```bash
pip install -e ".[test,lint]"
pytest --cov=aioprotegewx
ruff check . && ruff format --check . && mypy
```

Releases are automatic: bump `__version__` in `src/aioprotegewx/__init__.py`, add a `CHANGELOG.md` section, and push to `main`.

## Credits and licence

Protocol work derived from [protege-wx-cli](https://github.com/mitchell-johnson/protege-wx-cli) by Mitchell Johnson (MIT), extended for web interface 2.3.x. [MIT](LICENSE); see [NOTICE](NOTICE).
