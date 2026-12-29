"""Phone chat runs beside the message handler: a command that follows a slow answer acts at once.

The bus delivers one `remote.message` after the other, so whatever the handler awaits holds back
every later message from the phone.
"""

from __future__ import annotations

import asyncio

import pytest

from nox.core.events import E, Event
from nox.core.state import PrivacyMode
from nox.remote.policy import RemoteCommandPolicy, RemoteRateLimiter
from nox.remote.service import MAX_PENDING_CHATS, RemoteService

from .conftest import FakeChannel, FakeKillSwitch, FakePrivacy
from .test_service import msg, pair


class SlowChat:
    """A chat handler that answers only when the test lets it."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.started: list[str] = []
        self.cancelled: list[str] = []

    async def __call__(self, text: str, device_id: str) -> str:
        self.started.append(text)
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled.append(text)
            raise
        return f"Antwort auf: {text}"


@pytest.fixture
def chat() -> SlowChat:
    return SlowChat()


@pytest.fixture
def channel() -> FakeChannel:
    return FakeChannel()


@pytest.fixture
def killswitch() -> FakeKillSwitch:
    return FakeKillSwitch()


@pytest.fixture
def privacy() -> FakePrivacy:
    return FakePrivacy()


@pytest.fixture
async def service(repo, pairing, killswitch, privacy, channel, bus, audit, clock, chat):
    service = RemoteService(
        repo=repo,
        pairing=pairing,
        policy=RemoteCommandPolicy(rate_limiter=RemoteRateLimiter(per_minute=600, burst=50)),
        killswitch=killswitch,
        privacy=privacy,
        send=channel,
        status=dict,
        chat=chat,
        bus=bus,
        audit=audit,
        clock=clock,
    )
    await pair(service, pairing)
    service.start()
    yield service
    service.stop()


async def deliver(bus, text: str, update_id: int) -> None:
    """What the transport's event pump does; it must come back without waiting for an answer."""
    payload = msg(text, update_id=update_id).model_dump()
    event = Event(name=E.REMOTE_MESSAGE, payload=payload, source="plugin:telegram")
    await asyncio.wait_for(bus.publish(event), 1.0)


async def settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


async def test_kill_acts_while_an_answer_is_still_being_written(service, bus, killswitch, chat):
    await deliver(bus, "erzähl mir etwas langes", 2)
    await settle()
    assert chat.started == ["erzähl mir etwas langes"]

    await deliver(bus, "/kill", 3)

    assert killswitch.engaged


async def test_privacy_acts_while_an_answer_is_still_being_written(service, bus, privacy, chat):
    await deliver(bus, "erzähl mir etwas langes", 2)

    await deliver(bus, "/privacy offline", 3)

    assert privacy.mode is PrivacyMode.OFFLINE


async def test_chats_are_answered_one_after_the_other(service, bus, channel, chat):
    await deliver(bus, "eins", 2)
    await deliver(bus, "zwei", 3)
    await settle()
    assert chat.started == ["eins"]

    chat.release.set()
    await asyncio.wait_for(service.wait_idle(), 1.0)

    assert channel.texts[-2:] == ["Antwort auf: eins", "Antwort auf: zwei"]


async def test_kill_drops_the_running_and_the_waiting_chats(service, bus, channel, chat):
    await deliver(bus, "eins", 2)
    await deliver(bus, "zwei", 3)
    await settle()

    await deliver(bus, "/kill", 4)
    chat.release.set()
    await asyncio.wait_for(service.wait_idle(), 1.0)

    assert chat.started == ["eins"]
    assert chat.cancelled == ["eins"]
    assert not [t for t in channel.texts if t.startswith("Antwort auf")]
    assert channel.texts[-1].startswith("Not-Aus aktiv")


async def test_an_unpaired_device_gets_no_pending_answer(service, bus, channel, chat):
    await deliver(bus, "eins", 2)
    await settle()

    await deliver(bus, "/unpair", 3)
    chat.release.set()
    await asyncio.wait_for(service.wait_idle(), 1.0)

    assert not [t for t in channel.texts if t.startswith("Antwort auf")]


async def test_a_device_revoked_on_the_pc_gets_no_pending_answer(
    service, bus, channel, chat, pairing
):
    await deliver(bus, "eins", 2)
    await deliver(bus, "zwei", 3)
    await settle()

    await pairing.revoke(pairing.devices()[0].id, reason="dashboard")
    chat.release.set()
    await asyncio.wait_for(service.wait_idle(), 1.0)

    assert chat.started == ["eins"]
    assert not [t for t in channel.texts if t.startswith("Antwort auf")]


async def test_stop_cancels_pending_chats(service, bus, chat):
    await deliver(bus, "eins", 2)
    await settle()

    service.stop()
    await asyncio.wait_for(service.wait_idle(), 1.0)

    assert chat.cancelled == ["eins"]


async def test_a_turn_cancelled_elsewhere_does_not_end_the_next_chat(
    repo, pairing, killswitch, privacy, channel, bus, audit, clock
):
    async def chat(text: str, device_id: str) -> str:
        if text == "eins":
            raise asyncio.CancelledError("superseded by newer input")
        return f"Antwort auf: {text}"

    service = RemoteService(
        repo=repo,
        pairing=pairing,
        policy=RemoteCommandPolicy(),
        killswitch=killswitch,
        privacy=privacy,
        send=channel,
        status=dict,
        chat=chat,
        bus=bus,
        audit=audit,
        clock=clock,
    )
    await pair(service, pairing)

    await service.handle(msg("eins", update_id=2))
    await service.handle(msg("zwei", update_id=3))
    await asyncio.wait_for(service.wait_idle(), 1.0)

    assert channel.texts[-2:] == ["Antwort abgebrochen.", "Antwort auf: zwei"]


async def test_the_number_of_pending_chats_is_bounded(service, bus, channel, chat):
    for number in range(MAX_PENDING_CHATS + 1):
        await deliver(bus, f"frage {number}", number + 2)

    assert channel.texts[-1].startswith("Zu viele")
    chat.release.set()
    await asyncio.wait_for(service.wait_idle(), 2.0)
    assert len(chat.started) == MAX_PENDING_CHATS


@pytest.mark.parametrize("fails_from", [1, 2])
async def test_a_pairing_that_cannot_be_checked_still_gets_a_reply(
    service, channel, chat, monkeypatch, fails_from: int
) -> None:
    checks = 0

    def still_paired(*_args: object) -> bool:
        nonlocal checks
        checks += 1
        if checks >= fails_from:
            raise OSError("database is locked")
        return True

    monkeypatch.setattr(service, "_still_paired", still_paired)
    chat.release.set()
    before = len(channel.sent)

    await service.handle(msg("Wie spät ist es?", update_id=2))
    await asyncio.gather(*service._chats, return_exceptions=True)

    replies = [str(item) for item in channel.sent[before:]]
    assert len(replies) == 1
    assert "nicht möglich" in replies[0] and "Antwort auf" not in replies[0]
