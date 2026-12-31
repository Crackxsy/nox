"""`browser.*`: a headless Chromium Nox drives itself; it reaches public pages and nothing else.

Read tools (`browser.open`, `browser.read`, `browser.screenshot`) are LOW and allowed; the actions
on a page (`browser.click`, `browser.type`, `browser.submit`) are MEDIUM and confirmed, and a
"remember" is scoped to that one action on that one origin (`site:click@https://example.com`).
`browser.*` is a cloud tool to the permission engine, so PRIVATE and OFFLINE refuse all of it.
What the profile keeps (cookies, cache, site storage) is shown by `browserdata.size` and removed by
`browserdata.delete` (confirmed every time) - local tools, so they work in every privacy mode.

What makes it safe to point at the open web, below the model:

* **Its own browser.** Playwright's Chromium with a persistent profile under Nox's home
  (`<nox home>/browser/profile`), never the user's browser, cookies or saved passwords. Headless:
  no window ever appears. Downloads are refused, service workers blocked, no permission (camera,
  location, notifications) is ever granted.
* **Every byte through NetGuard.** Chromium is started with Nox's loopback egress proxy as its
  only proxy, with the implicit loopback bypass removed (`<-loopback>`). The proxy resolves each
  host itself, judges the *resolved* address with the same `NetGuard` rules as `web.fetch` (no
  loopback, LAN, link-local, cloud metadata or Home Assistant) and dials the address it judged.
  That covers top-level navigations, redirects (each hop is a new request), form submissions,
  subresources, fetch/XHR and WebSockets alike - and DNS rebinding, because Chromium never
  resolves a proxied name itself.
* **A second, earlier check** in a route handler: a navigation whose host resolves anywhere
  private is aborted before it reaches the network, a subresource to a literal private address or
  `localhost` likewise, and every scheme other than http(s)/data/blob/about is refused
  (`file:`, `chrome:` ...). Playwright does not route the hops of a server redirect, so those are
  the proxy's alone - and after every navigation the page's final URL is judged once more: a page
  that ended up on a forbidden host (the proxy's refusal page) is reported as blocked and left.
* **WebRTC** is the one way a page can open sockets past a proxy (UDP); it is switched off by
  Chromium flags and the page's `RTCPeerConnection` is removed before any script runs.
* Page actions are Playwright calls *inside* the headless page (DevTools protocol). Nothing here
  synthesises OS-level keyboard or mouse input; the user's desktop and any running game are
  untouched.
* An action names the `origin` it means to act on, and is refused when the page is not on that
  origin any more - a confirmation for `https://shop.example` never clicks on a page a script has
  since navigated elsewhere.
* Page text comes back truncated, and as a tool result it reaches the model as untrusted data
  (`[[DATA source=tool:browser.read]]`) that taints the turn: after it, a remembered grant above
  LOW asks again.

Limits, stated honestly: a page can still make Chromium contact *public* hosts of its choosing
(that is what browsing is); a proxied plain-HTTP request may reuse a vetted connection for another
host name on the same public address; and when Playwright or its Chromium is missing - a Pi
without `playwright install chromium` - the tools say so instead of pretending.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import re
import shutil
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from nox.core.logging import get_logger
from nox.hands.capture_files import CaptureFolderError, capture_files, protected_folder
from nox.sandbox.netguard import BlockedAddress, NetGuard, resolve_all
from nox.sandbox.proxy import EgressProxy, Resolver, StreamPair
from nox.security.model import Risk
from nox.security.reserved import untrusted_text
from nox.tools.registry import ToolRegistry, ToolSpec

log = get_logger(__name__)

__all__ = [
    "BrowserSession",
    "BrowserSettings",
    "judge_request",
    "page_origin",
    "register_browser_data_tools",
    "register_browser_tools",
]

#: Chromium switches: no WebRTC sockets outside the proxy, no background networking of its own.
CHROMIUM_ARGS: tuple[str, ...] = (
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-sync",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-features=DnsOverHttps,MediaRouter,OptimizationHints,Translate",
)
#: Runs before any page script: no peer connections at all.
_NO_WEBRTC = """
for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel']) {
  try {
    Object.defineProperty(window, name, { value: undefined, configurable: false });
  } catch (e) {}
}
"""
_PASSIVE_SCHEMES = frozenset({"data", "blob", "about"})
#: One page action, done in a single in-page evaluation that first asserts the page's origin.
#: JavaScript in a page runs to completion, so nothing can navigate between the check and the
#: act: either the page is still on the confirmed origin and the action happens there, or it
#: throws and nothing happens. (A Playwright `click()`/`fill()` after a separate origin check
#: could land on a page a script had navigated to in between.)
#: Whether an element takes a secret, judged by what it is. The selector that found it is the
#: model's wording and proves nothing.
_ELEMENT_IS_MASKED_JS = """
(el) => el instanceof HTMLInputElement && (el.type === 'password' ||
  (el.getAttribute('autocomplete') || '').toLowerCase().split(' ').some((token) =>
    ['current-password', 'new-password', 'one-time-code', 'cc-number', 'cc-csc'].includes(token)))
"""

_ACT_JS = (
    """
(el, [action, origin, text, secretOnly]) => {
  if (!el.isConnected) {
    throw new Error('nox-element-gone');
  }
  if (window.location.origin !== origin) {
    throw new Error('nox-origin-mismatch:' + window.location.origin);
  }
  const isMaskedInput = """
    + _ELEMENT_IS_MASKED_JS.strip()
    + """;
  if (secretOnly && !isMaskedInput(el)) {
    throw new Error('nox-field-changed');
  }
  if (action === 'click') {
    el.click();
  } else if (action === 'type') {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
      : el instanceof HTMLInputElement ? HTMLInputElement.prototype : null;
    el.focus();
    if (proto) {
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, text);
    } else if (el.isContentEditable) {
      el.textContent = text;
    } else {
      throw new Error('not a text field');
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  } else if (action === 'submit') {
    const form = el.tagName === 'FORM' ? el : (el.form || el.closest('form'));
    if (!form) { throw new Error('no form for this element'); }
    form.requestSubmit();
  } else {
    throw new Error('unknown action');
  }
}
"""
)


#: What `browser.read` numbers, so that nobody has to guess a CSS selector.
_ELEMENTS = (
    "input:not([type=hidden]), textarea, select, button, summary, "
    "[role=button], [contenteditable=true]"
)
#: Looked at, and listed, at most.
_MAX_LOOKED_AT = 200
_MAX_ELEMENTS = 60
_MAX_LABEL = 80

#: What an element is called, never what was typed into it.
_DESCRIBE_JS = r"""
(el) => {
  const tag = el.tagName.toLowerCase();
  const type = (el.getAttribute('type') || (tag === 'input' ? 'text' : '')).toLowerCase();
  const pressed = tag === 'input' && ['submit', 'button', 'reset'].includes(type);
  const kind = tag === 'button' || pressed || el.getAttribute('role') === 'button' ? 'button'
    : tag === 'input' ? type : tag;
  const named = el.labels && el.labels.length ? el.labels[0].innerText : '';
  const face = pressed ? el.value : kind === 'button' || tag === 'summary' ? el.innerText : '';
  const seen = (face || named || el.getAttribute('placeholder') || '').replace(/\s+/g, ' ').trim();
  const aria = (el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
  const label = seen || aria || el.getAttribute('title') || el.getAttribute('name') || el.id || '';
  return {kind, label: label.trim(), aria};
}
"""
#: A selector that stands for an element of one listing: `element:<listing>:<number>`.
_MARK = re.compile(r"element:(\d+):(\d+)")


def _is_numbered(selector: str) -> bool:
    """A number from `browser.read` (no CSS selector starts with a digit) or its bound form."""
    return selector.strip().isdecimal() or _MARK.fullmatch(selector) is not None


@dataclass(frozen=True, slots=True)
class BrowserSettings:
    enabled: bool = True
    profile_dir: str = ""
    screenshots_dir: str = ""
    #: The folder of Nox's own data the screenshots live in; nothing below it may be a link.
    screenshots_within: str = ""
    max_text_chars: int = 20_000
    navigation_timeout_s: float = 20.0
    keep_screenshots: int = 50


def page_origin(url: str) -> str:
    """`scheme://host[:port]` for an http(s) URL (default port dropped), else ""."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return ""
    try:
        port = parts.port
    except ValueError:
        return ""
    host = parts.hostname.lower().rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    default = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" if port in (None, default) else f"{scheme}://{host}:{port}"


def _literal_reason(host: str, guard: NetGuard) -> str | None:
    """A reason to refuse `host` without resolving it: a private literal IP, or a local name."""
    name = host.strip("[]").lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return "loopback name"
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return None
    try:
        guard.check_addresses(name, [ip])
    except BlockedAddress as blocked:
        return blocked.reason
    return None


async def judge_request(
    url: str, *, navigation: bool, guard: NetGuard, resolver: Resolver = resolve_all
) -> str | None:
    """Why the browser must not make this request, or None. The route handler's check.

    A navigation (top-level or frame, including each redirect hop the page itself follows) is
    resolved and judged by address; a subresource is judged on its literal host here and by
    address in the proxy, which sees every connection anyway.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme in _PASSIVE_SCHEMES:
        return None
    if scheme not in ("http", "https"):
        return f"scheme {scheme!r} is not allowed"
    host = parts.hostname or ""
    if not host:
        return "no host"
    if host.lower().rstrip(".") in guard.blocked_hosts:
        return "explicitly blocked host"
    literal = _literal_reason(host, guard)
    if literal is not None:
        return literal
    if not navigation:
        return None
    try:
        port = parts.port or (443 if scheme == "https" else 80)
        addresses = await asyncio.to_thread(resolver, host, port)
        guard.check_addresses(host, addresses)
    except BlockedAddress as blocked:
        return blocked.reason
    except (OSError, ValueError) as exc:
        return f"cannot resolve: {type(exc).__name__}"
    return None


Launcher = Callable[["BrowserSession", int], Awaitable[Any]]


class BrowserSession:
    """One headless Chromium, started on first use, with one page Nox works in."""

    def __init__(
        self,
        settings: Callable[[], BrowserSettings],
        guard: NetGuard,
        *,
        resolver: Resolver = resolve_all,
        open_connection: Callable[[str, int], Awaitable[StreamPair]] | None = None,
    ) -> None:
        self._settings = settings
        self._guard = guard
        self._resolver = resolver
        self._open_connection = open_connection
        self._lock = asyncio.Lock()
        self._pw: Any = None
        self._context: Any = None
        self._page: Any = None
        #: The elements the last `read` numbered, and which listing that was.
        self._marks: list[tuple[Any, str]] = []
        self._listing = 0
        self._proxy: EgressProxy | None = None
        #: Requests the guards refused since the last navigation began (url, reason).
        self.blocked: list[tuple[str, str]] = []

    # -- availability -------------------------------------------------------------------------

    @staticmethod
    def availability() -> tuple[bool, str]:
        """Whether Playwright and its Chromium are installed here, without starting anything."""
        import importlib.util

        if importlib.util.find_spec("playwright") is None:
            return False, "Playwright is not installed (pip extra `browser`)"
        return True, ""

    async def use_network(
        self,
        *,
        resolver: Resolver,
        open_connection: Callable[[str, int], Awaitable[StreamPair]],
    ) -> None:
        """Point the browser at another network - a test world's fake web. Every connection the
        proxy approves is then dialed through `open_connection`; NetGuard still judges each
        resolved address first. A running browser is closed so the next call starts on it."""
        await self.close()
        self._resolver = resolver
        self._open_connection = open_connection

    @property
    def current_url(self) -> str:
        return str(self._page.url) if self._page is not None else ""

    # -- what the profile keeps -------------------------------------------------------------------

    async def stored_bytes(self) -> int:
        """Size of the profile and of what an interrupted deletion left of one."""
        return await asyncio.to_thread(_profile_bytes, self._settings().profile_dir)

    async def delete_data(self) -> int:
        """Delete cookies, cache and site storage - the whole profile; the bytes freed. Waits for
        the page action that runs. The folder is moved aside first, so a browser started meanwhile
        gets a new, empty one, also when this call is cancelled. OSError when something stays."""
        async with self._lock:
            profile = _own_profile(self._settings().profile_dir)
            await self.close()
            size = await self.stored_bytes()
            await asyncio.to_thread(_delete_profile, profile)
            return size

    # -- lifecycle ------------------------------------------------------------------------------

    async def _ensure(self) -> Any:
        if self._page is not None and not self._page.is_closed():
            return self._page
        if self._context is None:
            await self._launch()
        pages = [p for p in self._context.pages if not p.is_closed()]
        self._page = pages[0] if pages else await self._context.new_page()
        return self._page

    async def _launch(self) -> None:
        cfg = self._settings()
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise BrowserUnavailable("Playwright is not installed (pip extra `browser`)") from exc
        profile = Path(cfg.profile_dir)
        await asyncio.to_thread(profile.mkdir, parents=True, exist_ok=True)
        proxy = EgressProxy(
            allow=("*:*",),
            guard=self._guard,
            resolver=self._resolver,
            open_connection=self._open_connection,
            forward_plain_http=True,
            # A loopback proxy is reachable by every local program; without its secret, which
            # only this browser gets, it answers 407 and serves no one else.
            credentials=EgressProxy.new_credentials(),
        )
        pw = None
        try:
            port = await proxy.start()
            user, password = proxy.credentials or ("", "")
            pw = await async_playwright().start()
            context = await pw.chromium.launch_persistent_context(
                str(profile),
                headless=True,  # never a visible window, not even as an option
                proxy={
                    "server": f"http://127.0.0.1:{port}",
                    "bypass": "<-loopback>",
                    "username": user,
                    "password": password,
                },
                accept_downloads=False,
                service_workers="block",
                permissions=[],
                args=list(CHROMIUM_ARGS),
            )
            await context.route("**/*", self._on_route)
            await context.add_init_script(_NO_WEBRTC)
            context.set_default_timeout(cfg.navigation_timeout_s * 1000)
        except BaseException as exc:  # also a cancelled start: nothing of it stays up
            try:
                if pw is not None:
                    await pw.stop()
            finally:
                await proxy.stop()
            if not isinstance(exc, Exception):
                raise
            raise BrowserUnavailable(
                f"Chromium could not start ({type(exc).__name__}); run `playwright install "
                "chromium`"
            ) from exc
        self._pw, self._context, self._proxy = pw, context, proxy
        log.info("browser.started", proxy_port=port)

    async def close(self) -> None:
        context, pw, proxy = self._context, self._pw, self._proxy
        self._context = self._pw = self._page = self._proxy = None
        # Each step runs even when the one before it is cancelled (the kill switch bounds its
        # hooks): a driver or proxy that nothing holds any more must not stay up.
        try:
            if context is not None:
                with contextlib.suppress(Exception):
                    await context.close()
        finally:
            try:
                if pw is not None:
                    with contextlib.suppress(Exception):
                        await pw.stop()
            finally:
                if proxy is not None:
                    await proxy.stop()

    async def _on_route(self, route: Any, request: Any) -> None:
        url = str(request.url)
        reason = await judge_request(
            url,
            navigation=bool(request.is_navigation_request()),
            guard=self._guard,
            resolver=self._resolver,
        )
        if reason is None:
            await route.continue_()
            return
        self.blocked.append((url, reason))
        log.warning("browser.request_blocked", host=urlsplit(url).hostname or "", reason=reason)
        await route.abort("blockedbyclient")

    # -- tools ----------------------------------------------------------------------------------

    async def open(self, url: str) -> dict[str, Any]:
        reason = await judge_request(
            url, navigation=True, guard=self._guard, resolver=self._resolver
        )
        if reason is not None:
            return {"ok": False, "error": "browser.blocked", "detail": reason}
        async with self._lock:
            page = await self._ensure()
            self.blocked.clear()
            self._forget()  # the numbers belong to the page that goes away
            try:
                response = await page.goto(url, wait_until="domcontentloaded")
            except Exception as exc:  # noqa: BLE001 - Playwright raises its own Error types
                return self._navigation_error(exc)
            landed = await self._judge_landing(page)
            if landed is not None:
                return landed
            return {
                "ok": True,
                "url": page.url,
                "status": response.status if response is not None else None,
                "title": await page.title(),
            }

    async def _number(self, page: Any) -> list[dict[str, Any]]:
        """Number the visible fields and buttons; the numbers hold until the next listing."""
        self._forget()
        listed: list[dict[str, Any]] = []
        for element in (await page.query_selector_all(_ELEMENTS))[:_MAX_LOOKED_AT]:
            if len(self._marks) >= _MAX_ELEMENTS:
                break
            if not await element.is_visible():
                continue
            found = await element.evaluate(_DESCRIBE_JS)
            label = untrusted_text(found["label"], _MAX_LABEL)
            # What the page calls it for screen readers is page text too: both are named, so
            # that neither can stand in for the other in the question.
            aria = untrusted_text(found["aria"], _MAX_LABEL)
            if aria and aria.casefold() != label.casefold():
                label = f"{label} (aria-label: {aria})"
            self._marks.append((element, label))
            listed.append({"n": len(self._marks), "kind": str(found["kind"])[:20], "label": label})
        return listed

    def _forget(self) -> None:
        self._marks = []
        self._listing += 1

    def mark(self, selector: str) -> tuple[str, str] | None:
        """The selector and name of the element a number, or an `element:` selector, stands for
        in the current listing."""
        wanted = selector.strip()
        if wanted.isdecimal():
            wanted = f"element:{self._listing}:{int(wanted)}"
        found = _MARK.fullmatch(wanted)
        if found is None or int(found[1]) != self._listing:
            return None
        number = int(found[2])
        if not 0 < number <= len(self._marks):
            return None
        return wanted, self._marks[number - 1][1]

    async def read(self, selector: str | None, max_chars: int) -> dict[str, Any]:
        async with self._lock:
            if self._page is None:
                return {"ok": False, "error": "browser.no_page", "detail": "open a page first"}
            page = self._page
            limit = min(max_chars, self._settings().max_text_chars)
            try:
                text = await page.locator(selector or "body").first.inner_text()
                links = await page.eval_on_selector_all(
                    "a[href]",
                    "els => els.slice(0, 40).map(a => [a.innerText.trim().slice(0, 80), a.href])",
                )
                elements = await self._number(page)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "error": "browser.read_failed", "detail": type(exc).__name__}
            return {
                "ok": True,
                "url": page.url,
                "title": await page.title(),
                "text": text[:limit],
                "truncated": len(text) > limit,
                "links": [{"text": t, "url": h} for t, h in links if page_origin(h)],
                "elements": elements,
            }

    async def screenshot(self, full_page: bool) -> dict[str, Any]:
        cfg = self._settings()
        async with self._lock:
            if self._page is None:
                return {"ok": False, "error": "browser.no_page", "detail": "open a page first"}
            if not cfg.screenshots_dir:
                return _no_capture("no captures folder is configured")
            folder = Path(cfg.screenshots_dir)
            within = Path(cfg.screenshots_within) if cfg.screenshots_within else folder.parent
            try:
                await asyncio.to_thread(protected_folder, folder.parent, folder.name, within)
            except CaptureFolderError as exc:
                return _no_capture(str(exc))
            except OSError:
                return _no_capture("the captures folder could not be protected")
            path = folder / f"browser-{int(time.time())}-{uuid.uuid4().hex[:8]}.png"
            await self._page.screenshot(path=str(path), full_page=full_page)
            await asyncio.to_thread(_prune, folder, cfg.keep_screenshots, within)
            return {"ok": True, "path": str(path), "url": self._page.url, "stays_local": True}

    async def is_secret_field(self, selector: str) -> bool:
        """Whether the element `selector` finds now takes a secret. False when in doubt, so the
        confirmation shows the text."""
        if self._page is None:
            return False
        try:
            mark = self.mark(selector)
            if mark is not None:
                element = self._marks[int(mark[0].rsplit(":", 1)[1]) - 1][0]
            else:
                found = self._page.locator(selector)
                if not await found.count():
                    return False
                element = found.first
            judged = element.evaluate(_ELEMENT_IS_MASKED_JS)
            return await asyncio.wait_for(judged, timeout=2.0) is True
        except Exception:  # noqa: BLE001 - a bad selector or a page on its way out
            return False

    async def act(
        self, action: str, *, origin: str, selector: str, text: str = "", secret_only: bool = False
    ) -> dict[str, Any]:
        """click / type / submit on the current page, only while it is on `origin`."""
        async with self._lock:
            if self._page is None:
                return {"ok": False, "error": "browser.no_page", "detail": "open a page first"}
            page = self._page
            expected = page_origin(origin)
            actual = page_origin(page.url)
            if not expected or expected != actual:
                return {
                    "ok": False,
                    "error": "browser.origin_mismatch",
                    "detail": f"the page is on {actual or 'no web origin'}, not {expected}",
                }
            self.blocked.clear()
            if _is_numbered(selector):
                # A bare number is bound when the person is asked (`bind_number`), never here:
                # by now the page may have been listed again.
                mark = self.mark(selector) if _MARK.fullmatch(selector) else None
                if mark is None:
                    return _stale(selector)
                target = self._marks[int(mark[0].rsplit(":", 1)[1]) - 1][0]
            else:
                target = page.locator(selector).first
            # The check above is for a clear message; the authority is the in-page assertion in
            # `_ACT_JS`, atomic with the action. A submit navigates; a click may: wait for it.
            wait_ms = {"submit": 15_000, "click": 2_000}.get(action, 0)
            acted = False
            try:
                async with contextlib.AsyncExitStack() as stack:
                    if wait_ms:
                        await stack.enter_async_context(
                            page.expect_navigation(wait_until="domcontentloaded", timeout=wait_ms)
                        )
                    await target.evaluate(_ACT_JS, [action, expected, text, secret_only])
                    acted = True
            except Exception as exc:  # noqa: BLE001 - Playwright raises its own Error types
                if not acted:
                    gone = ("nox-element-gone", "context was destroyed", "not attached")
                    if any(sign in str(exc) for sign in gone):
                        return {"ok": False, "error": "browser.page_changed"}
                    if "nox-field-changed" in str(exc):
                        # The text was hidden because the field took a secret; it no longer does.
                        return {"ok": False, "error": "browser.page_changed"}
                    if "nox-origin-mismatch:" in str(exc):
                        moved = str(exc).split("nox-origin-mismatch:", 1)[1].split()[0]
                        return {
                            "ok": False,
                            "error": "browser.origin_mismatch",
                            "detail": f"the page moved to {moved} before the action; nothing "
                            "was done",
                        }
                    return self._navigation_error(exc)
                # The action ran and no navigation followed within the window: that is fine.
            landed = await self._judge_landing(page)
            if landed is not None:
                return landed
            if self.blocked:
                return self._blocked_result()
            return {"ok": True, "url": page.url, "title": await page.title()}

    async def _judge_landing(self, page: Any) -> dict[str, Any] | None:
        """Where a navigation ended, judged again: a redirect hop is the proxy's to refuse, and
        Chromium then shows the proxy's refusal *as* the page. Report that as blocked and leave
        it, so nothing from a forbidden host is ever read or acted on."""
        reason = await judge_request(
            page.url, navigation=True, guard=self._guard, resolver=self._resolver
        )
        if reason is None:
            return None
        self.blocked.append((page.url, reason))
        log.warning("browser.landing_blocked", host=urlsplit(page.url).hostname or "")
        with contextlib.suppress(Exception):
            await page.goto("about:blank")
        return self._blocked_result()

    def _blocked_result(self) -> dict[str, Any]:
        url, reason = self.blocked[-1]
        return {
            "ok": False,
            "error": "browser.blocked",
            "detail": f"{urlsplit(url).hostname or url}: {reason}",
        }

    def _navigation_error(self, exc: Exception) -> dict[str, Any]:
        if self.blocked:
            return self._blocked_result()
        message = str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
        if "ERR_TUNNEL_CONNECTION_FAILED" in message or "ERR_PROXY" in message:
            return {
                "ok": False,
                "error": "browser.blocked",
                "detail": "refused by the egress proxy",
            }
        return {"ok": False, "error": "browser.failed", "detail": message}


class BrowserUnavailable(RuntimeError):  # noqa: N818 - a state, like SandboxUnavailable
    """Playwright or its Chromium is not installed (or cannot start) on this machine."""


def _stale(selector: str) -> dict[str, Any]:
    """A number the current listing does not have, or one of an earlier listing."""
    if selector.strip().isdecimal():
        detail = "no element has that number; read the page again"
        return {"ok": False, "error": "browser.no_element", "detail": detail}
    detail = "the page was listed again since; read it and ask again"
    return {"ok": False, "error": "browser.page_changed", "detail": detail}


def _no_capture(detail: str) -> dict[str, Any]:
    return {"ok": False, "error": "capture.unavailable", "detail": detail}


def _prune(folder: Path, keep: int, within: Path) -> None:
    for _, old in capture_files(folder, "browser", within)[max(keep, 1) :]:
        with contextlib.suppress(OSError):
            old.unlink()


# ---- the profile ---------------------------------------------------------------------------------

_ASIDE = ".deleted-"


def _own_profile(profile_dir: str) -> Path:
    """The profile folder, refused when it is not a full path or leads somewhere else."""
    profile = Path(profile_dir)
    if not profile_dir or not profile.is_absolute():
        raise OSError("no browser profile folder is configured")
    if profile.exists() and profile.resolve() != profile.parent.resolve() / profile.name:
        raise OSError("the browser profile folder is a link to another place")
    return profile


def _leftovers(profile: Path) -> list[Path]:
    return sorted(profile.parent.glob(profile.name + _ASIDE + "*"))


def _profile_bytes(profile_dir: str) -> int:
    try:
        profile = _own_profile(profile_dir)
    except OSError:
        return 0
    total = 0
    for root in (profile, *_leftovers(profile)):
        for folder, inner, files in os.walk(root):
            inner[:] = [n for n in inner if not os.path.isjunction(os.path.join(folder, n))]
            for name in files:
                with contextlib.suppress(OSError):
                    total += os.lstat(os.path.join(folder, name)).st_size
    return total


def _delete_profile(profile: Path) -> None:
    if profile.exists():
        aside = profile.with_name(f"{profile.name}{_ASIDE}{uuid.uuid4().hex[:8]}")
        for attempt in range(10):  # a browser that just closed lets go a moment later
            try:
                profile.rename(aside)
                break
            except OSError:
                if attempt == 9:
                    raise
                time.sleep(0.2)
    for folder in _leftovers(profile):
        shutil.rmtree(folder)  # never follows a link or junction out of the folder


# ---- registration --------------------------------------------------------------------------------


class OpenInput(BaseModel):
    url: str = Field(min_length=1, max_length=4096)


class ReadInput(BaseModel):
    selector: str | None = Field(default=None, max_length=512)
    max_chars: int = Field(default=8000, ge=100, le=50_000)


class ScreenshotInput(BaseModel):
    full_page: bool = False


class ClickInput(BaseModel):
    #: The origin (`https://shop.example`) the action is meant for; refused if the page left it.
    origin: str = Field(min_length=1, max_length=512)
    selector: str = Field(min_length=1, max_length=512)


class TypeInput(ClickInput):
    text: str = Field(max_length=10_000)


def _origin_target(payload: dict[str, Any]) -> str:
    origin = page_origin(str(payload.get("origin", "")))
    return f"origin:{origin or 'invalid'}"


def _without_fragment(url: str) -> str:
    return url.split("#", 1)[0]


def _action_preview(payload: dict[str, Any]) -> dict[str, Any]:
    """The action as the confirmation shows it. Text stays hidden for a secret field, and while
    nothing has said what the field is (a plan is shown before the page is there)."""
    shown = dict(payload)
    if shown.pop("secret_field", None) is not False and shown.get("text"):
        shown["text"] = f"[hidden, {len(str(shown['text']))} characters]"
    return shown


def register_browser_tools(registry: ToolRegistry, session: BrowserSession) -> None:
    """Register the six `browser.*` tools onto `registry`, all served by `session`."""

    def unavailable(exc: BrowserUnavailable) -> dict[str, Any]:
        return {"ok": False, "error": "browser.unavailable", "detail": str(exc)}

    async def guarded(call: Callable[[], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        try:
            return await call()
        except BrowserUnavailable as exc:
            return unavailable(exc)

    async def open_(payload: dict[str, Any]) -> dict[str, Any]:
        model = OpenInput.model_validate(payload)
        return await guarded(lambda: session.open(model.url))

    async def read(payload: dict[str, Any]) -> dict[str, Any]:
        model = ReadInput.model_validate(payload)
        return await guarded(lambda: session.read(model.selector, model.max_chars))

    async def screenshot(payload: dict[str, Any]) -> dict[str, Any]:
        model = ScreenshotInput.model_validate(payload)
        return await guarded(lambda: session.screenshot(model.full_page))

    def actor(action: str) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
        async def handler(payload: dict[str, Any]) -> dict[str, Any]:
            model = TypeInput.model_validate({"text": "", **payload})
            asked_on = str(payload.get("page_url") or "")
            if asked_on and _without_fragment(session.current_url) != _without_fragment(asked_on):
                # The person agreed to this action on that page, not on whatever is open now.
                return {"ok": False, "error": "browser.page_changed"}
            return await guarded(
                lambda: session.act(
                    action,
                    origin=model.origin,
                    selector=model.selector,
                    text=model.text,
                    secret_only=payload.get("secret_field") is True,
                )
            )

        return handler

    async def note_page(payload: dict[str, Any]) -> None:
        # Part of the payload, so the confirmation names the page and the handler checks it.
        if session.current_url:
            payload["page_url"] = session.current_url
        payload.pop("secret_field", None)  # only the element itself may say so
        selector = str(payload.get("selector", ""))
        mark = session.mark(selector) if _is_numbered(selector) else None
        if mark is not None:
            # Bound to this listing, and named for the person who is asked.
            payload["selector"], payload["element"] = mark
        if payload.get("text"):
            selector = str(payload.get("selector", ""))
            payload["secret_field"] = await session.is_secret_field(selector)

    reads: list[tuple[str, str, type[BaseModel], Any, Callable[[dict[str, Any]], str]]] = [
        (
            "browser.open",
            "Open a public web page in Nox's own browser (never the LAN).",
            OpenInput,
            open_,
            lambda p: str(p.get("url", "")),
        ),
        (
            "browser.read",
            "Text, links and numbered fields of the open page.",
            ReadInput,
            read,
            lambda _p: session.current_url,
        ),
        (
            "browser.screenshot",
            "Save a local screenshot of the page in Nox's browser.",
            ScreenshotInput,
            screenshot,
            lambda _p: session.current_url,
        ),
    ]
    for name, description, model, handler, targets in reads:
        registry.register(
            ToolSpec(
                name=name,
                description=description,
                input_model=model,
                risk=Risk.LOW,
                handler=handler,
                side_effects=False,
                local=False,
                targets=targets,
            )
        )
    actions: list[tuple[str, type[BaseModel], str]] = [
        ("click", ClickInput, "Click an element, by its number from browser.read."),
        ("type", TypeInput, "Fill a field, by its number from browser.read."),
        (
            "submit",
            ClickInput,
            "Submit the form around an element on the open page.",
        ),
    ]
    for action, action_model, description in actions:
        registry.register(
            ToolSpec(
                name=f"browser.{action}",
                description=description,
                input_model=action_model,
                risk=Risk.MEDIUM,
                handler=actor(action),
                side_effects=True,
                local=False,
                rememberable=True,
                targets=_origin_target,
                prepare=note_page,
                preview=_action_preview,
            )
        )


class NoInput(BaseModel):
    pass


def register_browser_data_tools(registry: ToolRegistry, session: BrowserSession) -> None:
    """`browserdata.size` and `browserdata.delete`, for the browser on this computer."""

    async def size(_payload: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "bytes": await session.stored_bytes()}

    async def note_size(payload: dict[str, Any]) -> None:
        payload["stored_bytes"] = await session.stored_bytes()  # the confirmation says how much

    async def delete(_payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return {"ok": True, "bytes": await session.delete_data()}
        except OSError as exc:
            log.warning("browser.data_not_deleted", error=type(exc).__name__)
            return {
                "ok": False,
                "error": "browser.data_not_deleted",
                "detail": "not everything could be deleted; try again after a restart of Nox",
            }

    registry.register(
        ToolSpec(
            name="browserdata.size",
            description="Size of Nox's browser data. Cookies, cache and site storage.",
            input_model=NoInput,
            risk=Risk.READ,
            handler=size,
            side_effects=False,
            local=True,
        )
    )
    registry.register(
        ToolSpec(
            name="browserdata.delete",
            description="Delete Nox's browser data. Cookies, cache and site storage go and Nox is "
            "signed out of every website. The user's own browser is not touched.",
            input_model=NoInput,
            risk=Risk.MEDIUM,
            handler=delete,
            side_effects=True,
            local=True,
            rememberable=False,
            prepare=note_size,
        )
    )
