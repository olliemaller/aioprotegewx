"""End-to-end tests of the bundled client against the fake controller."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import ssl

import aiohttp
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import pytest

from aioprotegewx import (
    PROTOCOL_LEGACY,
    PROTOCOL_POST,
    ProtegeAuthError,
    ProtegeClient,
    ProtegeCommandError,
    ProtegeConnectionError,
    crypto,
    normalise_host,
)
from aioprotegewx import client as client_module
from aioprotegewx.events import (
    EventParser,
    parse_event_reply,
    parse_line,
)
from aioprotegewx.status import parse_areas, parse_inputs

from .fake_controller import FakeController


@pytest.fixture
async def server_factory():
    servers = []

    async def make(controller: FakeController):
        server = TestServer(controller.app, host="127.0.0.1")
        await server.start_server()
        servers.append(server)
        return f"127.0.0.1:{server.port}"

    yield make
    for server in servers:
        await server.close()


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch):
    monkeypatch.setattr(client_module, "RETRY_DELAY", 0)


async def _client(
    host: str, password: str = "secret", **kwargs
) -> tuple[ProtegeClient, aiohttp.ClientSession]:
    session = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
    return ProtegeClient(session, host, "Home Assistant", password, **kwargs), session


@pytest.mark.parametrize("protocol", [PROTOCOL_POST, PROTOCOL_LEGACY])
async def test_auto_detects_protocol_and_reads_status(server_factory, protocol):
    controller = FakeController(protocol=protocol)
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        assert client.protocol == protocol
        assert client.url == f"http://{host}"
        areas = await client.area_status()
        assert set(areas) == {0, 16}
        assert areas[0].flags == {"alarm_activated", "alarms_in_memory"}
        assert areas[16].state == "disarmed"
        assert (await client.list_records("GXT_DOORS_TBL")) == {0: "Front Door", 1: "Gate"}
        events = await client.events()
        assert events[-1].text == "Area Alarm Disarmed By Home Assistant"
    finally:
        await client.close()
        await session.close()
    assert controller.sessions == {}


async def test_wrong_password_raises_once_then_latches(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host, password="wrong")
    try:
        with pytest.raises(ProtegeAuthError):
            await client.login()
        # Later requests must not try again (each failure counts towards lockout).
        with pytest.raises(ProtegeAuthError):
            await client.area_status()
    finally:
        await session.close()
    assert controller.login_failures == 1
    # The half-open session was closed.
    assert controller.sessions == {}


async def test_lockout_seconds_reported(server_factory):
    controller = FakeController()
    controller.lock_out = True
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        with pytest.raises(ProtegeAuthError) as err:
            await client.login()
        assert err.value.lockout_seconds == 120
    finally:
        await session.close()


async def test_dropped_session_is_re_established(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        controller.drop_sessions = True
        doors = await client.door_status()
        assert doors[0].is_locked is True
    finally:
        await client.close()
        await session.close()


async def test_wedged_controller_backs_off_instead_of_storming(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        controller.always_invalid = True
        for _ in range(20):
            with pytest.raises(ProtegeConnectionError):
                await client.area_status()
    finally:
        await session.close()
    # 1 initial login + 1 re-login, then backing off: no login storm.
    assert controller.init_sessions <= 2


async def test_login_cap(server_factory, monkeypatch):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        for _ in range(client_module.MAX_LOGINS_PER_WINDOW):
            await client.login()
        with pytest.raises(ProtegeConnectionError):
            await client.login()
    finally:
        await session.close()
    assert controller.init_sessions == client_module.MAX_LOGINS_PER_WINDOW


async def test_bare_fails_on_relogin_get_a_slow_retry(server_factory):
    """A full session table after a controller restart gets one more try an
    hour later before the password is treated as rejected."""
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        controller.drop_sessions = True
        controller.bare_fail_logins = True
        with pytest.raises(ProtegeConnectionError):  # not a bad password yet
            await client.area_status()
        assert not client.auth_failed
        client.guard.backoff_until = 0
        with pytest.raises(ProtegeConnectionError):  # second bare FAIL: wait an hour
            await client.area_status()
        assert not client.auth_failed
        wait = client.guard.backoff_until - client_module.time.monotonic()
        assert client_module.SLOW_RETRY - 5 < wait <= client_module.SLOW_RETRY
        logins = controller.init_sessions
        with pytest.raises(ProtegeConnectionError):  # still waiting: no login
            await client.area_status()
        assert controller.init_sessions == logins

        client.guard.backoff_until = 0  # the hour is up, and it's still refused
        with pytest.raises(ProtegeAuthError):
            await client.area_status()
        assert client.auth_failed
    finally:
        await session.close()


async def test_slow_retry_that_logs_in_starts_afresh(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        controller.drop_sessions = True
        controller.bare_fail_logins = True
        for _ in range(2):
            client.guard.backoff_until = 0
            with pytest.raises(ProtegeConnectionError):
                await client.area_status()
        controller.bare_fail_logins = False  # the session table has room again
        client.guard.backoff_until = 0
        assert 16 in await client.area_status()
        assert client.guard.bare_fails == 0 and not client.guard.slow_retried
    finally:
        await client.close()
        await session.close()


async def test_undecryptable_reply_logs_in_again(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        controller.garbled_replies = 1
        assert 16 in await client.area_status()
        assert controller.init_sessions == 2  # a fresh session, not a stuck one
    finally:
        await client.close()
        await session.close()


async def test_undecryptable_replies_after_a_fresh_login_back_off(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        controller.garbled_replies = 2
        with pytest.raises(ProtegeConnectionError):
            await client.area_status()
        assert client.guard.backoff_until > 0
    finally:
        await session.close()


@pytest.mark.parametrize("protocol", ["post", "legacy"])
async def test_a_command_that_may_have_run_is_not_sent_again(server_factory, protocol):
    controller = FakeController(protocol=protocol)
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        # The controller unlocks the door, but its reply can't be read.
        controller.garbled_replies = 1
        with pytest.raises(ProtegeConnectionError, match="may have run"):
            await client.unlock_door(0)
        assert len(controller.state.commands) == 1
        assert (await client.door_status())[0].is_locked is False  # logs in again for the read

        # It disarms the area, then the connection drops.
        controller.drop_after_command = True
        with pytest.raises(ProtegeConnectionError):
            await client.disarm_area(16)
        assert len(controller.state.commands) == 2

        # A session it clearly turned away: nothing ran, so log in and send it again.
        controller.drop_sessions = True
        await client.lock_door(0)
        assert len(controller.state.commands) == 3
    finally:
        await client.close()
        await session.close()


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ("", ProtegeConnectionError),
        ("<no response>", ProtegeConnectionError),
        ("k\ufffd\x07~", ProtegeConnectionError),
        ("FAIL", ProtegeCommandError),
    ],
)
async def test_only_a_clear_refusal_is_a_command_error(server_factory, monkeypatch, reply, error):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        monkeypatch.setattr(controller, "_control", lambda *_: reply)
        with pytest.raises(error):
            await client.unlock_door(0)
        assert len(controller.state.commands) == 1
    finally:
        await client.close()
        await session.close()


@pytest.mark.parametrize("step", ["InitSession", "CheckPassword"])
@pytest.mark.parametrize("reply", ["--5", "\u00b2"])
async def test_login_reply_that_is_not_a_number(server_factory, monkeypatch, step, reply):
    controller = FakeController()
    dispatch = controller._dispatch
    monkeypatch.setattr(
        controller,
        "_dispatch",
        lambda body, *rest: reply if f"SubType={step}" in body else dispatch(body, *rest),
    )
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        with pytest.raises(ProtegeConnectionError):
            await client.login()
    finally:
        await client.close()
        await session.close()


async def test_records_skip_ids_that_are_not_numbers(server_factory, monkeypatch):
    controller = FakeController()
    monkeypatch.setattr(controller, "_command", lambda *_: "0=Front Door&--5=x&\u00b2=y")
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        assert await client.list_records("GXT_DOORS_TBL") == {0: "Front Door"}
    finally:
        await client.close()
        await session.close()


async def test_command_failed_8_is_retried(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        controller.retry_replies = 2
        assert 16 in await client.area_status()
    finally:
        await client.close()
        await session.close()


async def test_no_login_after_close(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.login()
        await client.close()
        with pytest.raises(ProtegeConnectionError):
            await client.area_status()
    finally:
        await session.close()
    assert controller.init_sessions == 1


async def test_controls_change_state(server_factory):
    controller = FakeController()
    host = await server_factory(controller)
    client, session = await _client(host)
    try:
        await client.arm_area(16, "stay")
        area = (await client.area_status())[16]
        assert area.state == "armed" and "partial_armed" in area.flags
        await client.unlock_door(1, latched=True)
        door = (await client.door_status())[1]
        assert door.is_locked is False and door.is_latched is True
        await client.set_bypass(3, "permanent")
        assert (await client.input_status())[3].bypass == "permanent"
        await client.set_output(120, True, seconds=10)
        assert (await client.output_status())[120].is_on
        with pytest.raises(ValueError):
            await client.arm_area(16, "stay", force=True)
        with pytest.raises(ValueError):
            await client.set_bypass(3, "sometimes")
    finally:
        await client.close()
        await session.close()
    assert "Command=10" in controller.state.commands[0]


def test_host_normalised():
    assert normalise_host(" http://192.168.1.10:7377/index.htm ") == "192.168.1.10:7377"
    assert normalise_host("HTTPS://192.0.2.10/") == "192.0.2.10"


def test_crypto_round_trip_and_known_hash():
    key = "0123456789ABCDEF"
    assert crypto.decrypt(crypto.encrypt("Area16=128,0,0,0", key), key) == "Area16=128,0,0,0"
    assert crypto.sha1_hex("abc") == "a9993e364706816aba3e25717850c26c9cd0d89d"
    assert crypto.xor_with_seed("A", 1) == "40"


def test_unknown_codes_are_not_reassuring():
    area = parse_areas("Area16=128,999,0,0")[16]
    assert not area.known
    garbage = parse_inputs("Input3=x,0&Input4=2,0")
    assert garbage[3].is_open is None
    assert garbage[4].is_open is True and garbage[4].is_tampered is True


def test_latched_alarm_flag_is_not_an_active_alarm():
    disarmed_with_memory = parse_areas("Area0=128,0,5,0")[0]
    assert not disarmed_with_memory.in_alarm
    armed_alarm = parse_areas("Area16=128,128,1,0")[16]
    assert armed_alarm.in_alarm
    siren = parse_areas("Area16=128,0,2,0")[16]
    assert siren.in_alarm


REAL_LINES = [
    "Sun 25/10/2026 19:21:35 Area Alarm Stay Arming Started By Home Assistant",
    "Sun 25/10/2026 19:21:35 Output Keypad 1 Green LED OFF By Group PG004",
    "Sun 25/10/2026 19:21:06 Input Living Opened",
    "Sun 25/10/2026 19:21:06 Area Alarm Failure To ARM By Home Assistant",
    "Sun 25/10/2026 19:21:32 Area Alarm Instant Armed By Home Assistant",
    "Sun 25/10/2026 15:34:50 User Jane Citizen Entry Granted Front Door Using User By Pin",
    "Sun 25/10/2026 15:34:50 Door Gate Unlocked By Door Front Door",
    "Sun 25/10/2026 18:38:56 Trouble Input System Restarted Opened",
    "Sun 25/10/2026 18:38:47 System Power Up",
]


def test_event_parsing_of_real_lines():
    parser = EventParser(
        ["Alarm", "System Area"], ["Front Door", "Gate"], ["Living"], ["System Restarted"]
    )
    parsed = [parser.parse(parse_line(line)) for line in REAL_LINES]
    summary = [(p.kind, p.subject, p.event_type, p.by, p.mode) for p in parsed]
    assert summary == [
        ("area", "Alarm", "arming_started", "Home Assistant", "stay"),
        ("noise", None, "other", None, None),
        ("input", "Living", "opened", None, None),
        ("area", "Alarm", "failed_to_arm", "Home Assistant", None),
        ("area", "Alarm", "armed", "Home Assistant", "instant"),
        ("access", "Front Door", "access_granted", "Jane Citizen", None),
        ("door", "Gate", "unlocked", "Door Front Door", None),
        ("trouble", "System Restarted", "trouble", None, None),
        ("system", None, "power_up", None, None),
    ]
    assert parsed[5].method == "pin"


def test_event_pages_sorted_by_time():
    reply = "&".join(f"Event{i}={line}&EventCodes{i}=1" for i, line in enumerate(REAL_LINES))
    times = [e.time for e in parse_event_reply(reply)]
    assert times == sorted(times)


def _self_signed_context(tmp_path) -> ssl.SSLContext:
    """A server TLS context with a fresh self-signed certificate, as controllers ship."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "protege-wx")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(cert_file, key_file)
    return context


@pytest.mark.parametrize("protocol", [PROTOCOL_POST, PROTOCOL_LEGACY])
async def test_https_with_self_signed_certificate(tmp_path, protocol):
    controller = FakeController(protocol=protocol)
    server = TestServer(controller.app, host="127.0.0.1")
    await server.start_server(ssl=_self_signed_context(tmp_path))
    host = f"https://127.0.0.1:{server.port}/"
    try:
        client, session = await _client(host)
        try:
            assert client.host == f"127.0.0.1:{server.port}"
            assert client.url == f"https://127.0.0.1:{server.port}"
            await client.login()
            assert client.protocol == protocol
            assert (await client.area_status())[16].state == "disarmed"
        finally:
            await client.close()
            await session.close()
        assert controller.sessions == {}

        # Checking the certificate is opt-in, and a self-signed one fails it.
        client, session = await _client(host, verify_ssl=True)
        try:
            with pytest.raises(ProtegeConnectionError):
                await client.login()
            assert controller.sessions == {}
        finally:
            await client.close()
            await session.close()
    finally:
        await server.close()
