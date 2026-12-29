"""Model downloads pass the egress guard: the model host and its CDNs, over HTTPS, nothing else."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from nox.voice import models
from nox.voice.models import ModelFile, download_files


def _serve(monkeypatch: pytest.MonkeyPatch, handler: httpx.MockTransport) -> None:
    real = httpx.Client

    def client(**kwargs: object) -> httpx.Client:
        return real(transport=handler, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "Client", client)


@pytest.mark.parametrize(
    ("url", "redirect", "sent"),
    [
        ("https://models.example.org/a", None, []),
        ("http://huggingface.co/a", None, []),
        ("https://huggingface.co/a", "https://elsewhere.example.org/a", ["huggingface.co"]),
    ],
)
def test_another_target_is_never_asked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    redirect: str | None,
    sent: list[str],
) -> None:
    hosts: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if redirect and request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"location": redirect})
        return httpx.Response(200, content=b"x")

    _serve(monkeypatch, httpx.MockTransport(answer))
    out: list[str] = []

    assert download_files(tmp_path, {"a.bin": ModelFile(url, 1)}, echo=out.append) == 1
    assert hosts == sent
    assert not (tmp_path / "a.bin").exists()


def test_the_model_host_may_redirect_to_its_cdn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "huggingface.co":
            return httpx.Response(302, headers={"location": "https://cdn.example.hf.co/a"})
        return httpx.Response(200, content=b"x")

    _serve(monkeypatch, httpx.MockTransport(answer))

    assert download_files(tmp_path, {"a.bin": ModelFile("https://huggingface.co/a", 1)}) == 0
    assert (tmp_path / "a.bin").read_bytes() == b"x"


def test_every_pinned_model_file_comes_from_an_allowed_host() -> None:
    files = [*models.kokoro_files().values(), *models.SUPERTONIC_FILES.values()]
    assert files and all(f.url.startswith("https://huggingface.co/") for f in files)
