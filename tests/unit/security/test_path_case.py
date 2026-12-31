"""Folder limits compare names the way the file system does: `Dokumente` and `dokumente` are two
folders on Linux and one on Windows and macOS."""

from __future__ import annotations

import sys

import pytest

from nox.security.model import Decision, PermissionRequest, ProfileRule, Risk
from nox.security.permissions import rule_matches, under_roots

ALLOWED = "/home/alex/Dokumente"


def request(target: str) -> PermissionRequest:
    return PermissionRequest(
        agent="chat", tool="file", action="read", target=target, risk=Risk.LOW, mode="companion"
    )


def rule(decision: Decision, target: str = f"{ALLOWED}/*") -> ProfileRule:
    return ProfileRule(id="r", tool="file", target=target, decision=decision)


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")


@pytest.mark.parametrize(
    "target",
    [
        "/home/alex/dokumente/brief.txt",
        "/home/alex/DOKUMENTE",
        "/home/Alex/Dokumente/brief.txt",
        "/home/alex/Dokumente/../dokumente/brief.txt",
    ],
)
def test_another_spelling_is_another_folder_on_linux(linux: None, target: str) -> None:
    assert not under_roots(target, [ALLOWED])
    assert not rule_matches(rule(Decision.ALLOW), request(target))


def test_the_folder_itself_stays_inside(linux: None) -> None:
    assert under_roots(f"{ALLOWED}/brief.txt", [ALLOWED])
    assert rule_matches(rule(Decision.ALLOW), request(f"{ALLOWED}/Brief.TXT"))


@pytest.mark.parametrize("decision", [Decision.DENY, Decision.CONFIRM])
def test_a_rule_that_narrows_still_catches_every_spelling(linux: None, decision: Decision) -> None:
    assert rule_matches(rule(decision), request("/home/alex/dokumente/brief.txt"))


@pytest.mark.parametrize(
    ("target", "root"),
    [
        ("C:\\Users\\Alex\\dokumente\\brief.txt", "c:/users/alex/Dokumente"),
        ("\\\\nas\\Ablage\\brief.txt", "//NAS/ablage"),
    ],
)
def test_windows_paths_fold_everywhere(linux: None, target: str, root: str) -> None:
    """A Linux core may look after a Windows node."""
    assert under_roots(target, [root])
    assert rule_matches(rule(Decision.ALLOW, f"{root}/*"), request(target))


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_blind_file_systems_fold(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    assert under_roots("/home/alex/dokumente/brief.txt", [ALLOWED])
    assert rule_matches(rule(Decision.ALLOW), request("/home/alex/dokumente/brief.txt"))
