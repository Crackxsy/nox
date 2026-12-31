"""A stand-in for `claude -p --input-format stream-json`: same lines in, same lines out.

Driven by environment variables so a test can shape it:
FAKE_LOG          JSONL file every received message is appended to (plus `pid`/`child` lines)
FAKE_INIT_DELAY   seconds the `initialize` control request takes
FAKE_CHILD        "1": start a long-lived child process at `initialize`, like the MCP bridge
FAKE_DELTA_DELAY  seconds between text deltas (a slow answer, for barge-in and kill tests)
FAKE_FAIL_INIT    "1": the `initialize` control request ends the process (a changed protocol)
FAKE_SLOW_EXIT    seconds to wait after stdin closes before exiting
A user message containing "LIMITNOW" is refused by a used-up plan limit before any text,
"LIMITLATE" after the first words (`FAKE_RESET`: when the limit resets, Unix seconds).
A user message containing "TOOL" is answered with text, a tool_use block, then more text;
"SEARCH" makes seven WebSearch calls; "SLOW" keeps writing until interrupted; "OVERAGE" reports
billed extra usage and then does not react to anything. "THINK" says nothing and "PAUSE" says
"Halb", then both wait for an interrupt and end with the result line (an error one with "FEHLER").
Without `--input-format` it behaves like a one-shot `claude -p` and answers "Einmal."
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time

LOG = os.environ.get("FAKE_LOG", "")
COST_PER_TURN = 0.01


def log(entry: dict[str, object]) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")


_WRITE = threading.Lock()
_INTERRUPTED = threading.Event()


def out(entry: dict[str, object]) -> None:
    with _WRITE:
        sys.stdout.write(json.dumps(entry) + "\n")
        sys.stdout.flush()


def _reader(inbox: queue.Queue[dict[str, object] | None]) -> None:
    """Interrupts are handled here at once, even while the main loop is mid-answer."""
    for raw in sys.stdin:
        message = json.loads(raw)
        request = message.get("request") if message.get("type") == "control_request" else None
        if isinstance(request, dict) and request.get("subtype") == "interrupt":
            log({"in": message})
            _INTERRUPTED.set()
            out(
                {
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": message["request_id"]},
                }
            )
            continue
        inbox.put(message)
    inbox.put(None)


def delta(text: str) -> None:
    out(
        {
            "type": "stream_event",
            "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}},
        }
    )


LIMIT_SENTENCE = "You've hit your limit · resets 11pm (Europe/Berlin)"


def synthetic_limit_message() -> dict[str, object]:
    """What the real CLI writes when a plan limit refuses a request: a message of its own, from the
    model `<synthetic>`, flagged as an API error - not something a model said."""
    return {
        "type": "assistant",
        "message": {
            "model": "<synthetic>",
            "role": "assistant",
            "content": [{"type": "text", "text": LIMIT_SENTENCE}],
        },
        "error": "rate_limit",
        "isApiErrorMessage": True,
    }


def refuse_by_limit() -> None:
    """The plan limit refuses the turn: the status event (unless `FAKE_NO_EVENT`), the CLI's own
    sentence, then an error result."""
    if not os.environ.get("FAKE_NO_EVENT"):
        out(
            {
                "type": "rate_limit_event",
                "rate_limit_info": {
                    "status": "rejected",
                    "rateLimitType": "five_hour",
                    "resetsAt": float(os.environ.get("FAKE_RESET", "0")),
                },
            }
        )
    out(synthetic_limit_message())
    out(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": LIMIT_SENTENCE,
            "usage": {},
        }
    )


def one_shot() -> None:
    log({"pid": os.getpid(), "one_shot": sys.stdin.read()[-200:]})
    out({"type": "system", "subtype": "init", "model": "default", "session_id": "o"})
    delta("Einmal.")
    out({"type": "result", "subtype": "success", "is_error": False, "result": "", "usage": {}})


def main() -> None:
    # The real CLI speaks UTF-8 on its pipes whatever the console code page is.
    sys.stdin.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    if "--version" in sys.argv:
        print("9.9.9 (fake)")
        return
    if "auth" in sys.argv:
        print(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
        return
    if "--input-format" not in sys.argv:
        one_shot()
        return
    model = next((a for i, a in enumerate(sys.argv) if sys.argv[i - 1] == "--model"), "default")
    log({"pid": os.getpid(), "model": model, "argv": sys.argv[1:]})
    turns = 0
    inbox: queue.Queue[dict[str, object] | None] = queue.Queue()
    threading.Thread(target=_reader, args=(inbox,), daemon=True).start()
    while True:
        message = inbox.get()
        if message is None:
            time.sleep(float(os.environ.get("FAKE_SLOW_EXIT", "0")))
            return
        log({"in": message})
        if message.get("type") == "control_request":
            request = message["request"]
            assert isinstance(request, dict)
            if request.get("subtype") == "initialize":
                if os.environ.get("FAKE_FAIL_INIT") == "1":
                    sys.stderr.write("fake-cli: unknown control request subtype initialize\n")
                    sys.stderr.flush()
                    return
                if os.environ.get("FAKE_CHILD") == "1":
                    child = subprocess.Popen(  # noqa: S603 - fixed argv
                        [sys.executable, "-c", "import time; time.sleep(600)"]
                    )
                    log({"child": child.pid})
                time.sleep(float(os.environ.get("FAKE_INIT_DELAY", "0")))
            if request.get("subtype") == "set_model":
                model = request["model"]
                log({"model": model})
            out(
                {
                    "type": "control_response",
                    "response": {"subtype": "success", "request_id": message["request_id"]},
                }
            )
            continue
        turns += 1
        _INTERRUPTED.clear()
        body = message["message"]
        assert isinstance(body, dict)
        content = str(body["content"])
        out({"type": "system", "subtype": "init", "model": model, "session_id": "s"})
        if "OVERAGE" in content:
            # The plan is used up and the CLI carries on as billed extra usage; it ignores the
            # interrupt, so only ending the process stops the cost.
            out(
                {
                    "type": "rate_limit_event",
                    "rate_limit_info": {"status": "allowed", "isUsingOverage": True},
                }
            )
            time.sleep(600)
        if "LIMITNOW" in content:
            refuse_by_limit()
            continue
        if "THINK" in content or "PAUSE" in content:
            if "PAUSE" in content:
                delta("Halb")
            if _INTERRUPTED.wait(30):
                failed = "FEHLER" in content
                out(
                    {
                        "type": "result",
                        "subtype": "error_during_execution" if failed else "success",
                        "is_error": failed,
                        "result": "",
                        "usage": {"input_tokens": 3, "output_tokens": 1},
                    }
                )
            continue
        words = ["Hallo", " Welt."]
        for word in words:
            delta(word)
            time.sleep(float(os.environ.get("FAKE_DELTA_DELAY", "0")))
        if "LIMITLATE" in content:
            refuse_by_limit()
            continue
        if "TOOL" in content:
            out(
                {
                    "type": "stream_event",
                    "event": {
                        "type": "content_block_start",
                        "content_block": {"type": "tool_use", "name": "mcp__nox__home-light"},
                    },
                }
            )
            delta("Erledigt.")
        if "EXPENSIVE" in content:
            # Agent steps with large prompts, until interrupted (at most 20).
            for _ in range(20):
                if _INTERRUPTED.is_set():
                    break
                out(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "message_start",
                            "message": {
                                "model": "claude-sonnet-5-5",
                                "usage": {"input_tokens": 40000, "output_tokens": 1},
                            },
                        },
                    }
                )
                delta(" Schritt.")
                out(
                    {
                        "type": "stream_event",
                        "event": {"type": "message_delta", "usage": {"output_tokens": 500}},
                    }
                )
                time.sleep(0.05)
        if "SEARCH" in content:
            for _ in range(7):
                if _INTERRUPTED.is_set():
                    break
                out(
                    {
                        "type": "stream_event",
                        "event": {
                            "type": "content_block_start",
                            "content_block": {"type": "tool_use", "name": "WebSearch"},
                        },
                    }
                )
                time.sleep(0.05)
        if "SLOW" in content:
            for _ in range(200):
                if _INTERRUPTED.is_set():
                    break
                delta(" weiter")
                time.sleep(0.05)
        out(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "",
                "total_cost_usd": COST_PER_TURN * turns,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }
        )


if __name__ == "__main__":
    main()
