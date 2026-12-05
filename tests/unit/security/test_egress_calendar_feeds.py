"""`security.calendar_feed_hosts`: the user's own calendar provider may be read, and only read.

No provider but Google's is allowed out of the box, so this setting is the one way another
calendar gets through. Every limit has its negative case here: a write, another port, another
host, a profile without calendars, a profile that may not use the network, and the privacy modes
that allow nothing.
"""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from nox.core.config.security import SecurityConfig
from nox.core.state import PrivacyMode
from nox.security.egress import EgressDenied, EgressGuard
from nox.security.model import Profile
from nox.security.privacy import PrivacyService
from nox.security.profiles import YamlProfileProvider

HOSTS = ("calendar.example.org", "*.timetable.example")


def _guard(profile: Profile, privacy: PrivacyService, **kwargs: object) -> EgressGuard:
    return EgressGuard(
        profile=lambda: profile,
        privacy=privacy,
        calendar_feed_hosts=HOSTS,
        **kwargs,  # type: ignore[arg-type]
    )


def _profile(**changes: object) -> Profile:
    base: dict[str, object] = {
        "id": "companion",
        "rules": [],
        "calendar_feeds": True,
        "egress_allowlist": ["calendar.google.com:443"],
    }
    base.update(changes)
    return Profile.model_validate(base)


@pytest.mark.parametrize("method", ["GET", "HEAD", "get"])
@pytest.mark.parametrize("host", ["calendar.example.org", "school.timetable.example"])
def test_a_listed_calendar_host_may_be_read(
    privacy: PrivacyService, host: str, method: str
) -> None:
    decision = _guard(_profile(), privacy).check(host, 443, method=method)
    assert decision.allowed and decision.rule_id == "user.calendar_feed_hosts"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CONNECT", ""])
def test_nothing_but_reading_gets_through(privacy: PrivacyService, method: str) -> None:
    assert not _guard(_profile(), privacy).check("calendar.example.org", 443, method=method).allowed


@pytest.mark.parametrize("port", [80, 8443, 22])
def test_only_the_https_port(privacy: PrivacyService, port: int) -> None:
    assert not _guard(_profile(), privacy).check("calendar.example.org", port, method="GET").allowed


@pytest.mark.parametrize(
    "host", ["other.example.org", "calendar.example.org.evil.example", "timetable.example"]
)
def test_no_other_host(privacy: PrivacyService, host: str) -> None:
    assert not _guard(_profile(), privacy).check(host, 443, method="GET").allowed


@pytest.mark.parametrize(
    "changes", [{"calendar_feeds": False}, {"cloud_allowed": False}], ids=["no-feeds", "no-cloud"]
)
def test_only_a_profile_with_calendars_and_network(
    privacy: PrivacyService, changes: dict[str, object]
) -> None:
    guard = _guard(_profile(**changes), privacy)
    assert not guard.check("calendar.example.org", 443, method="GET").allowed


def test_a_profile_that_forbids_all_egress_stays_closed(privacy: PrivacyService) -> None:
    guard = _guard(_profile(egress_allowlist=["none"]), privacy)
    assert not guard.check("calendar.example.org", 443, method="GET").allowed


@pytest.mark.parametrize("mode", [PrivacyMode.PRIVATE, PrivacyMode.OFFLINE])
async def test_private_and_offline_block_the_calendar_too(
    privacy: PrivacyService, mode: PrivacyMode
) -> None:
    guard = _guard(_profile(), privacy)
    await privacy.set_mode(mode, by="test")
    assert not guard.check("calendar.example.org", 443, method="GET").allowed


async def test_a_feed_is_fetched_through_the_guard(privacy: PrivacyService) -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        return httpx.Response(200, text="BEGIN:VCALENDAR")

    guard = _guard(_profile(), privacy, transport_factory=lambda: httpx.MockTransport(answer))
    async with guard.client() as client:
        assert (await client.get("https://calendar.example.org/a.ics")).status_code == 200
        with pytest.raises(EgressDenied):
            await client.post("https://calendar.example.org/a.ics", content=b"x")
    assert seen == ["GET"]


@pytest.mark.parametrize(
    ("profile_id", "has_calendars"),
    [
        ("companion", True),
        ("stream", True),
        ("coding", False),
        ("work", False),
        ("research", False),
        ("offline", False),
        ("rocket_league", False),
    ],
)
def test_which_shipped_profiles_have_calendars(
    profiles: YamlProfileProvider, profile_id: str, has_calendars: bool
) -> None:
    assert profiles.get(profile_id).calendar_feeds is has_calendars


@pytest.mark.parametrize("profile_id", ["companion", "stream"])
def test_out_of_the_box_only_google_is_a_calendar_host(
    profiles: YamlProfileProvider, profile_id: str
) -> None:
    assert SecurityConfig().calendar_feed_hosts == []
    assert SecurityConfig().read_only_hosts == []
    calendars = [e for e in profiles.get(profile_id).egress_allowlist if "calendar" in e]
    assert calendars == ["calendar.google.com:443"]


def test_host_names_are_normalised() -> None:
    config = SecurityConfig(calendar_feed_hosts=[" Calendar.Example.ORG. ", "*.example.net"])
    assert config.calendar_feed_hosts == ["calendar.example.org", "*.example.net"]


@pytest.mark.parametrize(
    "entry",
    [
        "*",
        "*.org",
        "localhost",
        "cal*.example.org",
        "https://calendar.example.org",
        "calendar.example.org:443",
        "calendar.example.org/feed.ics",
        "*.*.example.org",
        "",
    ],
)
def test_an_entry_that_is_not_one_provider_is_refused(entry: str) -> None:
    with pytest.raises(ValidationError, match="calendar_feed_hosts"):
        SecurityConfig(calendar_feed_hosts=[entry])
