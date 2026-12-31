"""The `desktop.*` tools: what is running, what is open, and the four things Nox may change.

A model does not know window handles, so every window tool takes a title fragment instead - and the
interesting case is not one match, it is several. "Close Chrome" with four Chrome windows open does
*not* pick one: it reports the candidates and changes nothing. A guess here closes the wrong window,
and the user cannot tell that a guess was made.

A window of a privacy zone is listed without its title and is not found by it: what comes back
from these tools goes to the model.

The pair `desktop.window_close` and `desktop.process_stop` is the other place where the wording is
the safety feature. Closing asks the program, which may still save or refuse; stopping kills it and
loses whatever was unsaved. The descriptions say that in those words, because a model picking the
wrong one of the two costs the user work.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any, Protocol

from pydantic import BaseModel, Field, model_validator

from nox.core.logging import get_logger
from nox.desktop import processes
from nox.desktop.boundary import BoundaryError, check_process
from nox.desktop.effect import (
    IN_A_ROW,
    LOOK_FIRST,
    Baseline,
    Step,
    StepCheck,
    Steps,
    Verdict,
)
from nox.desktop.keyboard import TypingError, TypingInterruptedError, type_text
from nox.desktop.win32 import WindowInfo, WindowProbe, names_nox
from nox.security.model import Risk
from nox.security.privacy import BUILTIN_ZONES, PrivacyService
from nox.tools.registry import ToolRegistry, ToolSpec

log = get_logger(__name__)

__all__ = ["InputGuard", "register_desktop_tools"]

#: Entries one process listing returns. A machine has hundreds; 25 by memory answers every question
#: a person actually asks ("what is eating my RAM", "is Discord running").
PROCESS_LIMIT = 25

GamePids = Callable[[], set[int]]
#: The privacy zone of a window (title, process), or None (`PrivacyService.match_zone`).
ZoneOf = Callable[[str, str], str | None]

HIDDEN_TITLE = "[hidden: privacy]"


class InputGuard(Protocol):
    """The self-approval lock typing shares with computer use (`ComputerUse` implements it).

    Typing is synthetic input like a click: `press_enter` into a dashboard tab whose "Allow"
    button has the focus would answer a confirmation. So typing is refused into any Nox window
    (its processes, and a title naming Nox - the dashboard tab in a browser) and while a Nox
    confirmation waits, and it arms the same lock as a click: for a few seconds after the last
    keystroke the core refuses an "allow" answer and privileged dashboard requests.
    """

    def typing_refusal(
        self,
        pid: int,
        title: str,
        handle: int | None = None,
        *,
        in_front: bool = False,
        press_enter: bool = False,
    ) -> str | None:
        """Why nothing may be typed into this window right now, or None. `in_front`: it is the
        foreground window now, so its focused control is checked too. `press_enter`: the typing
        contains an Enter, so the default button is checked as well."""

    def mark_input(self) -> None:
        """Synthetic input is about to go out (or just went out): arm the confirmation lock."""

    def start_typing(self) -> str | None:
        """Claim the keyboard for one text: why not, or None. Mouse and keys wait meanwhile."""

    def typing_stopped(self) -> str | None:
        """Stop hotkey, kill switch or a stop since `start_typing`: why, or None."""

    def finish_typing(self) -> None:
        """The text is done or given up."""


class _TitleGuard:
    """Without computer use installed: still never type into a window naming Nox."""

    _busy = False

    def start_typing(self) -> str | None:
        if self._busy:
            return "Nox is already typing; wait until it is done"
        self._busy = True
        return None

    def typing_stopped(self) -> str | None:
        return None

    def finish_typing(self) -> None:
        self._busy = False

    def typing_refusal(
        self,
        pid: int,
        title: str,
        handle: int | None = None,
        *,
        in_front: bool = False,
        press_enter: bool = False,
    ) -> str | None:
        del pid, handle, in_front, press_enter
        if names_nox(title):
            return "that is a Nox window; Nox does not type into itself"
        return None

    def mark_input(self) -> None:
        return None


class Empty(BaseModel):
    """No arguments."""


class WindowRef(BaseModel):
    """Which window: a piece of its title, or a handle from a previous listing."""

    title: str = Field(default="", max_length=200)
    handle: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _exactly_one(self) -> WindowRef:
        if bool(self.title.strip()) == bool(self.handle):
            raise ValueError("give either a title fragment or a handle, not both and not neither")
        return self


class ProcessRef(BaseModel):
    pid: int = Field(gt=0)


class TypeInput(WindowRef):
    """`desktop.type_text` - which window, what to type, and whether to press Enter after."""

    text: str = Field(min_length=1, max_length=2000)
    press_enter: bool = False


def _matches(windows: list[WindowInfo], ref: WindowRef, zone_of: ZoneOf) -> list[WindowInfo]:
    if ref.handle:
        return [window for window in windows if window.handle == ref.handle]
    needle = ref.title.strip().lower()
    return [
        window
        for window in windows
        if needle in window.process_name.lower()
        # A protected title answers no question about what it says.
        or (needle in window.title.lower() and zone_of(window.title, window.process_name) is None)
    ]


def _as_dict(window: WindowInfo, zone_of: ZoneOf) -> dict[str, Any]:
    protected = zone_of(window.title, window.process_name) is not None
    return {
        "handle": window.handle,
        "title": HIDDEN_TITLE if protected else window.title,
        "process": window.process_name,
        "pid": window.pid,
        "minimized": window.minimized,
    }


def _one(windows: list[WindowInfo], ref: WindowRef, zone_of: ZoneOf) -> WindowInfo | dict[str, Any]:
    """The single matching window, or the answer to give instead of guessing."""
    found = _matches(windows, ref, zone_of)
    if not found:
        asked = ref.title or ref.handle
        return {"ok": False, "error": f"no open window matches {asked!r}"}
    if len(found) > 1:
        return {
            "ok": False,
            "error": f"{len(found)} windows match; say which one by its handle",
            "candidates": [_as_dict(window, zone_of) for window in found],
        }
    return found[0]


def _build_windows(probe: WindowProbe, game_pids: GamePids, zone_of: ZoneOf) -> ToolSpec:
    async def handler(_payload: dict[str, Any]) -> dict[str, Any]:
        games = game_pids()
        return {
            "ok": True,
            "windows": [
                # The game is marked, not hidden: knowing it is open is observation, which is
                # allowed. Acting on it is what the boundary refuses.
                {**_as_dict(window, zone_of), "is_game": window.pid in games}
                for window in probe.windows()
            ],
        }

    return ToolSpec(
        name="desktop.windows",
        description="The open windows: title, program and whether each one is minimised.",
        input_model=Empty,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        handler=handler,
    )


def _build_processes() -> ToolSpec:
    async def handler(_payload: dict[str, Any]) -> dict[str, Any]:
        return await processes.list_processes(limit=PROCESS_LIMIT)

    return ToolSpec(
        name="desktop.processes",
        description=(
            f"The {PROCESS_LIMIT} programs using the most memory, with their process ids. Use this "
            "to find out what is running before suggesting closing anything."
        ),
        input_model=Empty,
        risk=Risk.READ,
        side_effects=False,
        local=True,
        handler=handler,
    )


def _window_action(
    name: str,
    description: str,
    risk: Risk,
    act: Callable[[int], bool],
    probe: WindowProbe,
    game_pids: GamePids,
    *,
    verb: str,
    zone_of: ZoneOf,
) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        ref = WindowRef.model_validate(payload)
        window = _one(probe.windows(), ref, zone_of)
        if isinstance(window, dict):
            return window
        try:
            check_process(window.pid, window.process_name, game_pids=game_pids())
        except BoundaryError as exc:
            log.info("desktop.window_refused", action=name, pid=window.pid, reason=str(exc))
            return {"ok": False, "error": str(exc)}
        worked = act(window.handle)
        return {
            "ok": worked,
            "window": _as_dict(window, zone_of),
            "error": "" if worked else f"Windows did not {verb} that window",
        }

    return ToolSpec(
        name=name,
        description=description,
        input_model=WindowRef,
        risk=risk,
        side_effects=True,
        local=True,
        handler=handler,
        targets=lambda payload: str(payload.get("title") or payload.get("handle") or ""),
    )


def _build_stop(game_pids: GamePids) -> ToolSpec:
    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        return await processes.stop_process(int(payload["pid"]), game_pids=game_pids())

    return ToolSpec(
        name="desktop.process_stop",
        description=(
            "End a program by its process id. Anything unsaved in it is lost, so prefer "
            "desktop.window_close, which asks the program to close. Use this when asking failed."
        ),
        input_model=ProcessRef,
        risk=Risk.HIGH,
        side_effects=True,
        local=True,
        handler=handler,
        targets=lambda payload: str(payload.get("pid") or ""),
    )


def _title_words(title: str) -> list[str]:
    """A title's words without the marks editors add (unsaved, cut off)."""
    words = (
        w.lstrip("*\u25cf\u2022").removesuffix("\u2026").removesuffix("...") for w in title.split()
    )
    return [word for word in words if word]


def _titled_by_typing(before: str, now: str, text: str) -> bool:
    """Whether a title changed only because the program names itself after the first line typed:
    what is new in it is the start of that line. Then the title accepted before typing still says
    what the window is, and the words the user asked Nox to write are not judged as a window."""
    old, new = _title_words(before), _title_words(now)
    shortest = min(len(old), len(new))
    head = 0
    while head < shortest and old[head] == new[head]:
        head += 1
    tail = 0
    while tail < shortest - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    end = len(new) - tail
    added, leading = " ".join(new[head:end]), " ".join(new[:end])
    first = next((" ".join(line.split()) for line in text.splitlines() if line.strip()), "")
    return not added or first.startswith(added) or first.startswith(leading)


#: A text that showed nothing is remembered this long: typing needs no session that would end.
_FORGET_S = 600.0


def _typed_answer(
    answer: dict[str, Any], verdict: Verdict | None, steps: Steps, step: Step, enters: bool
) -> dict[str, Any]:
    """The answer with what was seen (`verdict` None: this device does not look). A text that
    showed nothing counts like a useless click; one with Enter is limited like a click while it
    cannot be checked."""
    if verdict is not None and verdict.stopped:
        error = f"{verdict.stopped}; the text had been sent, its effect was not checked"
        return {**answer, "ok": False, "effect": "unknown", "sent": True, "error": error}
    effect = "unknown" if verdict is None else verdict.effect
    steps.record(step, effect, acts=True, limited=enters, lasts_s=_FORGET_S)
    if verdict is None:
        return answer
    if effect == "changed":
        return {**answer, "effect": "changed", "sent": True}
    if effect == "unknown":
        note = "whether it arrived was not checked"
        return {**answer, "effect": "unknown", "sent": True, "why": verdict.why, "note": note}
    answer = {
        **answer,
        "ok": False,
        "effect": "unchanged",
        "sent": True,
        "error": "the text was sent but nothing visibly changed, though it may have arrived; do "
        "not repeat it - look at the screen again first (screen.capture, then vision.describe)",
    }
    if steps.in_a_row >= IN_A_ROW:
        answer.update(
            give_up=True,
            session_ended=steps.on_worn_out(),
            error=f"{IN_A_ROW} steps in a row had no visible effect; tell the user what you tried",
        )
    return answer


def _build_type(
    probe: WindowProbe,
    game_pids: GamePids,
    guard: InputGuard,
    zone_of: ZoneOf,
    check: StepCheck | None,
    steps: Steps,
) -> ToolSpec:
    """The only tool that synthesises input, and the order of its checks is the safety.

    Refuse while a game runs, then find the window, then the boundary, then take focus and *verify*
    it, and only then type - with `nox.desktop.keyboard` re-reading the foreground one last time
    before the keystrokes go out. Any of those failing means nothing was typed anywhere.
    """

    async def handler(payload: dict[str, Any]) -> dict[str, Any]:
        ref = TypeInput.model_validate(payload)
        games = game_pids()
        if games:
            # First, and before the window is even looked up: the answer "no" must not depend on
            # getting anything else right.
            return {
                "ok": False,
                "error": "a game is running; Nox does not send input anywhere while that is true",
            }
        window = _one(probe.windows(), WindowRef(title=ref.title, handle=ref.handle), zone_of)
        if isinstance(window, dict):
            return window
        try:
            check_process(window.pid, window.process_name, game_pids=games)
        except BoundaryError as exc:
            log.info("desktop.type_refused", pid=window.pid, reason=str(exc))
            return {"ok": False, "error": str(exc)}
        # A line break typed as text is an Enter to many programs.
        enters = ref.press_enter or "\n" in ref.text or "\r" in ref.text
        refusal = guard.typing_refusal(window.pid, window.title, window.handle, press_enter=enters)
        if refusal is not None:
            log.info("desktop.type_refused", pid=window.pid, reason=refusal)
            return {"ok": False, "error": refusal}
        # Which text into which window, as a digest and not the text itself.
        digest = hashlib.sha256(ref.text.encode("utf-8", "surrogatepass")).hexdigest()
        step: Step = ("type", str(window.handle), digest)
        refusal = steps.refusal(step, acts=True)
        if refusal:
            answer = {"ok": False, "sent": False, "error": refusal}
            answer["look_first" if refusal == LOOK_FIRST else "give_up"] = True
            return answer
        if not probe.focus(window.handle):
            return {
                "ok": False,
                "error": "that window would not come to the front, so nothing was typed",
            }
        # Again right before the keystrokes: a confirmation can open while focus moves, and only
        # now does the focused control belong to this window.
        refusal = guard.typing_refusal(
            window.pid, window.title, window.handle, in_front=True, press_enter=enters
        )
        if refusal is not None:
            log.info("desktop.type_refused", pid=window.pid, reason=refusal)
            return {"ok": False, "error": refusal}
        busy = guard.start_typing()
        if busy is not None:
            return {"ok": False, "error": busy}

        def interrupt(enter: bool) -> str | None:
            """Asked before every block of the text; the stop key last, nearest to the send."""
            if game_pids():
                return "a game is running; Nox does not send input anywhere while that is true"
            now = next((w for w in probe.windows() if w.handle == window.handle), None)
            if now is None:
                return "that window is gone"
            if now.pid != window.pid:
                return "that window belongs to another program now"
            title = now.title
            if _titled_by_typing(window.title, title, ref.text):
                title = window.title
            reason = guard.typing_refusal(
                now.pid, title, now.handle, in_front=True, press_enter=enter
            )
            if reason is None:
                reason = guard.typing_stopped()
            if reason is None:
                guard.mark_input()
            return reason

        guard.mark_input()
        verdict: Verdict | None = None
        try:
            # After the window came to the front, so that does not count as the text's effect.
            baseline: Baseline | None = None
            if check is not None:
                baseline = await check.before(guard.typing_stopped)
                if baseline.stopped:
                    return {"ok": False, "error": f"{baseline.stopped}; nothing was typed"}
            typed = await type_text(
                ref.text,
                press_enter=ref.press_enter,
                game_running=bool(games),
                expected_window=window.handle,
                interrupt=interrupt,
            )
            if check is not None and baseline is not None:
                verdict = await check.after(baseline, guard.typing_stopped)
        except TypingInterruptedError as exc:
            log.info("desktop.type_stopped", pid=window.pid, reason=str(exc), typed=exc.typed)
            return {"ok": False, "error": str(exc), "characters": exc.typed}
        except TypingError as exc:
            log.info("desktop.type_failed", pid=window.pid, reason=str(exc))
            return {"ok": False, "error": str(exc)}
        finally:
            guard.mark_input()
            guard.finish_typing()
        answer = {"ok": True, "window": _as_dict(window, zone_of), "characters": typed}
        return _typed_answer(answer, verdict, steps, step, enters)

    return ToolSpec(
        name="desktop.type_text",
        description=(
            "Type text into one window, as if the user typed it. It is brought to the front first "
            "and the text goes nowhere else. Letters only - no key combinations - and never while "
            "a game is running."
        ),
        input_model=TypeInput,
        risk=Risk.HIGH,
        side_effects=True,
        local=True,
        handler=handler,
        targets=lambda payload: str(payload.get("title") or payload.get("handle") or ""),
    )


def register_desktop_tools(
    registry: ToolRegistry,
    probe: WindowProbe,
    game_pids: GamePids,
    *,
    input_guard: InputGuard | None = None,
    zone_of: ZoneOf | None = None,
    check: StepCheck | None = None,
    steps: Steps | None = None,
) -> None:
    """Register the `desktop.*` tools. `input_guard` is computer use's self-approval lock;
    `zone_of` the configured privacy zones, the shipped ones without it; `check` looks whether
    typed text had a visible effect, and `steps` counts what had none."""
    zone_of = zone_of or PrivacyService(zones=sorted(BUILTIN_ZONES)).match_zone
    actions = (
        (
            "desktop.window_focus",
            "Bring one window to the front. Says whether it really ended up there.",
            Risk.LOW,
            probe.focus,
            "bring that window to the front",
        ),
        ("desktop.window_minimize", "Minimise one window.", Risk.LOW, probe.minimize, "minimise"),
        (
            "desktop.window_restore",
            "Restore one minimised window without bringing it to the front.",
            Risk.LOW,
            probe.restore,
            "restore",
        ),
        (
            "desktop.window_close",
            (
                "Ask a program to close, the way its X button does - it may still ask to save. "
                "This does not kill it; a true answer means asked, not gone."
            ),
            Risk.MEDIUM,
            probe.close,
            "close",
        ),
    )
    specs = [_build_windows(probe, game_pids, zone_of), _build_processes()]
    specs += [
        _window_action(name, description, risk, act, probe, game_pids, verb=verb, zone_of=zone_of)
        for name, description, risk, act, verb in actions
    ]
    specs.append(_build_stop(game_pids))
    guard = input_guard or _TitleGuard()
    specs.append(_build_type(probe, game_pids, guard, zone_of, check, steps or Steps()))
    for spec in specs:
        registry.register(spec)
    log.info("desktop.tools_registered", count=len(specs))
