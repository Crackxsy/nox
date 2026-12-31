# Security overview

Audience: technical users and the external security reviewer (see `EXTERNAL_SECURITY_REVIEW.md`).
This is the public summary of Nox's security design, plus the hard rules in
[`ENGINEERING.md`](ENGINEERING.md#hard-rules-security). The code and its tests are the authority:
where this document and the code disagree, the code wins and the difference is a bug in this
document - please open an issue. Security guarantees in Nox are enforced in code, below the AI
layer, never as prompt instructions to the model (the first hard rule in `ENGINEERING.md`).

## Reporting a vulnerability

**Never in a public issue.** Use GitHub's private vulnerability reporting (repository → Security
tab → "Report a vulnerability"). The full policy — supported versions, what to include, response
targets and the 90-day coordinated-disclosure window — is in the repository's root
[`SECURITY.md`](../SECURITY.md). This is a solo/small-project release: there is no funded bug-bounty
program and no guaranteed response SLA, but security reports get priority triage over feature
requests.

## Threat model

| Threat | Control |
|---|---|
| LLM proposes a harmful/unwanted action (hallucination, prompt injection via chat/files/web) | Tool pipeline with permission checks; untrusted input is data, never free-form execution; medium+ risk actions require confirmation. |
| Cloud leakage of private content | Privacy modes/zones enforced at the transport level; egress allow-list per profile; screenshots to cloud only in FULL and outside zones. Private mode runs as PRIVATE while it is on: no cloud model, no web request, no silent fallback to either. |
| A local process talks to the Nox hub | Loopback-only IPC, per-client tokens, roles, rate limits, a request allow-list per role. |
| Secrets in code/config/logs/prompts | Keyring-only storage; secrets are never serialized; a log/PII filter; the prompt builder excludes the secret store entirely. |
| Stream accidents (wrong scene, leaking screen, stream stopped by mistake) | Hard prohibitions (`stream.stop`, `stream.key.read`) - also for the generic `obs.request`, whose every call the core classifies by request type (see "OBS control" below); scene switches require confirmation in the stream profile; privacy zones hide windows from capture. |
| Anti-cheat / game integrity | No input-synthesis, no process injection, no memory reads exist anywhere in the codebase; hard prohibitions; sensors are observation-only. |
| A runaway or hung AI | Kill switch lives below the AI layer, in the supervisor; panic mode; budget limits. |
| Tampering with audit or security config | Hash-chain verified at boot; changes to the security core require a PIN; config changes are themselves audited. |
| Data loss | Checkpoints; the vault is the source of truth; Nox-written notes can be rolled back. |
| The computer is taken into a foreign network | The network listener (47843) serves only when every router of every default route was confirmed by a person at this computer pairing a device (dashboard or `nox pair`; more than one network is only saved after a yes to exactly that set). A default route through a virtual, tunnel or VPN adapter other than a bridge or Hyper-V switch, or an unnamed one, or without a readable router (direct PPPoE or mobile connection, a silent router), keeps it closed. Limits: such adapters are told by name and driver description, so a VPN with an unremarkable name is taken for a router; only where there is no router to ask (macOS) the address range stands in; a router's hardware address can be copied; and the node port is not held to this (no new node is paired while it is closed). |
| A device in the home network reaches the node port (47844) | Mutual TLS 1.3: only a client certificate of this installation's authority completes the handshake; serial denylist, revoked pairings and the paired key are checked before the upgrade; no browser `Origin`. See "Nodes" below. |
| A device in the home network during node pairing (a look-alike core, a spoofed address, guessed codes) | The pairing link carries the authority's SHA-256 fingerprint and the node compares it before it sends the code, so there is no first-contact trust and no browser warning to click through; the code is single-use, valid 5 minutes and rate-limited; afterwards the node trusts only the pinned authority. Flooding the pairing endpoint or claiming addresses can deny service, never grant access ([Accepted limits (nodes)](#accepted-limits-nodes)). |
| A compromised node (malware on a laptop, a stolen laptop) | Role `node`: a fixed JSON-RPC allow-list - no memory, audit, config, prompts or other nodes; refused messages are audited and cut the connection; revocation closes it at once; certificates live 30 days; its results are untrusted (schema-checked, bounded, tainting). The one way to talk to Nox is a voice satellite's text, and only with two keys: `voice` enabled on the device *and* switched on for it on the core by the owner (with the PIN when one is set; a persisted fact, checked for every utterance); its turns run in a conversation of their own, approve nothing, and what Nox learns from them waits for confirmation. What it can still do - stop Nox, lock devices out during its own computer-use session, ask what a person in that room could ask - is listed in [Accepted limits (nodes)](#accepted-limits-nodes). See "Satellites" below. |
| A compromised core (the Pi taken over, a malicious update) as seen by a node | The node treats the core as untrusted for its hard limits: hard prohibitions, the game lock, the groups enabled on the device, the device's own dialog for high risk (nodes with a screen), its sandbox, budget and audit trail are enforced on the node and hold even against a core patched to allow everything (tested with a deliberately permissive fake core). No code flows from the core to a node; updates come only from the signed release. Residual: whatever the device enabled at medium risk or below, and on a headless node with `trust_core_for_high` also high ([Accepted limits (nodes)](#accepted-limits-nodes)). |
| Nox approving its own question while it controls a PC | The node is the authority on whether a session runs; while it does, the browser on that PC approves and changes nothing, every other device and this machine need the PIN (never from a remote session), and with no PIN set nothing can be approved. See "Self-approval lock on nodes" below. |
| A voice in the room (a satellite microphone hears whoever is there) | Text only, its own conversation `voice:node:<id>` that counts as untrusted from its first turn, no approvals by voice, no presets or mode changes from the room, rate limits, an echo window, the kill phrase handled on the device; the home boundary refuses locks, alarm panels, garage doors and valves for every channel. See "Satellites" below. |
| A copied overlay URL, or a web page on the streaming PC | The overlay a node relays carries no credential (`#overlay=relay`); the node swaps in a read-only one it holds in memory only, rotated on every connection; the relay answers loopback Host headers and its own Origin only, and carries nothing but the overlay role. |

**Out of scope**: an attacker with local admin on the machine, physical access, or a compromised
OS. Nox defends against a malicious/hallucinating AI layer and a malicious remote party — not
against someone who already owns your Windows account.


## OBS control

`obs.request` sends one obs-websocket v5 request of any type. Its risk is decided per call by the
core, never by the plugin (`nox.stream.obs_requests`, wired through `nox.plugins.scopes`):

- **Read** - listed read-only types without secrets run without asking.
- **Medium** - listed, easily undone changes (creating scenes, moving and sizing sources, muting,
  transitions, the local replay buffer) and reads that may return secrets (profile parameters,
  persistent data) are confirmed; "remember for this session" covers that one request type only.
  Each type has an allow-list of request fields; anything else in the request makes it high.
- **High** - asked every time, never remembered (`NEVER_REMEMBERED`, enforced by the engine and
  the dialog): deleting or renaming, going live (any route), recording, the
  virtual camera, showing/hiding sources, turning filters off, unmuting, volume, audio tracks and
  monitoring, studio-mode transitions, switches outside the plugin's `scene_set`, sources or
  settings beyond the harmless allow-list (text, colour, size), replaced settings
  (`overlay: false`), UUID-addressed changes, and every request type not listed.
- **Never** - stopping the stream and reading the stream key hit the hard prohibitions; stream and
  output settings, profile parameters, hotkeys, vendor requests, file-writing screenshots and
  the record directory are classified critical; the privacy scene and everything in it (nested
  scenes and groups, resolved from OBS before each change, failing closed) cannot be changed.
  After a panic the plugin changes nothing.

Answers are redacted before the model sees them: one linear pass per string (capped at 4 KiB,
cut at a token boundary) reduces URLs to `scheme://host` (or redacts them), paths to their file
name and generated-looking runs to `[redacted]`; settings blocks keep only allow-listed keys.

What remains possible after the user confirmed a medium request type for the session: further
requests of that same type without asking - moving or cropping sources (which can uncover what a
cover image hid), changing a text source's words, switching among the listed scenes.

## Stream overlay credential

The pet page in OBS authenticates with a persistent overlay credential (IPC role `overlay`),
stored only as a SHA-256 in the data folder and revocable from the dashboard (revoking closes live
connections). The role may subscribe and call `state.get`, nothing else; it receives an
allow-listed, text-free view of the pet's events (`nox.ipc.pet_view`), nothing about
headphone-only speech, and nothing but the privacy mode while privacy is PRIVATE or OFFLINE.

**Captions.** The pet page never sees the conversation (`tts.*` carries a number, not words).
The one exception is `pet.subtitles` (off by default): then the core sends `subtitle.shown` with
the sentence being said, one event of its own that only the `pet` role may receive
(`RESTRICTED_TO` in `nox.ipc.server`). The stream overlay, plugins, phones, dashboards and paired
devices never get it, and `nox.ipc.pet_view` withholds it from the pet while the privacy mode is
PRIVATE. The core (`nox.pet.subtitles`) sends it only for Nox's own sentences routed to both
outputs (speech for the headphones alone only with `pet.subtitles_private`, a second opt-in,
because the pet window is not hidden from a screen capture), with secret values, e-mail addresses and user names in paths masked, and not while Nox is muted
or stopped, private mode is on (a caption already up is taken down at once), the stream mode or a
stream is on, or any game runs or a program owns the screen (`nox.desktop.game_guard`, asked fresh
for every sentence; a check that cannot answer means no caption).

## Permission model

Every tool call goes through the permission engine (`nox.security.permissions`) before it runs.
Evaluation order, first match wins:

1. **Hard prohibitions** — unconditional deny (see below); nothing overrides this.
2. **Kill switch / safe mode** — deny all side effects.
3. **Privacy mode constraints** — e.g. cloud tools denied in PRIVATE/OFFLINE.
4. **Temporary grants** — an explicit, time-boxed allow the user gave.
5. **Profile rules** — first match wins (`companion`, `coding`, `stream`, `research`, `work`,
   `offline` — each profile declares its own `cloud_allowed`, `egress_allowlist`,
   `memory_writes_allowed`, `screenshots_to_cloud`, `filesystem_roots`, `tools_allowed`,
   `integrations_allowed`). For `work` and `offline`, `cloud_allowed: false` and
   `memory_writes_allowed: false` also close the conversation itself (model router, history,
   learned facts), not only cloud and memory tools. For `rocket_league` the flag covers tools only.
6. **Default by risk**: `read` → allow, `low` → allow, `medium` → ask for confirmation,
   `high` → ask for confirmation, `critical` → deny.

The privacy rules go by what a call does: whether it uses the network, stores words of the
conversation, or takes a picture or sound. Nox's own tools and the bundled plugins have a row each in
`nox.tools.effects`; a plugin cannot state its own. A tool without a row counts as storing unless it
only reads, and as a network tool - for a plugin, if its manifest lists any `network.egress`. The
capability report builds its question with the same function as the executor
(`nox.tools.requests.build_request`).

A remembered answer covers one tool and action on exactly the target it was given for: the file,
device or recipient, and every argument. Only for Nox's own tools listed in
`nox.security.model.argument_binding` may a mere value, such as the text to write or a brightness,
differ. Anything else is asked again.

"Remember for this session" never applies to high risk, with one narrow exception: a
`shell.run` command that the strict allowlist classified SIMPLE (`nox.hands.shell.SIMPLE_ALLOWLIST`:
exact program, subcommand and flag spellings). Its target is
`cmd:<resolved executable>#<hash of its bytes> argv=<hash of the argv> <program> <arguments>`. The
argv hash (`nox.hands.shell.argv_digest`) covers the program's canonical name (lower-cased, without
`.exe`/`.com`) and every argument exactly as given, so a remembered `du -sh docs` does not cover
`du -sh notes` or `du -h docs`. The confirmation shows the readable command; the grant stores only
the two hashes as its scope, with the command as its label in the audit entry. Such a confirmation
may become a grant for exactly that argv, for the session only. A `cmd:` grant in any other shape -
a hand-written `cmd:git push`, or the older `cmd:<path>#<hash> <subcommand>` that ignored the
remaining arguments - matches nothing. Complex commands, command lines, `git`, interpreters and any
command with declared network egress are asked every time; a permanent grant exists only through
the visible list in the dashboard.

Such a grant exists in the core only: the desktop shell keeps no answers of its own, and every
question the core still asks is shown.

When the session ends, every session grant (`session:` and `cmd:`) is revoked
(`DefaultPermissionEngine.end_session`, audited as `grant.session_end` with its reason): when a
conversation is discarded - the user asked for a new one, or it sat idle past
`conversation_idle_s` (one hour by default) - and when the core shuts down. Grants are not per
conversation, so ending any conversation ends them all. Remembered shell commands end even sooner
(`revoke_command_grants`, audited as `grant.revoke_cmd`): when the privacy mode changes, when the
kill switch fires, and whenever untrusted content enters a conversation (taint, see below). While
a conversation is tainted, any other remembered grant above LOW asks again, and nothing is
remembered in it.

Every decision — allowed or denied — is audited with the request fields (redacted per privacy
class where appropriate). The engine is pure and deterministic given (request, profile, privacy
state, grants, time), which makes it fully unit-testable, including every negative path.

## Hard prohibitions

Never overridable by any profile, plugin, runtime override, or the AI/LLM layer — a config
attempting to remove one of these fails validation; the list may only be extended, never shrunk:

```
game.input.send
game.memory.read
game.process.inject
anticheat.bypass
stream.key.read
stream.stop
recording.delete
security.core.modify_without_pin
permission.self_elevate
```

## Kill switch and panic mode

- **Trigger points**: the supervisor hotkey `ctrl+alt+shift+k` (works even if the core has hung —
  this path does not depend on the core process), the tray, the dashboard, the pet's own menu, and
  the spoken phrase "Nox, Notaus" (matched locally by the STT worker and forwarded as a
  `security.kill` request — it never goes through the LLM).
- **Effect**: SAFE_MODE. Every in-flight AI request is cancelled, TTS stops in under 200 ms,
  workers/plugins stop, capture turns off, memory writes stop, the event is audited, and the pet
  shows `unavailable`.
- **Resume** always requires an explicit user action, and only from a user-controlled path on the
  computer Nox runs on — the dashboard, **Resume** in the tray menu, or `nox resume` in a terminal
  (IPC roles `dashboard`, `shell`, `supervisor`). `nox resume` asks for a terminal, which keeps scripts
  and piped calls out; that is no boundary against a program in the same user account, which can
  make a terminal of its own or talk to the core with the session token. A resume request from `pet`, `worker`, `plugin`, a paired device (`remote`), or
  anything originating in the AI layer is rejected outright. A stop that arrives while a resume is
  still being worked on wins.
- **A restart lifts nothing.** An engagement is recorded twice: in the audit log and in
  `kill_switch.json` in the data folder; the file comes first, so a stop never waits for the
  database, and the supervisor writes it too, for a core that hangs. The core starts stopped if
  either record says so, with the stricter flags of the two; a panic comes back as a panic, privacy
  OFFLINE included. A file that cannot be read or parsed and an audit log that cannot be asked count
  as a security stop, which needs the PIN where one is set. When a stop cannot be written to the
  file, the marker `kill_switch.stop` keeps which kind it was (an unreadable marker: security stop).
  To leave: **Resume** ("Fortsetzen") in the dashboard or the tray menu, or `nox resume`; nothing
  else releases. A core the supervisor had to terminate is started again by the tray's Resume,
  still stopped. If Nox is stopped again after every restart, the file or the database cannot be
  written: fix the data folder (or delete `kill_switch.json` and `kill_switch.stop`), then resume.
- **PIN requirement on resume**: only when the *security layer itself* triggered the kill —
  tamper detection, an audit-chain break, panic mode, or supervisor tamper. A user-initiated kill
  (hotkey, tray, voice, shell, dashboard) resumes without a PIN. Every engage and resume, allowed
  or denied, is audited with its origin and whether a security-path PIN was required.
- **Panic mode** = kill switch + privacy forced to OFFLINE + pet hidden + stream-safe behavior
  (an OBS privacy-scene request in v0.2+). Panic never deletes anything.

## Rocket League observation-only boundary

Immutable, code-level, not a setting: Nox's Rocket League feature only observes. Today that is
screen/HUD capture, reading replay files and noticing that the game process runs; there is no
game-audio capture and no input observation. Anything added later stays observation-only - nothing
is ever sent to the game.
The spoken callouts are Nox's own voice, played on the private channel only; when no
pre-recorded clip is installed under a callout's name (none ships), the callout's words are
spoken in the active voice instead.

No file anywhere in the repository may import a process-memory API (`ReadProcessMemory`,
`WriteProcessMemory`) or a third-party input-automation library (`pydirectinput`, `pyautogui`).
`SendInput` is permitted in exactly two files, and each one refuses to send anything at all while
a watched game process is running anywhere on the machine, not merely when the game window is the
target:

- `src/nox/desktop/keyboard.py` types into an ordinary window. It types characters
  (`KEYEVENTF_UNICODE`), which cannot express a key combination.
- `src/nox/desktop/computer_use.py` (owner approval of this change: 2026-10-18) moves and clicks
  the mouse and presses key combinations. It is **off by default**
  (`desktop.computer_use.enabled: false`); turning it on is a security setting and needs the PIN
  when one is set. Use happens in **sessions**: `computer.session_start` (risk high) asks every
  time - a "remember" on it is revoked the moment it is used - and only a confirmed session grants
  `computer.pointer` / `computer.keys` (risk medium), for the session's length
  (`session_minutes`) and action budget (`max_actions_per_session`) and no longer. While it runs,
  a `desktop.computer_use` event drives a visible notice; every action is audited. The kill switch
  and the stop hotkey (`ctrl+alt+shift+k`, read from the key state before every single event) end
  it at once. It refuses - in the module itself, first, and again immediately before every event -
  while a watched game or anti-cheat software (process, service or kernel driver) is running, while
  a game is in the foreground, and while something owns the screen (a full-screen Direct3D app,
  "busy" or presentation mode - this is what catches a game that is on no list and has no
  anti-cheat). The core asks this through `nox.desktop.game_guard`, the same four questions a node's
  game lock asks, and every check that cannot answer locks. The refusal names its cause, so the
  user learns why. `desktop.type_text` is refused by the same lock.
  Before every single event (each button down and up, wheel turn, key down) it checks the window
  under the cursor (`WindowFromPoint(GetCursorPos())`) and the foreground window against Nox's
  own windows - by process, by Qt window class and by a title naming Nox (the dashboard tab, while
  it is the browser's active tab) - refuses to move onto one, and sends nothing while a Nox
  confirmation waits. That check races by nature, so it is not the boundary. **The boundary is in
  the core:** while a session is open and for three seconds after Nox's last event, an "allow"
  answer to a confirmation is refused (a "deny" always counts) and the dashboard and shell keep
  only reading and stopping requests - no skill activation, no MCP approval, no settings, and no
  unmuting of the microphone (the same rule as in a node session: `AccessPolicy`, `nox.security.access`).
  A session is for **one program**: `computer.session_start` names it by executable name, the
  confirmation shows it, and every event goes only into its windows (the front window and, for the
  pointer, the window under it). Another program in front after the first action ends the session;
  before the first action it is only refused. A program name is what is compared, so every window
  of that program counts. For a store app the app's own process inside the Windows frame
  (`ApplicationFrameHost.exe`) counts, and the frame itself cannot be named. A node whose version
  cannot bind a session is not sent the call; the answer says to update Nox there.
  `desktop.type_text` sends its text in blocks of 20 characters and asks before each one again:
  stop hotkey, kill switch, a stop, a game, a waiting confirmation, the foreground window and the
  checks on that window below. It stops there and says how much had been typed; only one text is
  typed at a time, and mouse and keys wait meanwhile. A title that the program makes from the
  first typed line is not judged as a new window while the text is going out; a change of process,
  or any other title, still is.

  **The first monitor only.** Points are taken on the primary monitor, a pointer resting elsewhere
  is not clicked, and nothing is sent to a front window - or typed into a window - that lies on
  another one. After a move the pointer must have arrived; it is moved once more if not, and then
  nothing is clicked. A session starts, and goes on, only while the shell is connected to show the
  notice on screen.

  **Every step is checked** (`nox.desktop.effect`): the primary monitor is compared before and
  after each click, scroll, key combination and typed text. The pictures stay in memory, are never
  written, never given to a model and never sent anywhere - only "changed", "unchanged" or
  "unknown" comes out. They follow the rules of `screen.capture`, asked again for each picture:
  screen capture switched on, privacy mode FULL or BALANCED, no privacy zone in front, the profile
  not denying it, no game running; zone windows and Nox's own windows are blanked and the capture indicator shows.
  They do not ask a second time: the session's confirmation says that the screen is compared.
  Where no picture may be taken (also on a node, which does not look) the answer says `unknown`
  and never claims success. `changed` means only that the screen changed. The pointer is in place
  before the first picture, so hovering does not count. A stop, the kill switch or the hotkey ends
  the looking at once.

  **No blind repeats.** A click, a key or a text that showed nothing may still have arrived, so Nox
  never repeats it and never advises to. After one, nothing that sets something off is sent -
  click, Enter, Space, delete, paste, typing, any function key and any Ctrl or Alt combination
  (except Ctrl+C, Ctrl+Insert, Ctrl+F and Alt+Tab), anywhere - until the model has looked at a newer
  picture of the screen (`screen.capture`, then `vision.describe`); Tab, arrows, scrolling and
  moving the pointer stay free. A visible effect or such a look starts all counts again. Where
  nothing can be checked, the same click, Enter, Space, delete, paste or text with Enter is sent
  at most twice in a row. Four steps in a row that showed nothing, typing included, end the
  session. Without a session, what typing left behind is forgotten after ten minutes. Nox sets
  per-monitor DPI awareness when the core or a node starts, so a move and the click after it mean
  the same point.

  The user ends the session with the stop hotkey, which this module never sends, and then answers. Every
  combination with the Windows key, Ctrl+Esc, Alt+Tab, Alt+Esc, Alt+Space, Ctrl+Alt+Del,
  Ctrl+Shift+Esc, the stop hotkey and Alt+F4 on Nox are refused as a convenience. Key-ups after an
  interrupted combination are not sent into a game that came to the foreground; the session ends
  instead.

  The same two windows (and the target point of a move) are matched against the user's privacy
  zones and against terminals: nothing is sent into a banking, password-manager, mail or chat
  window, a console, a terminal or a shell, or a window whose program or class cannot be read
  (no window, or its program has ended, counts as unreadable). A terminal is recognised by its
  window class, by a list of terminal programs, or by an interactive shell in the window's process
  tree (a tree that cannot be read counts as one; code editors and the Explorer are exempt from
  this last rule, and a shell started for one command does not count).
  Shift+Delete, Ctrl+Enter and Alt with a character (a button's shortcut) are never pressed. A
  character without Ctrl (or with AltGr) goes only into a recognised text field with no menu open.
  A native, Delphi or WinForms button that says send, pay, order or delete is not clicked, nor
  pressed with Enter or Space while it has the focus (also by typed text). Before Enter - a key
  combination, `press_enter`, or a line break in typed text - the window's default button is read
  from the button styles and held to the same rule; a dialog whose default button cannot be read
  gets no Enter, and a default button without a label counts as unreadable. A self-drawn button
  (owner-drawn, WinForms, Delphi `TBitBtn`) does not show whether it is the default, so Enter is
  refused while a visible, enabled one of them says send, pay, order or delete, or has no label
  and takes the tab focus (an unlabelled one without tab focus, such as a toolbar icon, is not
  looked at, although a program could make it the default).
  `desktop.type_text` also types nothing into a dialog (class `#32770`) outside its text fields. On
  a checkout page or in a delete dialog only Escape and navigation keys work; the user does that
  step.

  **Covered:** native Windows, Delphi and WinForms buttons with a readable label, and text fields
  of those toolkits (plus rich edit and Scintilla). **Not covered:**

  - A terminal embedded in a code editor is not recognised: text and Enter typed while it has the
    focus reach its shell. Refusing Enter in editors would stop writing code, so this gap stays;
    keep such a terminal out of focus during a session.
  - Non-native surfaces (web pages, Electron, WPF, Qt and other apps that draw their own
    controls): their buttons, default actions and focus cannot be read. A checkout or privacy zone
    there is recognised by its title or program name only.
  - Menu mnemonics outside dialogs: an open native menu takes no character, but a program that
    draws its own menu or binds single keys to actions, and `desktop.type_text` outside a dialog,
    can still trigger them.

**On air.** While a stream is live, a conversation's tool calls that can return the user's notes,
memory or files are refused: `memory.search`, `vault.read`, `file.list`, `file.read` (all folders,
not only the vault) and the `pm.*` tools that read the vault. A tool carries this mark itself
(`private_content`). **Not covered:** other tools that can show private text (window titles,
calendar and reminders, screen captures, plugin and MCP tools), the item a confirmed `pm.story.*`
write returns, stored results of plans, and anything already on the screen.

`game.input.send` remains in the immutable hard-prohibition list, which no profile, configuration,
plugin or model can lift.

All of this is enforced by CI rather than by convention. The `guard-security-model` job in
`.github/workflows/ci.yml` runs `scripts/check_input_synthesis.py` on every push and pull request,
over `src/` and every plugin under `plugins/`: the process-memory and automation patterns must
appear nowhere; `SendInput`, `keybd_event`, `mouse_event` and `SetCursorPos` only in those two
files; `PostMessage`/`SendMessage` with keyboard or mouse-button messages nowhere - *and* each of
the two files must still contain its game guard (`GameRunningError` and `if game_running:`). The
second half matters as much as the first: an exemption nobody re-checks is not an exemption, it is
a hole. `tests/unit/security/test_input_synthesis_guard.py` runs the same script locally.

## Secrets handling

`SecretStore`, backed by the `keyring` package (Windows Credential Manager on Windows) - or, on a
Linux server without a keyring, one `secrets.json` in Nox's data folder with owner-only file rights
(mode 0600, an owner-only ACL on Windows), the same protection an SSH private key has;
`nox where` says which one a machine uses - names shaped `nox/<component>/<key>` (e.g. `nox/twitch/oauth_token`,
`nox/obs/websocket_password`). Set via `nox secrets set <name>` (value read from a hidden prompt,
never a command-line argument) or the onboarding wizard's equivalent prompts; a dashboard UI is
planned. Values are never logged, never included in a `repr()`, never audited, and never placed in
a prompt sent to an AI provider — the prompt builder excludes the secret store entirely. Plugins
only ever see the exact `nox/<their-id>/...` names their own manifest declares (see
`PLUGIN_AUTHORING.md`); the core reads the keyring on their behalf, so a plugin process never holds
a persistent handle to the store itself. Automated tests use an in-memory backend and never touch
the real Windows Credential Manager or a real credential.

## Follow-up questions without the wake word

With hands-free listening, one sentence after Nox's answer needs no name. It may come from anybody
in the room, so it never counts as the user's words. The rule: it runs no spoken command (only
presets marked `from_satellites`), starts no new conversation and leaves private mode as it is;
tools may only read on this computer, under a key that counts as untrusted from the start
(`voice:follow-up:`, below) without marking the conversation or revoking remembered permissions;
the provider's own web search is not started, and a follow-up never shares a model session with a
turn that has the name; what is stored of it is marked `[without wake word]` and is not replayed to
such a turn; no facts are learned from it. Anything else needs the name or the push-to-talk key.

## Untrusted content in a conversation (taint)

Every tool result Nox did not compose itself (a web page, a file, a window title, an MCP result,
the AI provider's own web search) taints the conversation it entered (`nox.security.taint`). Voice,
each dashboard client and each paired phone are conversations of their own, with their own history,
model context and taint. Every remembered shell command (`cmd:` grant) is revoked whenever
untrusted content enters any conversation - every time, not only when a conversation first
becomes tainted. Grants are not per conversation: a command the user remembered meanwhile in
another, clean conversation would otherwise stay usable while untrusted content keeps arriving,
for instance by work the tainted conversation set up to run later outside it. The cost is
accepted: during a computer-use session on a node, every message from a paired device takes the
remembered commands with it, and they have to be approved again. In a tainted conversation no
remembered grant above LOW applies (it asks again), and "remember" is neither offered nor
honoured. The same holds above LOW in a clean conversation, whose next content is the result of that
very call. Taint is checked when the question is asked and again when it is answered, so a conversation whose taint
was cleared in between ("new conversation", idle timeout) cannot turn a question untrusted content
prompted into a remembered grant. Any call that sends data off the machine from a tainted
conversation asks - so injected text cannot exfiltrate silently.
To keep this from turning into confirmation fatigue, a read-only lookup whose free text is
demonstrably taken from what the user said runs without asking. Two conditions, both required.
Positive: a `web.search` query (to the user's own search backend) is plain words forming an
in-order, repetition-free subsequence of one user message, at most 12 words; a `web.fetch` URL is
one the user typed (scheme only upgraded http to https, host and path byte for byte after the
fetcher's own parsing; percent-escapes, non-ASCII, userinfo and fragments never match); a curated
read-only shell command's arguments are the user's words or bare flags. Negative: the text copies
no 20-character run out of untrusted content that the user did not also write, and nothing
unreadable (the provider's own web search) entered the conversation. Only the user's messages
count, never memory, history or tool output. Everything else confirms. The taint is cleared only when the conversation's
context is really discarded: the user says "neues Gespräch" / "new conversation", or the
conversation sat idle for an hour (`conversation_idle_s`) - in both cases the next turn has no
history and a new model session. Nox has no context compaction; the warm session keeps everything
until then.

## What a confirmation shows

A question shows the whole call, not only its target: the command line, the address, every argument.
It is built from the very arguments the tool receives afterwards, so changing them while the
question waits changes nothing. Control, direction-override and zero-width characters are written
out as `[U+....]`. In doubt nothing is hidden. In a command line or any other free text, `[hidden]`
stands only for a token in the exact shape its issuer gives it: a header value, a URL parameter or
password, and whatever follows `password=` or `--key` are shown, because no rule can tell them from
a program or destination in every shell. A structured field is hidden by its name: a single-word
argument or `headers` entry called like a secret (`Authorization`, `Cookie`, `x-api-key`,
`password`). A single word without a dot, slash or colon cannot be told from a password, so such a
field hides it even if it is meant as a name. Logs mask more strictly, with rules of their own. A
call with something hidden, or one too long to show in full, says so and cannot be remembered.
Folded text has to be opened before the call can be allowed; a call with its middle left out can
only be denied (the core refuses an "allow" for it, whichever client sends one). A click or typing
in the browser names the page, and is refused if the page changed in the meantime. Typed text is
hidden only when the element on the page is a password, one-time-code or card field (its type or
`autocomplete`, not the selector the model gave), and is not typed if the element stops being one.
The full text goes only to clients that may answer (desktop dialog, dashboard, paired devices) -
plugins and workers get the question without it - and it is never written to a log or the audit.
Nothing is confirmed by voice. When a spoken turn waits for such a question, Nox says it aloud on
the private channel (the action only, never the target) and takes a spoken **no** as a refusal. A
spoken yes is not taken - somebody else in the room, a television or Nox's own speaker could say
it - and neither does it cancel the waiting turn. The setup by talking ("Nox, richte dich ein")
listens to the local microphone and the local chat only, carries no PIN and asks for no password,
account or payment. By talking the privacy level is only raised and learning only switched off.

## Audit logging

Append-only, hash-chained (`prev_hash`/`hash`, SHA-256 over the canonical JSON of each entry plus
the previous hash) — `verify_chain()` runs at boot and on demand from the dashboard, so tampering
is detectable, not just discouraged. Logged: every security decision, mode/privacy change,
kill/panic event, config change, tool execution with side effects, memory deletion, and plugin
lifecycle event. The audit log itself is designed to never contain secrets or raw private content:
a target is stored without URL user info, parameters and anything shaped like a secret.

Retention removes expired entries and records each removed stretch (first and last number, the hash
before and after), so the chain still verifies and a row missing for any other reason still breaks
it. Routine entries (a request let through, an allowed read) have the short period
(`security.audit.retention_days_normal`), everything else the long one
(`retention_days_security`). The newest entry and the newest kill switch state are never removed.
The record of a removed stretch is protected like the log itself, not by a key.

A write that fails is not silent: the health entry `security.audit_write` reports it. A tool call of
medium risk or higher is recorded *before* it runs and is refused when that record cannot be
written (fail closed). Reading, Stopp, privacy changes and the kill switch never wait for the log:
making Nox do less must always work.

## PIN

Protects: hard-prohibition-adjacent settings, profile rule edits, an audit-log reset, and resuming
after a *security-path* kill (see "Kill switch" above — a user-initiated kill needs no PIN).
Stored as an Argon2id hash in the keyring (`nox/security/pin`); 5 failed attempts trigger a 15
minute lockout, itself audited, and a correct PIN starts the count again. A new PIN has at least
6 characters. It is set, changed and removed on the computer Nox runs on - never from a paired
device - in the dashboard (the first start offers it; later Settings, "Privacy and security") or with
`nox pin set` and `nox pin remove` while Nox is running (both ask with hidden input). Changing and
removing need the old PIN, and wrong ones count towards the lockout. Removing it switches off network
access (`ipc.lan.enabled`, `ipc.lan.allow_public_clients`) and computer control
(`desktop.computer_use.enabled`) at once; if that cannot be saved, the PIN stays. The network
listener and the node listener close, ending the sessions of paired devices, nodes and satellites.
With a PIN set, switching on a learned skill asks for it. A shorter one set earlier keeps working;
after it is used, the health entry `security.pin` suggests a longer one.

**What does not get past it.** A recording consent is stored with the PIN, in the dashboard; while
a change would ask for the PIN, the `consent.grant` tool of a conversation refuses and says so.
That a PIN was set is noted in the database next to the attempt counter: with another
`security.secret_store`, or an emptied keyring, the PIN counts as set and cannot be verified, so
everything that needs it stays closed until the earlier store is back or `nox pin reset` has run.
A lockout ends only when both the date and the computer's running time say 15 minutes have passed;
after a restart of the computer the running time counts from that start, so a date set forward
ends nothing and the wait is never longer than 15 minutes.

**Forgotten PIN.** Quit Nox and open "Nox - reset the PIN" in the Windows Start menu (it runs
`nox pin reset`; elsewhere run that command yourself). It removes the PIN without the old one,
switches off the same network access and computer control, and works only at the computer Nox runs
on: there is no IPC request for it (no dashboard or phone can ask), it asks for a terminal, Nox
stopped, and a typed confirmation. The audit entry `pin.reset` is written first; if it cannot be
written, the PIN stays. It lifts no stop. The terminal check is no boundary against a program in
the same user account: such a program can make a terminal of its own, and it could remove the PIN
from the secret store by hand anyway. The command makes that way visible in the log.

**In the dashboard.** A change to a security or privacy setting or a preset, and adding, approving
or switching on an MCP server, go out without a PIN first; if the core refuses for want of one, a
dialog asks and sends the same request again. The PIN is held only in that field (or the form's own
PIN field), emptied after each attempt, and never stored or logged by the dashboard.

## Command sandbox on Linux

Commands, self-built skills and foreign MCP servers run in `nox.sandbox`; on Linux and the
Raspberry Pi that is bubblewrap (`bwrap`):

- **Filesystem:** the system read-only, the work directory the only writable place, a private
  `/tmp`, `/dev` and `/proc`, no home directory and nothing of Nox's own folder.
- **Network:** every run gets its own network namespace with only its own loopback - no route
  to the internet, the LAN, the Home Assistant host or services on the host's loopback (abstract
  Unix sockets are per namespace, so the host's D-Bus/X11 are out of reach too).
- **Declared egress** adds exactly one path, and it is not a network path: the run's egress proxy
  listens on a Unix socket in a private `0700` directory, bwrap binds that one socket read-only
  into the sandbox, and a stdlib-only forwarder relays the sandbox's `127.0.0.1:3128` to it. The
  forwarder never parses or dials anything; the proxy outside checks the per-run credentials
  (passed in the environment, never on a command line), the declaration and `NetGuard`
  (loopback, private, link-local/metadata and the Home Assistant host are refused, even for `*`).
  Plain-HTTP clients must tunnel (`CONNECT`); the sandbox proxy does not forward `GET http://…`.
- **Ceilings:** memory and process limits through the service's delegated cgroup
  (`nox.service`: `Delegate=memory pids`), a `systemd-run` scope where one is allowed, otherwise
  none - `Sandbox.guarantees()` says which.
- **No nested namespaces:** with bwrap 0.8+ the sandbox's user namespace forbids creating
  further ones (`--disable-userns`); older bwrap is reported in `guarantees()`. On Ubuntu 23.10+
  the installer gives only Nox's own bwrap copy (executable by the `nox` user alone) an AppArmor
  profile that allows user namespaces - the system's `bwrap` stays restricted. What it starts is
  stacked under a second profile that denies every capability and new user namespaces, on top of
  bwrap's own capability drop and `--disable-userns` (the copy is refused if it is older than 0.8
  or differs from `/usr/bin/bwrap`, and when the sandbox is built Nox reads the AppArmor label of a
  process the copy started: unless it carries `nox-bwrap-sandboxed`, the stack did not apply and
  the sandbox fails closed).
- **Environment:** bwrap, systemd-run and the cgroup trampoline run with a fixed environment
  (`PATH`, `LANG`; plus the bus variables `systemd-run --user` needs). The child's own variables
  - a server's settings, the proxy credentials - reach bwrap through a pipe (`--clearenv`,
  `--args <fd>`), never its command line or its environment, and only names on the allowlist
  (`model.checked_env`) are accepted at all.
- **Fail closed:** bwrap and the egress path are probed when the sandbox is built. If bwrap
  cannot build its namespaces, nothing runs - no command, no skill test, no local MCP server
  (only the user's `mcp.allow_unsandboxed` starts those as plain processes); if only the egress path fails, runs without declared
  egress still work and declared egress is refused.

**Disk and egress, Linux and Windows.** A run is ended when its work folder grows past
`Limits.disk_bytes` (2 GiB); this is measured from outside, so deleted files still held open and
alternate data streams are not counted, and only a quota of the kernel would close that. The egress
proxy of a run serves at most 64 connections at once, closes one on which nothing moved for five
minutes and passes at most 2 GiB in both directions together.

For this, `nox.service` allows the namespaces bwrap creates and the `@mount` system calls inside
them, and does not over-mount `/proc` (`ProtectKernelTunables=`/`ProtectKernelLogs=` would make
the kernel refuse the sandbox its own `/proc`). The core itself still holds no capabilities.
This is a deliberate trade-off: the unit cannot set `RestrictNamespaces=` or deny `@mount` for the
core, so code running *as the core* could create user namespaces and mount inside them (still
without capabilities in the initial namespace, and on Ubuntu only through Nox's own bwrap copy).
What the sandbox runs gets neither: bwrap's `--disable-userns`, its capability drop and, on
Ubuntu, the stacked AppArmor profile forbid both.

## Command sandbox on Windows

On Windows the same `nox.sandbox` runs each workload in an **AppContainer** (`nox.sandbox.windows`),
falling back to a low-integrity token only where no AppContainer profile can be created:

- **Containers:** shell commands run in `Nox.Sandbox`; every other workload class (each MCP server,
  skill and skill test) gets one container of a fixed pool, `Nox.Sandbox.w000` to
  `Nox.Sandbox.w127` (`nox.sandbox.containers`). Slots are assigned first come, first served, and
  recorded in `<nox home>/sandbox/container-slots.json`; a workload's name never picks its slot, a
  slot never passes to a second workload class, and a full pool refuses the run. The pool is fixed
  so the container SIDs - a pure function of the name - are known at install time. **Limit:** a
  slot is never freed, not even when its workload is removed (its profile folder could still hold
  what the first workload left, and a second class must never see it). One Nox home can therefore
  run at most 128 distinct non-shell workload classes over its lifetime; the 129th is refused with
  a message saying so. Deleting `container-slots.json` resets the table only together with
  `nox sandbox reset` and a fresh Nox home - it is not done automatically.
- **Filesystem and secrets:** no capabilities, so no user files, no credential store; the work
  folder is ACL'd to the user, SYSTEM and the run's own container SID only. Python runs get read
  access to Nox's own runtime folders, recorded and removed by `nox sandbox reset`.
- **Network without the rules:** no internet or LAN capability. Loopback isolation, which should
  keep a container off the host's loopback services, is **not enforced on every Windows build**
  (measured on Windows 11 build 26200 with the firewall on and no loopback exemption: a container
  reached any host loopback listener).
- **Network rules (installer, one UAC prompt) - an allowlist by construction:** the installer's task
  "Keep sandboxed commands away from this computer's local services and the home network" adds
  persistent **Windows Filtering Platform** filters - one provider, one sublayer with the highest
  weight, six filters per container SID (shell's and all 128 pool slots):
  1. at the outbound connect layer and the inbound accept layer, IPv4 and IPv6: a **hard block of
     everything** (weight 1, clears the action right);
  2. the one exception, weight 15: TCP to `127.0.0.1` on **that container's own block** of four
     forwarder ports at the connect layer (shell's container 47100-47103, pool slot *n*
     47104+4*n ... 47107+4*n; all blocks together are 47100-47615, below Windows' dynamic port
     range), and the forwarder accepting exactly such a connection at the accept layer. The blocks
     never overlap, so a workload cannot even connect to another workload's forwarder. Four ports
     per container because concurrent runs of one workload class share its container.

  There is no list of private ranges to keep complete: loopback, the LAN, this computer's own LAN
  and VPN addresses, IPv4-mapped `::ffff:0:0/96`, NAT64, 6to4 `2002::/16`, Teredo and the public
  internet are all covered by the block of everything. WFP rather than Defender Firewall rules: the
  filters live in Nox's own top sublayer and the blocks clear the action right, so no permit
  elsewhere - Windows' own loopback handling, a third-party firewall's rules - opens them; and they
  are enforced by the Base Filtering Engine even when a third-party firewall has replaced Defender
  Firewall. `nox sandbox firewall show` prints every filter.
- **No code from a user-writable folder ever runs elevated.** Nox installs per user into
  `%LOCALAPPDATA%\Programs\Nox`, which the user's account (and so any malware running as that
  user) can change - a `.pth` file, the standard-library zip or a DLL next to `python.exe` would
  run with administrator rights if that Python were started elevated. So the elevated step never
  starts Nox's Python. It starts the system's own
  `%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe` (by full path, `-NoProfile`) with a
  short bootstrap on its command line that reads the helper script `nox-sandbox-rules.ps1` into
  memory, checks its **SHA-256 against the value pinned into the installer at build time**, and
  runs exactly the bytes it checked - a copy changed before the check is refused, one changed after
  it is never read again. **No value is ever embedded as PowerShell source** in that elevated
  command line: the helper's paths arrive as the hex digits of their UTF-16 code units and are
  decoded by the bootstrap, so no character of a path (an apostrophe, a typographic quote U+2018 to
  U+201F that PowerShell also reads as a quote, `$`, a backtick) can end a string literal. As a
  second line of defence, the installer (`SandboxPathSafe`) and `wfp_helper.path_is_safe` refuse a
  path with quotes, typographic quotes, `$`, backtick, `;`, `&` or control characters before
  anything starts; letters outside ASCII (a user name like "Jürgen") stay allowed. The action is
  one of three fixed words. The helper (`nox.sandbox.wfp_helper`) is self-contained: .NET only, no
  cmdlet (so no module autoload from a user-writable module path), no compiler and no temporary
  file (the WFP calls are P/Invoke methods emitted in memory, `fwpuclnt.dll` by its full system
  path), and no input but its action - it derives the container names, SIDs and filter keys
  itself, exactly as Nox does (a CI test runs it and compares the output line by line).
- **Protected copy and status:** the elevated install first stores the verified bytes in
  `%ProgramFiles%\Nox Sandbox Rules\nox-sandbox-rules.ps1`. The folder gets an explicit, protected
  ACL - Administrators and SYSTEM full control, Users read and execute, owner Administrators,
  inheritance from Program Files cut - and the helper reads the ACL of the folder and the file back
  and refuses if anyone else could write, own or re-ACL them (or if the folder is a reparse
  point). The result goes to `HKLM\SOFTWARE\Nox\SandboxRules` (admin-write, user-read), never to a
  file in the user's temp folder. Uninstall runs **that protected copy** when its SHA-256 still
  matches the pinned one (else the equally checked copy in the install folder), removes every
  filter of Nox's provider - whoever added it, an older build or its command line included - the
  sublayer, the provider, the status key and the protected folder. It does so whenever the rules
  may be there (the folder, the status key, or Nox's provider found by a non-elevated check),
  independent of the install task. The installer writes a fresh uninstall log
  (`UninstallLogMode=overwrite`), so an older build's elevated `python.exe` uninstall step never
  runs again.
- **The command line refuses:** `nox sandbox firewall install|remove` (and `python -m
  nox.sandbox.wfp install|remove`) never change the rules - elevated or not, they refuse and print
  the protected helper's command for an administrator prompt - by absolute paths from the Windows
  API, never `%SystemRoot%`/`%ProgramFiles%`, which the user's own environment can redirect;
  `show` works for anyone.
- **The probe decides:** the first run measures whether a container reaches a host loopback listener
  (`host_loopback_reachable`). Only an explicit "refused" report counts as confined, and only while
  nothing on the host listens in the forwarder's port range; then `confines_network` is true, the
  AppContainer counts as strong and shell commands run without `hands.accept_weak_sandbox`. A
  timeout, a crash, a connection or an unknown listener table counts as reachable (fail closed).
  The rules are never assumed: without them, or if they do not take effect, the probe says so.
- **The weaker sandbox ends on a date:** `hands.accept_weak_sandbox` only counts together with
  `hands.accept_weak_sandbox_until`, at most 7 days ahead.
- **Declared egress:** the run's proxy listens on a named pipe whose DACL names only the run's
  container SID; a forwarder in the same container listens on `127.0.0.1` in that container's port
  block and relays into the pipe. The proxy checks the per-run credentials (random per run, `407`
  for anything else - another run's credentials included), the declaration and `NetGuard`.
  **Before every run that uses the forwarder**, Nox checks the listener table: the forwarder's port
  must be held by the forwarder process Nox just started, identified by PID *and* creation time
  (a reused PID does not match; Nox also holds the process handle, so the PID cannot be reused
  while the run lives), and every other listener in the container's block must be one of Nox's
  own live forwarders. **While the run lives** the same check repeats every 1.5 seconds; a foreign
  listener that appears in the block, or a forwarder that lost its port, ends the run (a finished
  `run` is reported as refused, a long-running `start`ed process is killed). Otherwise - a foreign
  listener, an owner that cannot be read, a table that cannot be listed - the run is refused (fail
  closed) instead of being given a path to a listener that is not Nox's.
- **Why not one port and one permit per run:** the filters are added once, by the elevated
  installer step; Nox itself never runs as an administrator, so it cannot add or change a WFP
  filter per run. The per-container block is the narrowest scope fixed rules can give.

Known limits, accepted:

- A **host** program that starts listening inside a container's port block *during* a run could be
  reached from that container for at most one check interval (1.5 s) before the run is ended.
- Windows can **reserve** a container's port block at boot (an excluded port range, typically
  Hyper-V, WSL or Docker). The forwarder then finds no free port and the run is refused, with the
  reserved range and `netsh interface ipv4 show excludedportrange protocol=tcp` named in the error;
  the fixed rules cannot move the block elsewhere.
- The probe measures shell's container; the pool containers carry the same filters, built from the
  same code, but are not probed one by one.
- With the rules in place a workload cannot reach its **own** loopback outside the forwarder range
  (a skill test that starts a local server and connects to it fails).
- UAC is the boundary Nox relies on, and Microsoft does not treat UAC as a security boundary
  against malware already running as the same user: such malware can show its own UAC prompt, or
  inject into elevated .NET processes through per-user environment settings. Nox's step adds no
  new path - the code it runs elevated comes only from the pinned bytes - but it cannot close these
  generic ones.
- If the uninstall's UAC prompt is declined, the filters stay. They only ever match Nox's own
  container SIDs; run the protected helper's `uninstall` from an administrator prompt
  (`nox sandbox firewall remove` prints the command) to remove them.
- The real install/remove against the Base Filtering Engine is exercised only where CI runs as an
  administrator (the hosted Windows runners do, `NOX_WFP_LIVE=1`); a clean-VM pass of the whole
  installer (install with the rules, `nox sandbox firewall show`, the probe reports confined, a
  shell command and declared egress work, uninstall leaves no filter) is still to be done by hand.

## Plugin sandboxing boundary

A plugin is a manifest (`plugins/<id>/manifest.yaml`) plus a worker process; nothing is spawned
before its manifest validates. A plugin can only: register tools inside its own `<id>.` namespace
(never a hard-prohibited name), emit/listen to the exact event names its manifest lists, read the
exact `nox/<id>/...` secret names it declared (the core resolves them; the value never persists in
the plugin process beyond the call), and reach only the `host:port` entries in its own
`network.egress` list — authorized against the *active profile's* allow-lists by the core before
the worker is ever spawned, then enforced a second time inside the worker by its own scoped
`EgressGuard`. Nothing a plugin does can widen what the core already validated. See
`PLUGIN_AUTHORING.md` for the manifest schema and full detail.

## External MCP servers

Nox can use other people's MCP servers (`mcp.servers`, or "Faehigkeit hinzufuegen" in the
dashboard). Their tools appear as `mcp.<server>.<tool>`, always risk **medium** (the permission
engine asks; "remember" is a grant for that one tool) unless the *user* marked a tool read-only -
what a server claims about itself (`readOnlyHint`) is shown, never trusted. Before a server starts:
`npx`/`uvx`/`pipx run`/`pnpm dlx` commands must name the exact version the user pinned; a shell is
never the program; environment values and headers that look like credentials must be secret
references `secret:nox/mcp/<id>/<name>` resolved from the secret store at start; variables that
change what code an interpreter loads (`NODE_OPTIONS`, `PYTHONPATH`, `LD_PRELOAD`, ...) and Nox's
own are refused; remote servers need HTTPS (plain HTTP only to loopback), go through the egress
guard and never to the Home Assistant host. The first start, and every start after the command
changed, waits for the user's approval of that exact command (bound to a fingerprint). Names are
checked against the hard prohibitions in every spelling, the reserved namespaces (`security`,
`home`, `desktop`, `game`, `permission`, `mcp`) and the home boundary; descriptions and schemas
are cut, cleaned of control and direction-override characters and labelled as untrusted data;
results are labelled the same way. A call whose arguments name a lock, alarm, valve or garage door
is refused before the server sees it, and a server that uses the network is not called in the
privacy modes private and offline. The client offers servers nothing - no sampling, no roots, no
elicitation. Where the sandbox can be built, a local server runs inside it (`Sandbox.start`,
its own private work folder, no egress unless it declares network and lists its targets in
`hosts` (`host` means port 443, or `host:port`; public hosts only, through its own proxy, with the same network guard as a shell command - the Home Assistant host and its
addresses refused, every egress decision audited). Where it cannot (no backend, `bwrap` missing
or not the pinned build, the user-namespace probe failing, any other error), local servers fail
closed: none is started and its status says why (`blocked`). Only `mcp.allow_unsandboxed: true`,
set by the user in `user.yaml` (not a dashboard setting, not reachable by any tool), runs them
without the sandbox and without the `hosts` limit - with the plugin workers' environment allow-list, inside the core's job
object, without a console window: process hygiene, not isolation; the dashboard says
`sandboxed: false`. Every tool of a remote server, and of a local server that declares network,
is a network tool for the permission engine: refused in private and offline, and asked again in a
conversation that holds untrusted content, even when the user marked it read-only. Removing or switching off a server and approving a changed command revoke
every "remember" for its tools (`session:mcp/<id>.`).

## Coding sessions

A coding session is a Claude Code session with `--tools Read,Edit,Write,Glob,Grep` - no shell - on
one workspace. It gets its own fixed settings only (`--setting-sources ""`, `--settings`,
`--disable-slash-commands`): no settings file, hooks, plugins, project instructions or auto-memory,
neither the user's nor the workspace's.

## Self-built skills

`skill.learn` (risk high) lets Nox build a missing capability as a plugin under `<nox home>`, never
in its source tree. The builder is a Claude Code session with `--tools Read,Edit,Write,Glob,Grep`
on one work folder - no shell. What it may read or write is pinned, not left to the CLI's
defaults: `dontAsk` mode with exactly `Read(./**)` and `Edit(./**)` allowed (its work folder; Read
binds Glob and Grep, Edit binds Write) and `--setting-sources ""`, so no settings file - not even
one it wrote into its own folder - can widen that; a canary next to the folder stays unread
(`tests/integration/test_skill_builder_isolation.py`). The confirmation shows the whole wish, and
the wish reaches the builder with its delimiter tags defused. The core, not the model, then checks the result: manifest, id and
tool names (reserved namespaces, hard prohibitions, home boundary, core namespaces), every tool at
least risk medium, events only in its own namespace, egress only to declared public hosts (never
loopback, LAN or the Home Assistant host, and every URL in the source must be declared), and a
static scan (`nox.skills.scan`) - an allow-list of imports, module attributes and names - as
defence in depth.

**The sandbox is the boundary.** A skill's tests and its worker run only inside `nox.sandbox`
(AppContainer / `bwrap`), never as a process with the user's rights: no hub token, no access to
`<nox home>` or the keyring, egress only to the hosts its manifest declares through the process's
own proxy. Its files reach the sandbox as a bundle on stdin; the worker speaks JSON lines and the
core relays only `plugin.register`, `plugin.secret.get` (declared secrets, per call), `state.get`
and `worker.heartbeat`, plus the events the manifest declares. Without a sandbox that hides files
and secrets (`Guarantees.strong`) nothing is learned or switched on (fail closed). **The test
verdict is advisory, not a security control:** the same model writes the skill and its tests, so a
hostile skill can always pass its own tests; the summary says so. Reviews that call the verdict
forgeable are right, and that is accepted here.

A passing version is frozen and bound by a hash; activation is the user's click in the dashboard -
never a tool - and needs the PIN (when one is set) only when the skill wants a host outside the
allow-list or a secret. An approved host belongs to that skill only; deactivating, forgetting or
replacing the skill drops it and every "remember" for its tools. `skill.*` is never rememberable.
Learning is offered only for a missing capability: forbidden wishes are refused and a disabled
capability gets its fix. Everything is audited; "Vergessen" deletes it with its versions.

## Watchers

A watcher (`watch.create`, risk medium, asks every time - never remembered) calls exactly one
tool on an interval of at least five minutes and reports through the proactive service. The tool
must declare no side effects and be risk read, or be one of the named read-only fetchers
(`web.fetch`, `web.search`); the confirmation shows the address a fetcher will call. This is
checked again before every run, so a tool re-registered with more power is never called. The
condition is data (`lt`/`gt`/`contains`/`changed` on a dotted path), never code; a threshold must
come from the user or from memory, never a guess.

## IPC authentication

The local WebSocket hub is loopback-only, versioned, and requires a per-client session token
(issued by the core at startup, stored under `%APPDATA%\Nox\runtime`) — every connecting client is
assigned a role (`supervisor`, `shell`, `dashboard`, `pet`, `worker`, `plugin`, `remote`, `mcp`), and
requests are checked against a per-role allow-list plus rate limits, not just "authenticated =
trusted". Security-sensitive requests (e.g. kill-switch resume) further restrict which roles may
even attempt them, regardless of token validity — see "Kill switch" above for a concrete example.

## Native tool calling and the MCP bridge

Language models call Nox's tools natively, and every call still goes through the same pipeline as
a click in the dashboard: `ToolLoop` -> `ToolExecutor` -> `PermissionEngine` -> audit. What the
model is allowed to reach is decided in code, below it:

- **Per-turn offer, token and budget.** Each chat turn opens a turn with the tools usable right
  now (profile, mode, privacy), a random token, and a `TurnBudget` (20 calls, 180 s, no fourth try
  of an identical failing call). A call outside the offer, after the turn ended, or past the
  budget is refused before the executor sees it, and the current offer is checked again on every
  call: a tool the profile, mode or privacy took away during the turn is refused.
- **Privacy mid-turn.** The gate asks before every call whether cloud models are still allowed;
  a switch to private or offline ends all open turns and interrupts Claude Code's answer. Turns
  said while cloud models were not allowed are stored marked private (sticky for the whole turn,
  question and answer alike) and never sent to a cloud provider later, not even as history;
  turns in privacy mode private are not stored at all.
- **Claude Code** runs as one long-lived process per core with its own tools switched off
  (`--tools ""`) and Nox's tools served over MCP by `python -m nox.mcp.bridge`
  (`--mcp-config <file> --strict-mcp-config --allowedTools mcp__nox__*`; the pre-approval only
  stops the CLI from asking itself - Nox decides). It ignores user and project settings, hooks,
  plugins, skills and auto-memory (`--setting-sources ""`, `--disable-slash-commands`,
  `autoMemoryEnabled: false` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY`), runs in a working folder of
  its own under the system temp folder with a home folder of its own, and gets an allow-listed
  environment: no Nox token or secret and nothing of an outer Claude Code session; only
  `CLAUDE_CONFIG_DIR` points at the user's Claude Code configuration, for the login.
  `tests/integration/test_claude_isolation.py` proves it with canaries (CLAUDE.md files around the
  working folder, hooks, the home folder, auto-memory). Anthropic's web search is allowed only in
  privacy mode full/balanced and at most five times per turn. Tool results reach the model as
  marked untrusted data.
- **Cost.** `ai.providers.claude_code.max_budget_usd` is enforced per answer while it runs, from
  the usage Claude Code streams (a conservative estimate at list prices); the answer is stopped
  with a sentence saying so. The CLI's own `--max-budget-usd` counts a whole session and is only
  the outer cap.
- **IPC role `mcp`.** The bridge authenticates once with a one-time token bound to the role and to
  its client id (a worker token cannot open the role, nor its token a worker role); the MCP config
  file that carries it is owner-only and deleted as soon as the bridge is connected. The role can
  call exactly `mcp.tools.list` and `mcp.tools.call`, receives no events and may not subscribe.
  Every call must carry the token of the open turn, which the core hands the bridge right before
  the turn, which works only for that bridge, and which dies with the turn. A bridge that drops
  out unexpectedly gets the session replaced before the next turn.
- **Kill switch.** It kills the Claude Code process tree - including the bridge, which Windows
  would otherwise leave running (a job object per session, psutil as fallback, never waiting on
  the event loop) - within a second, also while a session is still starting or the previous one
  is closing, ends every open turn (running handlers are cancelled), and nothing restarts until
  resume. After three failed starts or control requests the warm session is given up for the run:
  turns go to one-shot Claude without tools, and the provider card says so.
- **Local models.** Ollama gets the offer in its native `tools` field when the model declares
  support, otherwise as the text protocol (`NOX_TOOL_CALL`), parsed inside the provider so the
  line is never shown or spoken. Both end in the same tool loop.

## Security test obligations

Every control above has negative tests, not just positive/happy-path coverage: a denied tool, a
hard-prohibition bypass attempt via config removal, PRIVATE mode with a cloud provider selected, a
capture attempt while a zone is active, a kill switch triggered during streaming TTS, an audit
chain tamper, a secret appearing in a log line, an unauthenticated IPC client, and a
wrong-role request. These are tracked as a standing obligation and are part
of what `EXTERNAL_SECURITY_REVIEW.md` asks a reviewer to confirm is green before relying on this
document.

## Settings, secrets and the Twitch login

Settings are writable through `nox.settings`, and the write path is deliberately narrower than
the read path:

- **Configuration** — `config.set` accepts only an explicit allow-list of dotted paths
  (`nox.settings.schema.EDITABLE_PATHS`). Hard prohibitions, filesystem roots, profile rules,
  supervisor command lines and the IPC/token settings are not on it, so nothing reachable from the
  UI can widen what the security core enforces. Every value is validated by the configuration
  models themselves before anything is written, the write goes to the User layer (`user.yaml`)
  only — never to `config/defaults.yaml` — and the change is audited by path. Values are never
  audited, logged or put into the `settings.changed` event: a setting can hold a display name, a
  channel or a hotkey, and none of those belong in an append-only log.
- **Secrets** — `secrets.set` / `secrets.delete` accept only the six known names
  (`nox/twitch/*`, `nox/obs/websocket_password`, `nox/telegram/bot_token`). `nox/security/pin`
  is not among them; the PIN keeps its own path. There is no `secrets.get`: the UI can ask whether
  a secret is present, never what it is. Writes are rate-limited (10/minute) and, whenever a PIN is
  configured, require that PIN — verified the same way resuming from a security-path kill is.
- **Twitch login** — the OAuth 2.0 Device Code Grant (`nox.settings.twitch_auth`) replaces pasting
  a token by hand. It is a public client: no client secret is stored, the requested scopes are
  exactly `chat:read chat:edit`, and the access and refresh tokens go straight into the keyring.
  Every request goes through `core.security.egress.client()`, so `id.twitch.tv:443` has to be on
  the active profile's allow-list and the flow is impossible in privacy mode PRIVATE or OFFLINE.
  The refresh runs in the core, not in the Twitch plugin worker: a plugin may read its declared
  secrets but never write one, and that boundary is not relaxed for convenience.
- **Personality** — the character text lives in `<data_dir>/personality.md`, editable by the user
  (`personality.set`, or any text editor). The operating rules in the system prompt stay in code:
  the untrusted-data rule, "you cannot execute anything yourself" and "never reveal secrets" are
  security controls, and a security control that a text field can delete is not one.

All ten requests are registered for the `shell` and `dashboard` roles only — never `plugin`,
`worker`, `pet`, `supervisor` or the `remote` role a paired phone gets.

## Signed releases

Updates are code that runs as root on a server, so they are checked against a signature, not just
a checksum ([`RELEASES.md`](RELEASES.md)). Each release carries `release-manifest.json` (version,
tag, source commit, every file with size and SHA-256) and an Ed25519 signature by the project's
release key. `scripts/install-linux.sh` and `nox update` - the latter with the *running* version's
`nox release verify`, before the new version's installer runs - refuse a release when the manifest
is missing, its signature is invalid or made by a key that is not trusted or has expired, it names
another tag or commit, or it is older than the newest release the machine already accepted
(rollback protection; a deliberate downgrade needs `--allow-downgrade`). Files are then accepted
only with the size and SHA-256 the signed manifest lists. The trusted public keys are built into
each release with an expiry date, which is how keys are rotated; the private key never enters the
repository and is only available to the release workflow's protected `release-signing`
environment. While no key is configured, every verifier says "not configured" and nothing claims
to be verified. Negative tests: `tests/unit/release/` and the "Signed releases" step of the Linux
installer CI job.

## Nodes (`nox node`)

A node is Nox on another PC in the home, paired like a phone but holding a **client
certificate** of this installation's authority instead of a token. Every call to a node passes
two gates - the core's permission engine with a device-bound target, then the node's own
`NodeGate` - and either can refuse. Every limit this design accepts is listed in one place,
[Accepted limits (nodes)](#accepted-limits-nodes). What protects the core (`nox.node`,
`nox.lan.tls`):

- **Pairing pins the authority.** The pairing link (`nox-node://pair?h=..&p=..&c=..&fp=..`, shown
  on a trusted session - the dashboard on this machine, or a paired device with the PIN)
  carries the authority's SHA-256 fingerprint, so the new node refuses a look-alike before it
  sends the code. `POST /api/node/pair` refuses any request with an `Origin` header (no browser),
  shares the pairing rate limit, and costs no code for a malformed certificate request.
- **What the authority signs.** Only the request's P-256 key is used, with proof of possession;
  the certificate says `CN=node:<id>`, SAN `urn:nox:node:<id>`, EKU clientAuth only, not a CA,
  30 days. Whatever else the node asked for is ignored.
- **The node listener** (`ipc.lan.node_port`, 47844) is separate from the dashboard's: TLS 1.3
  only, client certificate required. After the handshake and before the WebSocket upgrade, the
  certificate must be a node certificate whose serial was issued to that node and is not on the
  denylist, whose pairing is not revoked, and whose key is the paired one. The standard library
  has no verify callback inside the handshake; nothing is read from the peer before this check.
  A TLS handshake gets 5 s, the HTTP upgrade and the `initialize` 5 s each; after the certificate
  check at most 2 connections per node wait for their hello (a newer one displaces the oldest, so
  one node - or one address behind a NAT - never locks out another) and 16 in total. Before the
  certificate is known only the handshake timeout and the listen backlog bound a connection -
  a flood from the home network can cost CPU, never access.
- **Role `node`** never reaches the hub (`HUBLESS_ROLES`, no events). On its listener a node may
  send only `nox.node.wire.protocol.NODE_TO_CORE`; the first message must be `initialize`, models
  forbid unknown fields, a frame is at most 1 MiB and a chunked result 8 MiB. Five refused
  messages close the connection. A node's `security.kill` always engages the kill switch while
  Nox runs - stopping is always safe, so a compromised node can at worst stop Nox until
  "Fortsetzen" - and is never throttled then; while Nox is already stopped, repeats change
  nothing, are answered `already_engaged` and audited at most once per 10 s.
- **Revocation** (`node.unpair`) revokes the pairing and every certificate of the node, sends
  `nox/revoked` and closes the connection in under a second; a node revoked while offline is
  refused on its next handshake.

On the node itself (`nox node`, [`NODES.md`](NODES.md)) - a compromised core can send
well-formed calls with valid receipts, so **for its hard limits the node treats the core as
untrusted** and decides on its own authority (`nox.node.device.gate.NodeGate`). A disabled group, a hard
prohibition, the game lock and the device's own dialog for high risk are refused or asked on the
node even when the core is patched to allow everything (tested with a deliberately
permissive core in `tests/unit/node/test_agent.py`). `game.input.send` is
never possible on any device. Nodes add no path around the home boundary: Nox has no tool for
locks, alarm panels, garage doors and valves, and refuses them in code for every channel,
voice satellites included (`nox.home.boundary`).

- **Pairing pins the authority** before the code leaves the device: the authority is fetched,
  hashed and compared with the link's fingerprint; a mismatch sends nothing. The answer must be a
  certificate for the node's own key from the pinned authority. Later connections trust only the
  pinned authority (TLS 1.3); a stored authority that no longer matches the pin stops the node.
- **The key never leaves the device**; it is encrypted with a passphrase in the OS keyring where
  there is one. On a headless Linux node only its 0600 mode protects it
  ([accepted](#accepted-limits-nodes)).
- **The gate, before any handler:** hard prohibitions (the core's immutable list, by name and
  glob), known tools only, the tool's capability group enabled in the device's `node.yaml` and not
  narrowed by the core, the risk ceiling `max_risk` (default high, critical never) and the core
  may not claim a lower risk than the node's own; a **signed core receipt** for every call with
  a side effect, checked *before* any argument is looked at: an Ed25519 signature by the core's
  receipt key (pinned at pairing) over call id, this node and this core, tool, the hash of the
  NFC-normalised arguments, risk, who decided on the core (`user`, `grant`, `profile`,
  `device`), delegation, taint, issue time and deadline (at most 60 s after issue, on the core's
  clock as measured from its pings); missing, altered, for another node, from the future,
  expired or replayed -> refused. The arguments are normalised once; the same text is hashed,
  shown and run. Then strict argument models and a **text-only** check: no argument may name the
  node's own folder, and any path alias that only the file system could resolve (`..`, `~`,
  8.3 short names, UNC and device paths) is refused - the gate never resolves, expands or opens
  anything the core sent (a UNC path would otherwise make Windows reach out over SMB). The real
  path is checked by a file tool at the moment it opens it; every node tool with a side effect
  must declare that (`path_safe`) or it is not offered. Then the node's **own budget** (60 side
  effects and 5 high-risk calls per hour by default, charged at the higher of the node's and the
  core's risk, read back from the node's audit after a restart). The core can only narrow the
  groups (`nox/policy`).
- **High risk is confirmed on the device itself**: whenever the node's tool,
  the core's receipt or the core's delegation says high, the node asks in a system dialog on that
  device - every argument in full (control characters escaped, no markup; too long or not
  valid Unicode -> refused, never cut), a warning when the conversation held foreign content,
  60 s, default **no**; a broken dialog is a no, and a "yes" within 1.5 s (a reflex or a stray
  key) is a no. While it is open, every other running call with a side effect is stopped and
  new ones are refused (only reads go on). Risk levels are compared by rank, never by spelling:
  "critical" from the core counts at least as high, and an unknown value as the highest. Linux uses zenity only (`--default-cancel`, `--no-markup`). The core leaves the
  question to the device only when the node said at `initialize` that it can ask; otherwise the
  core asks itself, and a node without a screen runs high risk only when a **person** confirmed
  it on the core (`decided_by: user`) and `trust_core_for_high` was confirmed on that device
  (`nox node allow trust_core_for_high`; [accepted limit](#accepted-limits-nodes)). The answer comes back as
  `nox/confirm_result` and is audited on both sides. A real presence check on the device
  (Windows Hello, polkit) is a later task.
- **Stopping:** the core's kill switch sends `nox/kill` to every node over the open sockets; a
  node cancels every running call at once, answers `nox/killed` and refuses everything until
  `nox/resume` - under a second to five nodes on loopback in the test suite (the real-hardware
  p99 is on the release checklist). Dead man: no word from the core for
  3 s while a side effect runs -> that call is aborted and the node refuses everything until the
  core has pinged it three times in a row while not stopped; every `nox/pong` tells the core why
  a node refuses (`state`). `nox node stop` on the device stops it there and the core
  everywhere; only the device lifts it (`nox node resume`). A session ends when its certificate
  does.
- **Widening needs a person at the device:** `nox-node allow` only in an interactive terminal
  and after a typed "yes" (`j`/`y`) - a boundary against the core and remote tools, **not**
  against a local process of the same user. **Not while Nox controls the PC:** the node keeps a
  marker in its folder while a computer-use session runs, and every command that widens
  something (`allow`, `games remove`, `voice unmute`, `obs resume`, `resume`, `update`,
  `pair --again`) refuses while it says a session runs - or cannot be read (fail closed). The
  session's dialog says it in plain words ("Nox steuert bis {n} min Maus und Tastatur und kann in
  dieser Zeit alles, was du an diesem PC kannst"), and the click guard counts terminal windows
  (console hosts, Windows Terminal, PowerShell) whose process tree runs Nox as Nox's own
  windows. This narrows the gap, it does not close it: computer use on a node is user-level
  control during a confirmed session, so anything the user can do with a mouse and keyboard
  outside Nox's windows and the blocked combinations remains possible ([accepted limit](#accepted-limits-nodes); a real presence check,
  Windows Hello / UAC consent or polkit, is a later task). The confirmed manifest is recorded in the node's audit trail with an HMAC under a
  key made at pairing (OS keyring, else `manifest.key` 0600 in the node folder); the MAC covers
  the entry's place in the chain and a counter kept with the key, so an old confirmation appended
  again is rejected. Pairing confirms only the defaults, never a `node.yaml` that was there.
  The node applies `node.yaml` only as far as a valid confirmation reaches; an edit of the file
  widens nothing, narrowing applies at once (also to a running node). A missing key, a broken
  chain or a forged confirmation leave the node with system values only until it is confirmed
  again locally.
- **The dashboard only narrows** (`node.narrow`, `nox.node.hub.policy`): switching a group off needs
  no PIN on the core machine (from a paired device the PIN); the core then routes nothing of that
  group - by its own tool-to-group mapping, never the node's word, and a tool of no known group
  is dropped - and sends `nox/policy` on every connection. Clearing that narrowing needs the PIN
  when one is set (always from a paired device) and can never reach past what the device itself
  enabled, which the node reports with every tool list; anything else is refused as
  `enable_on_device`. `node.defaults.set` (where a tool family runs when nobody names a device)
  is administration like `node.link`; removing a node resets the defaults that named it. Every
  change is audited with its outcome, every refusal after authorization; a change once accepted
  runs to its end even when the asking dashboard disconnects, so the database, the routing and
  the node never disagree.
- **Captures, browser, desktop, computer use and media on nodes.** All off by default
  except `media` (a node announces it once on the device). `screen.capture` and `camera.snapshot`
  are high risk on a node (the device's dialog every time, never remembered), need this core's
  privacy to allow that kind of capture - checked before the node is asked **and again after the
  device's answer** (panic, safe mode or a stricter mode meanwhile discards the picture unseen) -
  and are refused on the node unless a visible notification could be shown first
  (`no_visible_indicator`). The PNG is held in memory for the call only, made smaller on the node
  when it is over 8 MiB (longest side 2560 px, still PNG; refused if that is not possible), sent
  as `nox/blob` chunks, checked by SHA-256 and PNG signature on the core and stored in the core's
  captures folder, so `vision.describe` keeps its rules (camera pictures never to the cloud).
  `browser.*` runs Nox's own headless Chromium behind `NetGuard` on the node (no LAN, no
  loopback); `browser.screenshot` is not offered there. `desktop.*` and `computer.*` are Windows
  only and reuse the core's modules unchanged (boundary, self-approval lock, stop hotkey,
  per-event game guard); window titles from a node are hidden while this core is in panic or
  safe mode. A routed call may wait for the device's dialog: the node call's timeout grows by the
  dialog's minute for high risk, and the executor waits for it.
- **Game lock on nodes (fail closed).** `NodeGate` refuses mouse, keys and typing
  (`computer.session_start/pointer/keys`, `desktop.type_text`) and every change to windows and
  programs (`desktop.window_*`, `desktop.process_stop`) - before the stop state, the capability
  or the receipt are even looked at - while any of these holds, each read fresh on every call
  (`nox.node.device.world.game_lock.GameLock`, `nox.desktop.anticheat`): a watched game runs (the core's default
  list, the device's own `node.yaml` `games` - `nox node games add` adds at once, removing is
  asked in a terminal and recorded like a widening, an edit of the file can only add - and the
  core's list, pushed as `nox/games`, an addition only); an anti-cheat process (also by family
  name), service or kernel driver runs (Vanguard, EasyAntiCheat, BattlEye, FACEIT, ACE,
  nProtect, PunkBuster, XIGNCODE, mhyprot, Ricochet and more, by `QueryServiceStatus`); a game or
  anti-cheat process is in front; something owns the screen (`SHQueryUserNotificationState`:
  full-screen Direct3D, busy, presentation mode - games on no list are caught here; a Store app
  in front, `QUNS_APP`, does not lock, a game among them is caught by name or exclusive full
  screen); or any of
  these checks cannot answer, including an unreadable foreground. Without a lock installed the
  gate refuses as well. Listing windows and processes stays allowed. `game.input.send` stays a
  hard prohibition. Enabling `computer` on a device asks twice and is refused off Windows.
- **Self-approval lock on nodes (fail closed, the node is the authority).** The node reports its
  truth about computer use - `session: {gen, active, id}`, where `gen` is a random epoch per run
  plus a counter that grows with every session start and end - in its hello, every pong (each
  second) and every tool answer, refusals included. The core keeps per node the highest
  generation seen and derives the lock from it monotonically: an older generation is ignored,
  the same one updates `active`, an unreadable report changes nothing; only an authenticated new
  hello (a new run, a new connection) starts over from its report. The lock holds while the node
  says a session is open (unreachable: until it says otherwise or 120 minutes have passed since
  it last said "open") or while a start is on its way - a start is settled only by its own
  answer's report or a newer generation; a cancelled start ends the session on the node in the
  background. The lock never lifts while the node keeps saying "open" - only its report that no
  session runs, or its silence for 120 minutes, lifts it; a session's own length is limited on
  the node (`ComputerUseConfig.session_minutes`), and a new session back to back gets a fresh
  grant. While it holds, **every "allow" and every request that changes something** (adding
  an MCP server, approving a plan, any setting - everything but reading, "deny" and Stopp, which
  always work) goes through one rule (`AccessPolicy` in `nox.security.access`, asked by `security.permission.reply`
  and by `RequestRegistry.dispatch`; the node part is `NodeSessionCondition`), because Nox does not know the PIN and the PIN is the guard: (1)
  the browser device linked to a node Nox controls never approves or changes anything; (2) any
  other paired device and this machine's own dashboard or shell only with the security PIN, sent
  with the request (`pin`; the PIN's lockout applies, and a paired device is removed after
  repeated wrong PINs); (3) this machine's dashboard or shell never from a remote session -
  Windows: `SM_REMOTESESSION` or a session that is not the console's, or no console session at
  all; Linux: an SSH session or `loginctl` `Remote=yes` - and refused when that cannot be told; a
  core that runs as a service without any login session (the Pi image) counts as not remote, the
  PIN applies; the check runs off the event loop with a time limit (too slow: unknown); (4) no PIN
  set: refused. The desktop shell's dialog has a PIN field for this. A node's own dialog still
  asks on that node. **Talking to Nox stays possible** (`chat.send`, `voice.ptt`): no PIN from
  this machine (but still not from a remote session) or from a paired device other than the
  controlled PC's browser, which is refused (Nox could type its own instructions there). The
  controlled PC's browser is every paired device linked to that node **and every paired device
  connecting from that node's address**: its connection's address as this core sees it, plus up
  to 16 private addresses (RFC 1918, link-local, unique-local IPv6) the node reports in its hello
  and again in every pong (real, active interfaces first, virtual adapters last). When the
  controlled node runs on this machine itself (loopback or one of this machine's own addresses),
  this machine's dashboard and shell are the controlled PC too: no approvals or changes from
  them, and their messages count as untrusted.
  They only ever grow while the lock holds for that node (a later report or a reconnection from
  another address adds, never removes), also while it is disconnected, and are dropped when the
  lock lifts - nothing is ever dropped while the lock holds. Memory is bounded (64 reported and
  16 connection addresses per node); a node that fills either is **saturated** for the rest of
  its lock: then nobody is told apart from the controlled PC any more - every paired device and
  this machine's own dashboard and shell are refused approvals and messages (deny, Stopp,
  reading and - with the PIN - removing, releasing and resuming still work), audited once, and the dashboard says "Nox steuert ein Gerät mit sehr
  vielen Adressen - Freigaben nur nach Ende der Sitzung". "This machine" is matched against every address of every local interface,
  uncapped; an address that cannot be classified counts as this machine, and when this machine's
  addresses cannot be read at all its dashboard and shell count as the controlled PC. Fail closed
  (a deliberate choice): a device that shares such an address is treated as the controlled PC. A
  compromised node can use this to lock a device out of approving during its own session, and a
  full binding locks everyone out - both are [accepted limits](#accepted-limits-nodes).
  A paired device's message during the session marks its conversation as holding **unreadable
  untrusted content**: nothing in it counts as the user's own words any more
  (`TaintLedger.user_directed`), so every off-machine call - a URL or a search taken from that
  very message included - asks first; the dashboard says "messages count as unchecked".
  Anything a conversation leads to is asked under the rule above. Muting the microphone is always
  free; anything else for `voice.mute` - unmuting, and any value that is not literally `true`
  (the field is a strict boolean) - follows the PIN rule. Which requests count as calm is pinned by a snapshot test
  (`nox.security.access.CALM_UI_REQUESTS`, `tests/integration/test_lan.py`): a request is calm only
  by name, never by how its name ends. Two vocabularies stay apart (a test holds them disjoint): a
  client's *role* says what kind of program talks to the hub (`shell`, `dashboard`, `pet`,
  `overlay`, `device`, `worker`, `plugin`, `mcp`, `node`, and `remote` for the Telegram companion),
  a *peer class* only where its connection comes from (`local`, `lan`, `tailnet`; diagnostic). A start needs a browser device linked to that node (`node.link`, else
  `link_required`) and is refused while the lock holds for it (`session_running`); a start
  without a readable report is followed by `computer.session_end`. Stops, kills and disconnects
  never lift the lock themselves - the node ends its session on `nox/kill` and its next report
  lifts it; for a node that went silent, the owner can lift the lock by hand on this machine with
  the PIN (`node.computer.release`, audited; a node still reporting a session locks again at
  once). While a session is open, `computer.pointer` and `computer.keys` are granted on that
  node only (`device:<id>|session:computer/*`, medium at most, `granted_by: node-session`); the
  grant and the header line ("Nox steuert gerade Maus und Tastatur auf ...", sent again to a
  dashboard that reconnects) follow the derived state. **No new input-synthesis code:** the node
  calls `nox.desktop.computer_use` and `nox.desktop.keyboard`, the two files the input-synthesis
  CI guard allows, so the guard needs no exception. **The user's own privacy zones** hold there
  too: the core sends them (`nox/zones`, additions only) right before each call that types or
  clicks on a node, and sends nothing to a node that does not take them (an older version, no
  answer). Remote-control tools, privacy zones on node
  screenshots, headless cameras and full-screen video are covered in
  [Accepted limits (nodes)](#accepted-limits-nodes).
- **Only the core's methods** (`CORE_TO_NODE`) are answered; a node never acts while disconnected
  and queues nothing.
- **Its own audit trail**: every decision, hash-chained, on the device (`nox node log`); the core
  cannot read or erase it. `nox/revoked` deletes the key and the certificate. The chain shows
  tampering, it does not prevent it ([accepted limit](#accepted-limits-nodes)). A notice always
  starts with "Nox"; Windows PowerShell is started by its absolute path.
- **Self-update only from the signed release** (`nox.node.device.update`, docs/NODES.md#updates): the
  signature against the keys of the installed version (none configured: no update at all), no
  downgrade below the highest version that ran, **no replay** of a validly signed but older
  manifest (`created` must not go back), bundle size and SHA-256 from the manifest, every file
  against `BUNDLE.json`, the same `uv.lock`. It installs by itself only a stable, code-only patch
  whose node protocol the paired core accepts. After 30 days without a newer manifest the node
  says so (`nox node status`, a notice) - the freeze it warns about is an
  [accepted limit](#accepted-limits-nodes). **A taken-over node account** can write its own `app/` folder, so the launcher runs
  a self-installed version only after checking that folder at every start, with the installed
  program's code and keys, and every installer run drops those versions; a headless node's
  program (`/opt/nox-node`) is root's. The launcher, the tray and the trial start run Python
  isolated (`-I`, a trusted working folder, no `PYTHON*` variables); nothing elevated runs code
  from the user's folders (Windows Setup runs it as the original user and refuses node mode when
  elevated on purpose). What a taken-over node account can still do to updates is listed in
  [Accepted limits (nodes)](#accepted-limits-nodes).
- **Certificate renewal never strands a node:** the old certificate stays valid until the node
  first connects with the new one (then it is revoked) or ends by itself; a lost answer or a
  clock behind by more than an hour is retried after 10 minutes. Renewals are recorded in one
  database transaction under a per-node lock: concurrent requests get at most one certificate.
- **"Local" means the logged-in user.** Nox's controls keep the *core* and the *AI* from widening
  a node; they do not defend a device whose user account is already compromised
  ([accepted limit](#accepted-limits-nodes)).

**Routing on the core** (`nox.node.hub.registry`, `nox.node.hub.router`): a node's tool list is
filtered (only tools the core routes, never a hard-prohibited name, at most 64) and its reported
risk can only raise the core's risk, never lower it. The device is resolved once, in the call's
permission scope and travels in its own field (`PermissionRequest.device`, `CallScope.device`,
the audit entry's `device`) - never parsed from the target, which can hold free text such as a
window title. A remembered grant is bound to that device (`device:<id>|<scope>`, written only from
that field; a grant on the core never covers a node and one for a node never covers another).
An `origin` default sends a side effect only to the node linked to the asking browser - offline
means "offline", never another device - and without a link Nox asks. Every revocation path - session end, a privacy change, the kill
switch, taint, an MCP server or skill removed - covers device-bound grants like the core's, and
removing a node revokes all of its grants. Side effects are never guessed onto a device (`needs_device`);
an offline device fails fast and is never substituted; nothing is queued. Results from a node are
untrusted: schema-checked, text only, bounded with a truncation marker, malformed answers become an
error, and the conversation is tainted. Device names are typed on the device, so they are
untrusted too: after NFKC only `A-Z a-z 0-9 ä ö ü Ä Ö Ü ß`, space and `- _ .` are allowed (no
look-alikes from other scripts, no control or bidi characters), at most 40, never a reserved word
such as "core" or "all", never shaped like a node id, and unique after case and umlaut folding.
A typed name that breaks a rule is refused before the code is spent - and only checked behind a
valid code, so nobody without one can probe which names exist. The model and the dashboard
always see the name with a short id the device cannot choose ("Laptop · 3f2a").

**The hands on a node** (`nox.node.device.hands`, `nox.node.device.safe_fs`) - each one holds its own
boundary *after* `NodeGate`, the device's confirmation and the receipt:

- `file.list/read/write` open only inside folders confirmed on the device
  (`nox node allow files --folder`, none by default; an unconfirmed folder in `node.yaml` counts
  for nothing; never a drive root, the home folder or above, a system folder, an app-data root or
  a secret store). The text is checked first, unresolved (UNC and device paths, `..`, `~`, 8.3
  names, NUL, alternate data streams, Windows device names, trailing dots/spaces), then the
  **handle** decides: POSIX looks at every entry with `fstatat(AT_SYMLINK_NOFOLLOW)` before
  opening it `O_NOFOLLOW | O_NOCTTY | O_NONBLOCK` relative to the checked directory, and compares
  each directory with the protected ones by `(st_dev, st_ino)` (final path: `/proc/self/fd`,
  macOS `F_GETPATH`); Windows opens with `CreateFileW` without `FILE_SHARE_DELETE` and checks
  `GetFinalPathNameByHandleW` of that handle. Never inside the node's own folder or this user's
  secret stores (`secret_locations`: OS keyrings and credential vaults, DPAPI, `~/.ssh`,
  `~/.gnupg`, cloud CLIs, `.netrc`, `.pgpass`, `.git-credentials`, browser profiles), never a hard
  link to a file in them, never a FIFO, socket or device.
- **Writes are an allowlist of text formats in two tiers** (`safe_fs.formats.write_refusal`), checked
  on the text and again on the final path relative to the allowed folder - `file.write` writes
  UTF-8 text, so nothing else is offered. PASSIVE (`.txt .md .csv .tsv .log .ics .vcf .srt`): a
  new file is medium. STRUCTURED (`.json .yaml .yml`): every write is high (device dialog,
  headless rules, never remembered), the file is written whole (append refused, so the check
  covers all of it), and the text must parse plainly (`content_refusal`: `json.loads`; YAML
  scanned for tags, anchors and aliases - refused - then `safe_load`). Documents, pages, PDFs,
  SVG and media (`NOT_WRITABLE_EXTENSIONS`) are refused (`format_not_writable`); there is no
  content scanner for them to bypass. Everywhere: no path component starting with `.`, no write
  at or below a folder holding a version-control marker (`.git .hg .svn .jj .bzr _darcs .sl` -
  `working_tree_refused`) or an app-workspace marker (`.obsidian .logseq logseq/config.edn .foam
  .dendron dendron.yml .vscode .idea` - `app_workspace_refused`: a vault runs `dataviewjs` and
  Templater from its notes; a dot-folder holding `app.json`, `appearance.json`,
  `community-plugins.json`, `core-plugins.json`, `workspace.json`, `plugins/` or `config.edn`
  marks a vault whose config folder was renamed), checked on each walked directory handle on
  POSIX and by name on the final path's parents **up to the drive root** - at the home folder and
  above generic markers do not count (`~/.vscode`, `~/.idea` and a bare `plugins/` are the apps'
  own settings), but version control and an unmistakable vault do (`.obsidian`, `.logseq`,
  `logseq/config.edn`, or a dot-folder with `app.json` and `workspace.json` or
  `core-plugins.json`); every entry of a folder is looked at, only dot-folders are opened, and a
  folder too full to read whole is refused rather than half-read -
  so a repository or vault around the allowed folder counts too; `nox node allow files --folder`
  refuses such a folder up front. Not detectable: an allowed folder linked (symlink, junction)
  *into* a vault from the vault's side ([accepted limit](#accepted-limits-nodes)). `.md` text is checked without
  parsing Markdown (a parser that differs from the note app's is a bypass) and with linear
  patterns only (no quantifier can overlap the next one, and no cap turns into a skip - an
  over-long code-block language or a fence followed by an unreadable character is refused; a
  1 MB adversarial text takes milliseconds): after `html.unescape`, NFKC and case folding, every run of three or more
  backticks or tildes - wherever it stands - must name no language or one of
  `INERT_FENCE_LANGUAGES` (text and data formats only: text, plaintext, txt, md, markdown, json,
  yaml, yml, toml, ini, csv, diff, log); a programming language (Execute Code and similar plugins
  run it on a click), a plugin's block or a rendered language (Mermaid, math/LaTeX, HTML, XML,
  CSS) is refused. As a further layer it is refused when it contains any of `dataviewjs`,
  `dataview-js`, `js-engine`, `templater`, `meta-bind-js`, `<%`, `<script`, `javascript:`,
  `vbscript:`, `obsidian://`, `file:`, `<iframe`, `<object`, `<embed`, inline Dataview JS (`$=`
  or `=this.` after a backtick or tilde), `%>` with Templater's `tp.`, or an `on...=` handler in
  a raw HTML tag - wherever it stands. Nox therefore cannot write a note that merely mentions
  these plugin keywords ([accepted false positive](#accepted-limits-nodes)). Every text write is capped at 256 KB, JSON/YAML at 64 KB (YAML is parsed
  with libyaml's `CSafeLoader` where available). An append to a
  `.md` file is judged on the whole file - read through the verified handle, refused when the
  file is over the cap - so it cannot be assembled in pieces, and the refusal says what blocks
  it. A nesting deep enough to exhaust a parser is `invalid_content`. All text checks run before
  anyone is asked and **off the event loop** with a 2 s limit (`tools.off_loop`). The text check is stateless
  (`NodeGate.precheck`: no lock, budget, receipt or audit), so a check that runs out of time is
  simply abandoned - it can never spend budget, consume a receipt or record an "allow" after its
  `check_timeout` refusal; the gate's stateful part then runs fast, under a lock. On the core the
  route's `prepare` runs the check before the permission scope; a
  write the node would refuse is never put before a person; no file without an allowed
  extension, and a config-name layer (`settings/tasks/launch/launchSettings/keybindings/package/
  project/tsconfig/jsconfig/composer/deno/flows.json`, `appsettings*.json`, `*compose*`,
  `lefthook*`, `*pipelines*` YAML, `Taskfile`, `configuration.yaml`, `automations.yaml`,
  `workflows/`). The execution-trigger denylist stays as a further layer. No write to a file with
  the executable bit or a second hard link; new files are `0600`; a path with leading or trailing
  spaces is refused, never trimmed. A new file is `CREATE_NEW`/`O_EXCL` and is removed again
  (through its handle, or by name in the checked directory) if it landed wrong; an existing one
  is truncated only after the check. The core's target and the device's dialog show path, mode,
  bytes, lines, a short SHA-256 and the content - in full up to 400 characters, otherwise the
  first and last 200 with "content shortened - N characters not shown". A started write
  completes; a stop ends everything after it. A `.csv` may carry a spreadsheet formula
  ([accepted limit](#accepted-limits-nodes)).
- **Profile rules and nodes**: a profile rule that ALLOWS applies to a call on a node only when it
  names that device exactly (`device:` with the full 32-hex id - `validate_profile` refuses a
  pattern for an ALLOW); rules that confirm or deny apply everywhere and may use a glob.
  A broad `tool: file*, decision: allow` therefore never lets Nox write on another PC unasked.
- Node file tools also never open Nox's own folder (`nox_home()`), in case a core runs on the same
  device. The protected places' identities (for the hard-link check) are cached for 30 s, and the
  known secret files of big stores (browser `Login Data`, `Cookies`, `Local State`, `key4.db`,
  `logins.json`, keys) are looked at before the bounded walk.
- **One renderer** (`protocol.render`) for the core's permission target and the device's dialog:
  JSON-quoted per value and per argv token, every character outside printable ASCII and Latin-1
  letters escaped (look-alikes, bidi, zero-width), runs of spaces counted. A target over 1000
  characters is refused, never shortened. A path alias is refused only in path fields; free text
  (a note, a shell line such as `git log HEAD~1`) is not a path.
- `shell.run` runs only in the device's own `make_sandbox()` with strong guarantees
  (`accept_weak` is never set on a node); the node's folder is not bound (bwrap) or granted
  (AppContainer; its owner-only ACL is re-applied on every start), and is refused as a runtime
  bind on both. On Linux the node fails closed when its folder, Nox's folder or a secret store
  lies under one of bwrap's read-only system binds. No sandbox (macOS, no bwrap, weak backend)
  means `sandbox_unavailable`, never an unconfined run. A stopped call (`nox/kill`, dead man)
  kills the sandboxed tree (bwrap: the cancelled run kills its cgroup and process; Windows: the
  job object). `package.*` is not offered on nodes: it could not work in the sandbox.
- A refusal by a hand is answered like the gate's and audited (`node.refused`). A Windows
  listing enumerates by the verified path while the folder's handle is held, with the folder's
  identity compared before and after ([accepted limit](#accepted-limits-nodes)).
- **`package.*` on nodes is an open decision**, not a gap in the checks: it needs either a
  privileged helper service on the device with a fixed request set, or a sandbox profile for
  package managers. Until the owner decides, nodes do not offer it and the core does not route
  it, so "install a program on the laptop" cannot be carried out on the laptop
  ([NODES.md](NODES.md#installing-programs-not-available-yet)).

Later work: a real presence check for `nox node allow` (Windows Hello, polkit) and for the
device's dialog. Negative tests: `tests/unit/node/` (a deliberately permissive core in
`test_agent.py`), `tests/integration/test_nodes.py`.

## Satellites: voice, OBS and the pet overlay on a node

What leaves a node, and what a node may send the core (`nox.node.device.voice`, `nox.node.device.obs`,
`nox.node.device.overlay`, core side `nox.node.hub.satellites`):

- **Only between a core and a node that agreed.** The core names the satellite methods it
  understands in its `initialize` answer (`features`); a node sends `nox/voice/heard`,
  `nox/voice/level` and `nox/overlay/credential` only to such a core (an older one would count
  them as violations). They are on the role `node` allow-list with strict models: an utterance is
  at most 500 characters of text, a level one number, a credential request empty.
- **Voice: text, never audio.** Wake word, voice activity and speech recognition run on the node;
  audio exists in memory for one utterance and is never written or sent. The node's audit records
  that something was heard and its length - never the words; nor does the core's. The
  microphone is open only while the group `voice` is enabled on the device and not narrowed, the
  node is not stopped and connected, the local mute switch is off (only the device unmutes) and
  the core's privacy allows a microphone (`nox/voice/gate`: closed by default, closed again by the
  capture switch, panic, safe mode, a privacy zone or the kill switch - pushed at once and every
  second). "Nox, Notaus" is never sent as text: it stops the node, which stops Nox everywhere.
- **Two keys for `voice`.** `CORE_OPT_IN`: a group enabled on the device stays narrowed on the
  core until the owner clears it in the Devices page (`node.narrow`, PIN when set, from a paired
  device always). That is stored per node (`node_capabilities.core_opted_in`, migration 0018),
  re-applied on every tool listing - the first one included, whatever the device reports -
  cleared by narrowing the group again and by removing the node, and checked again (fail closed)
  for every utterance (`SatelliteHub`).
- **Voice turns are lower-trust input.** A far-field microphone in a room hears whoever is
  there, not necessarily the owner. An utterance is a turn of the conversation `voice:node:<id>`
  (own history and model context), and that conversation counts as tainted from its first turn
  and for good (`nox.security.taint.UNTRUSTED_CONVERSATIONS`): nothing in it is user-directed,
  every call that sends data off the machine asks, and no remembered or session grant above LOW
  applies - permission grants are not per conversation, so this is what keeps a grant made at the
  dashboard from serving a voice in the living room. A question it leads to says "von
  Sprach-Satellit <name>" in the dashboard and the native dialog (the name cleaned of control,
  bidi and invisible characters, at most 40), and the model is told in the turn's context that
  the text came from a far-field microphone and may not be the owner. It
  cannot approve anything. "hier" and the family default `origin` mean that node. It is recorded
  - or not - by the core's privacy mode; facts learned from it are unconfirmed
  (`turn_origin("node")`). It cancels no turn of another channel and interrupts no speech: it
  waits until the turn in flight - and a question that turn waits on - is over (at most 90 s).
- **No shortcuts on room words.** Preset phrases and the mode shortcut run before the tool
  loop - outside any conversation's taint - so for a satellite turn they are skipped: the text
  goes to the model like any other untrusted turn. Only a preset the owner marked
  `from_satellites` (off by default; every write to `presets.*` - items, actions, the switch,
  removals included - needs the PIN when one is set, since presets start programs) runs there, with the node's
  conversation set and as agent `presets.satellite`, not `presets` (which the shipped profiles
  allow) - so the normal rules and the taint apply to every step; a mode step refuses. Voice
  from a satellite never switches the mode, and "neues Gespräch" said there neither discards the
  conversation nor ends its grants.
- **One turn at a time.** A satellite turn waits for the turn slot; a barge-in claims the slot
  before its first await, so the two never run together and a kill or the next input always
  cancels the one that runs.
- **Limits before checks.** At most 12 utterances and 3 credential requests per minute per node,
  counted before anything else is looked at; refusals are audited at most once per 10 s per node
  and reason, with a count of the rest; 30 utterances or 10 credential requests in a minute count
  as flooding - violations that end the connection like any refused message.
- **Echo and self-instruction.** While the node speaks - and 0.3 s after - nothing it hears
  becomes a question (push-to-talk overrides that - a person's deliberate act); its microphone
  stays open for the kill phrase alone, so "Nox, Notaus" works during a long answer. It never
  barges in on voice activity alone and takes one utterance per wake word (no follow-up
  window). Every answer sentence sent to a node has the wake word replaced ("ich") and a
  sentence with a kill phrase is not sent at all (`speakable`), so Nox never says either out of
  a speaker - not for a node's microphone, not for the core's own. The core drops an
  utterance from a node that is speaking or spoke within the last second (its levels, the answer
  sentences it was sent). `voice.say` never says the wake word, a spelling of it or a kill phrase
  (case- and diacritics-insensitive, refused on the core and on the node) and is medium - asked -
  in a conversation that holds untrusted content.
- **Only Latin text is spoken.** A speech engine reads letters by their sound, not their look, and
  may read out a symbol's name: "Nox" spelled with Cyrillic, Greek or styled letters, or with an
  invisible character inside, would still be heard as the name. What a node says - every answer
  sentence, on the core and again on the node, and every `voice.say` - is first reduced to an
  allowlist (`latin_only`): after NFKC, only letters and digits up to the end of Latin
  Extended-B, whitespace and a fixed set of punctuation; everything else is dropped. The
  wake-word and kill-phrase checks run on exactly that result, and only that result is spoken. On
  the listening side, transcripts are folded the other way (`fold_confusables`: lookalikes of
  Latin letters in both cases, invisible characters removed), so a kill phrase in lookalike
  letters still stops Nox.
- **Not from the PC Nox controls.** While a computer-use session runs on a node, the core refuses
  that node's utterances (`controlled_here`) and tells its microphone to stay closed; while a
  node's address binding is saturated (nobody can be told apart from the controlled PC), every
  node's. Voice from other nodes during a session is marked like paired-device chat
  (`mark_tainted(conversation, None)`), on top of being lower-trust anyway.
- **Answers.** The answer goes back as text, sentence by sentence; the node speaks only answers
  to a question it asked in the last three minutes, in order, at most 40 sentences, on its own
  speaker. `voice.say` is otherwise a node tool like any other: receipt, budget, audit.
- **OBS on a node.** `obs.request` is routed to the node where OBS runs; the node connects only
  to `127.0.0.1` and keeps the obs-websocket password in its keyring - it never reaches the core.
  The node classifies every request again with the core-local rules ("OBS control" above) and its
  own privacy scene and scene set: never-possible types are refused before anything else, reads
  are low (so they carry a receipt too), the core may not claim a lower risk than the node's,
  high requests are confirmed in the dialog on that device, the privacy scene and its contents
  cannot be changed (asked from OBS before every change, refused when OBS cannot say), answers
  are redacted before they leave. The core keeps one permission action per request type and,
  not knowing the device's scene set, treats every scene switch on a node as high. The panic
  button sends `nox/obs/panic`: OBS on every node that enabled `obs` goes to its privacy scene
  - also a node that connects while the panic is on - and takes nothing but reads until that
  device lifts the latch (`nox node obs resume`, which works on the running node at once; a
  restart does not lift it). A node's record folder is shown by its name only.
- **The overlay relay.** A node with `obs` enabled serves the pet page on `127.0.0.1:47845` and
  relays its one WebSocket to the core's network listener over TLS against the pinned authority.
  The URL carries no credential; the relay asks the core for a read-only overlay credential
  (role `overlay`, label `node:<id>`, once per connection and at most once a minute on it, each
  one revoking the previous and
  disconnecting its pages; revoked at once when the node is removed or `obs` narrowed for it,
  online or not) and keeps it in memory. A sweep over the persisted credentials - at every start
  and every second - revokes every `node:` credential whose node is unknown, removed, has `obs`
  off on the device (as it last said) or narrowed here; it fails closed. Through the network
  listener the hub accepts an overlay credential only with a `node:` label and only while that
  node may hold one, asked again at every use (fail closed: no check, no access) - the OBS
  overlay credential of the core itself stays loopback-only. The relay
  answers loopback Host headers only (no DNS rebinding), accepts a WebSocket without an Origin
  (OBS) or with its own, and forwards only an `ipc.auth` for role `overlay`. Any local process
  or user of that PC can still open the relay, and the network listener serves the static pet
  page (`/pet/`, no credential in it) in the dashboard's origin - both are
  [accepted limits](#accepted-limits-nodes).
- **Speech levels.** `nox/voice/level` becomes `tts.level` with the node's id on the channel
  `node`; only an overlay that authenticated with that node's own credential receives it (with
  the id, so its `?device=<id>` pet follows), never another overlay and never the core's desktop
  pet (`nox.ipc.pet_view`).

## Accepted limits (nodes)

Every limit of nodes and satellites that is known and accepted, in one place - the sections
above point here. Each entry says what remains possible, why it is accepted, and what limits the
damage. None of them grants access to anything a device did not enable; most are a denial of
service, or need an attacker who already controls the node's user account, the core, or a place
in the home network.

**Denial of service**

- **Address binding during a computer-use session.** *What:* while Nox controls mouse and
  keyboard on a node, every paired device that connects from an address bound to that node (its
  connection address as the core sees it, plus up to 16 private addresses it reports) counts as
  the browser on the controlled PC and can neither approve, change nor send messages. A
  compromised node can report the owner's phone address and lock that phone out for the length
  of the lock; a device that shares an address with the controlled PC - behind the same NAT, or
  because someone on the home network took that address over - is locked out the same way.
  *Why accepted:* a deliberate choice for security over availability. A home network offers nothing
  a node cannot influence to tell devices apart; failing open would let Nox approve its own
  question from the PC it controls. *Mitigation:* it only ever comes from the controlled machine
  (or the network it is on) while its lock holds and ends with the lock; deny and Stopp always
  work; every other device - and the computer Nox runs on - approves with the PIN; the owner
  lifts a stuck lock with "Sperre lösen" (`node.computer.release`, PIN, on the computer Nox runs
  on) and can remove the node.
- **Saturation and flooding.** *What:* (a) a node that fills its address binding during one lock
  (64 reported or 16 observed addresses) is *saturated*: until the lock lifts nobody can be told
  apart from the controlled PC, so every paired device and this machine's own dashboard and shell
  are refused approvals and messages, and voice from every node is refused. (b) Before
  a certificate is known, only the TLS handshake timeout (5 s) and the listen backlog bound a
  connection to the node port; after the certificate check at most 2 connections per node and
  16 in total wait for their hello. (c) The pairing endpoint shares the network listener's rate
  limit ([Known limits of network access](#known-limits-of-network-access)). *Why accepted:*
  dropping addresses would reopen the self-approval path, and before authentication a flood
  cannot be told from use. *Mitigation:* reading, deny and Stopp always work; saturation is
  audited once and the dashboard says why; a flood costs CPU, never access; satellite messages
  are limited before anything else is looked at (12 utterances and 3 credential requests per
  minute and node; 30 and 10 count as flooding and cut the connection), five refused messages
  close a connection, and a node cut off for violations is refused for 30 s.
- **Lock-outs a node can cause.** *What:* (a) a node's `security.kill` always stops Nox, so a
  compromised node can stop Nox again after every "Fortsetzen". (b) The self-approval lock holds
  while a node says a session is open - a compromised node can keep saying so - and for up to
  120 minutes after a node that said so went silent; while it holds, approvals need the PIN.
  (c) Wrong PINs sent during such a lock count towards the PIN's own lockout (5 wrong, then 15
  minutes). (d) A kernel anti-cheat driver that starts with Windows keeps mouse and keyboard on
  that PC locked for as long as it is installed. *Why accepted:* stopping must always work, and
  every lock fails closed - a lock that an attacker could lift would be the hole. *Mitigation:*
  repeated stops while Nox is stopped change nothing and are audited at most every 10 s; deny
  and Stopp always work; "Sperre lösen" with the PIN on the computer Nox runs on lifts a stuck
  lock (a node still reporting a session locks again); a paired device is removed after
  repeated wrong PINs before it alone reaches the lockout; removing a node needs no PIN on the
  computer Nox runs on and ends its connection, its stops and its reports.

- **A node that fakes computer use (fixed).** The lock comes only from a session
  this core started itself (the answer to its own `computer.session_start` names the session);
  "open" in a hello or for a session the core never started is a protocol violation - audited,
  the connection closed, never a lock; reports of a node that does not offer computer use are
  not read for "open"; saturation binds approvals and messages only; `node.unpair`,
  `node.computer.release` and `security.resume` always work with the PIN (`node.unpair` from this
  machine's shell and dashboard without one, also over SSH), `nox node release` does the same for
  a headless core, and removing a node ends its lock, address binding and saturation at once.
- **Computer use on a node undermines "only the device widens" (accepted).** During a
  confirmed session Nox has user-level control of that PC; the marker, the terminal-window guard
  and the dialog make the common paths refuse, not all of them.
- **Remote maintenance over SSH.** `nox unpair --node` and `nox node release` work in an SSH
  session to a headless core (they talk to the local core as its shell, with the session token
  only the service account can read); the remote-session check does not apply to them because
  removing narrows and the PIN is checked for releasing.

**Behaviour when no PIN is set**

- *What is refused:* from a paired phone, tablet or browser nothing about nodes that needs
  authorization works - pairing, removing, switching groups off or on, the voice opt-in, default
  devices, `node.link` ("needs the security PIN; set one on the server"); Stopp still works.
  While Nox controls mouse and keyboard on a node, nothing can be approved or changed anywhere,
  and "Sperre lösen" is refused: the lock ends with the session, or 120 minutes after the node's
  last report. *What needs the device or the core machine:* on the computer Nox runs on (not
  through a remote session where that is checked), pairing, switching groups back on, the voice
  opt-in, presets marked for satellites and default devices work without a PIN; widening what a
  node may do always needs `nox node allow` on the device itself. *Why accepted:* the PIN is the
  only secret that neither the AI nor a controlled PC holds; without it, the safe answer on every
  path that could be the controlled PC or a stolen phone is "no", and the core machine is treated
  as the owner's console. *Mitigation:* set a security PIN.

**Outside Nox's control**

- **Remote-desktop tools.** A remote-control tool that draws into the console session itself
  cannot be told apart from a person at the machine: the remote-session check (Windows
  `SM_REMOTESESSION` and the console session, Linux SSH and `loginctl` `Remote=yes`) sees
  nothing. Other remote-desktop software installed on a node can drive that node's desktop -
  including its confirmation dialog - and Nox can neither see nor stop it. *Why accepted:* such
  tools are designed to be indistinguishable from local input. *Mitigation:* approvals during a
  session need the PIN; the device's dialog counts a "yes" within 1.5 s as no; every decision
  is in the node's audit trail; remove or disable remote-desktop tools you do not use.
- **A compromised user account on the device.** "Local" means the logged-in user. Malware
  running as that user can read the user's keyring and files - the node key, the confirmation
  key - act as the node towards the core within what the node may do, run `nox node allow` in a
  terminal of its own (the typed "yes" is a boundary against the core and remote tools, not
  against a local process; a real presence check is later work), and rewrite the node's audit
  trail (the hash chain shows tampering, it does not prevent it). On a headless Linux node the
  key is protected by its 0600 mode only, since there is no keyring. *Why accepted:* Nox
  defends against the AI layer, the core and the network, not against an account that is
  already taken over (see "Out of scope" above). *Mitigation:* certificates live 30 days;
  removing the node revokes them at once.
- **A compromised core.** Everything a device enabled at medium risk or below stays within reach
  of a core that was taken over, with valid receipts; on a headless node with
  `trust_core_for_high` set, high risk too, because the core vouches for the person's
  confirmation. *Why accepted:* a node exists to act for the core; the device's own dialog is the
  boundary for high risk wherever there is a screen. *Mitigation:* enable only what a device
  needs, leave `trust_core_for_high` off unless a headless node must do high-risk work, and keep
  hard prohibitions, the game lock, the sandbox, the budget and the audit trail on the device.
- **Self-updates.** (a) An attacker on the network can withhold new manifests (a *freeze*);
  after 30 days without a newer one the node says so. (b) A process a taken-over node account
  leaves running in the node's service cgroup (headless Linux) can change a release folder
  between the launcher's check and a later lazy import - surviving the launcher's own restarts,
  not `systemctl stop`, a reboot or a reinstall. (c) A taken-over node account can pin an older
  signed release that is still newer than the installed program via `state.json` until the next
  install. *Why accepted:* each needs the network position or the account; none lets code in
  that the project did not sign. *Mitigation:* the launcher checks the folder at every start with
  the installed program's code and keys, and every installer run drops self-installed versions.

**Satellites and the overlay**

- **A voice in the room.** With both keys, whoever is in the room - or a taken-over node - can
  ask Nox what a person there could ask. *Why accepted:* that is what a voice satellite is for.
  *Mitigation:* text only, its own conversation that counts as untrusted from its first turn,
  no approvals and no remembered grants above LOW by voice, no presets or mode changes unless
  the owner marked a preset for satellites, rate limits, and narrowing `voice` or removing the
  node at any time.
- **Local readability of the overlay relay.** Any local process or user of the PC that runs the
  relay can open `127.0.0.1:47845` and watch what an overlay sees: the pet's state, speech levels
  and the public state snapshot - never transcripts, chat or memory. The overlay credential the
  relay holds lives in that node process's memory, readable to the same user. *Why accepted:*
  OBS's browser source cannot present a secret, and the credential is read-only. *Mitigation:*
  the URL carries no credential; the relay answers loopback Host headers and its own Origin
  only and forwards nothing but the overlay role; the credential rotates on every connection
  and is revoked when the node is removed or `obs` is narrowed.
- **One origin for the pet page and the dashboard.** The network listener serves the static pet
  page (`/pet/`) in the dashboard's origin, so a flaw in the pet's own code could read what the
  dashboard keeps there (a paired device's token). *Why accepted:* both bundles come from the
  same signed release, so this adds no new author. *Mitigation:* the pet page carries no
  credential and is built and signed with the dashboard.

**Hands, captures and files**

- **What a computer-use session can reach.** Mouse and keyboard act on whatever the node's screen
  shows, including apps Nox has no tool for. *Why accepted:* that is the feature. *Mitigation:*
  each session is confirmed on the device, lasts at most 15 minutes and 200 actions, shows a
  notification, never runs in a game, and ends on `Ctrl+Alt+Shift+K`, the kill switch or a lost
  connection.
- **Captures.** Node-local privacy zones are not applied to node screenshots yet (this core's
  privacy mode and capture switches are); a node without a desktop takes no camera picture at
  all (no visible indicator); a full-screen video counts as "owns the screen", so the game lock
  refuses then - always the safe way round.
- **Files.** A `.csv` may carry a spreadsheet formula, which runs only after the spreadsheet's
  own prompt and a user action; Nox cannot write a note that merely mentions the refused plugin
  keywords (an accepted false positive); an allowed folder linked *into* a vault from the vault's
  side cannot be detected from the folder's side; a Windows listing enumerates by the verified
  path while the folder's handle is held, with the folder's identity compared before and after.
  *Why accepted:* each is the smaller cost of a check that otherwise holds. *Mitigation:*
  writes stay text-only, are asked, and are never remembered.

## Nox-OS (the Raspberry Pi image)

What the image guarantees, and how each part is enforced, is in
[`os/README.md`](../os/README.md#hardening); `os/tools/check-image.sh` refuses an image that
breaks it and the QEMU boot test checks it on the running system. In short:

- **Nothing to log in with is shipped.** No password, no key, no `authorized_keys`, SSH masked.
- **Inbound default deny** (nftables, IPv4 and IPv6). Nox's ports open only while network access
  is on, from private networks only, rate-limited per address; generated from Nox's settings but
  never SSH or a port below 1024, whatever the settings file says - it belongs to the service user.
  If generating fails, the boot rules (nothing of Nox's open) stay.
- **Remote maintenance (SSH) is off.** Choosing its keys and switching it on each need an
  administrator's request with **two secrets**: the security PIN (refused while no PIN is set;
  from a paired device the PIN always, with removal after repeated wrong ones) and the
  **maintenance passphrase** (at least 12 characters, set during the first-boot setup), audited.
  The PIN is checked by Nox, whose files the service user can read - a short PIN could be guessed
  offline there - so the passphrase is checked only by the root helper (scrypt, root 0600, its own
  lockout: 5 wrong, then 15 minutes, doubling up to a day, counted under a lock so parallel
  guesses cannot slip past it); it never touches a file the service user can read and is never
  logged. Once set, it is changed only with the old one; a reset takes root (a flag file only
  root can create, then setup mode). The keys are stored by the root helper alone (root, 0600) and
  shown by fingerprint; switching on names the fingerprints the owner confirmed and is refused for
  any other stored keys. Nothing the service user can write is read as a key. Key only
  (ed25519/ECDSA), `nox-admin` only, private networks only - never from the device itself (dropped
  in the firewall) - at most four hours, then sshd, its sessions, the sudo rule and port 22 end
  together. The sudo rule lives under `/run` only and is written only once sshd runs.
- **One root helper, a fixed set of requests.** The service runs without privileges; the only way
  it changes the system is the socket-activated helper. Its socket belongs to a group only
  `nox.service` carries, with a trigger limit against floods; it answers root and `nox.service`'s
  main process only, checked against the process itself (pidfd, cgroup, start time - not a
  reusable number), and `nox core` makes itself non-dumpable as its first step, so the processes
  it starts cannot take it over. Requests: `status`, `keys set`, `keys clear`, `ssh on <minutes>
  <fingerprints>`, `ssh off`, `maint set` (setup mode only), `maint change` - no shell, no paths,
  no options.
- **No firewall, no Nox:** `nox.service` requires `nftables.service`.
- **Console:** a status screen on tty1, no login there; no account has a password. It shows no
  secrets - except, during the setup window of an unclaimed device, the setup hotspot's password
  and the claim code made on the device (a screen is physical access).
- **First boot without a screen** ([`os/README.md`](../os/README.md#first-boot-without-a-screen)):
  - **Setup window:** root's file with this boot's id and its end in seconds since boot, at most
    30 minutes after power-on, only while unclaimed; only a power cycle opens another. Every
    grant of setup mode (hotspot ports, portal, `maint set`, `claim`) checks the file itself, so
    an expired window grants nothing; closing it removes every setup secret.
  - **Provisioning file:** validated strictly (unknown fields refused), imported, then overwritten
    and deleted (best effort on FAT and flash: earlier copies of the clusters may survive in the
    card's controller), never logged; the Wi-Fi password only in a root 0600 NetworkManager
    keyfile.
  - **Setup hotspot:** WPA2 only, never open, a per-device password - the setup card's (16
    characters at least), or 16 random characters per boot (80 bits) shown on the screen as text
    and Wi-Fi QR code; a recorded handshake cannot be cracked offline to read the portal's plain
    HTTP (the home Wi-Fi password). The hotspot interface
    reaches the portal, DHCP and DNS (only in setup mode) and nothing else for as long as the
    hotspot exists, no forwarding.
  - **Portal:** its own user, no root, only port 80 as a capability, network only the hotspot
    (not even loopback); no JavaScript, strict CSP; CSRF token bound to the phone and the time plus
    a required same-origin `Origin`; rate-limited; it only writes a request that root checks again.
    It asks only for the claim code and the Wi-Fi; nothing is applied without the right claim code.
    **PIN and maintenance passphrase never cross the hotspot** - they are set on the claim page over
    TLS. The CA fingerprint it shows is root's reading of Nox's CA file, not a loopback request
    another local process could answer.
  - **Claim:** while unclaimed the core serves only the claim on the LAN and the firewall keeps the
    node port closed (fail closed). The claim page has its own Content-Security-Policy (`default-src
    'self'; script-src 'self'; ... frame-ancestors 'none'`), `nosniff` and `no-referrer`. Claiming needs the one-time claim code within the window; only
    the root helper checks it and writes the root-owned claim mark the firewall and the core go by.
    The claim ends setup mode (hotspot down before the firewall opens the node port), applies the
    PIN and passphrase, and is audited without any secret.
  - **Guessing the claim code:** two independent sides (`lan`, `hotspot`); per side and source
    (IPv4 address, IPv6 /64) a wrong code costs a wait of 1 s doubling to 5 minutes, waiting
    sources are never dropped (a full table of 256 makes the whole side wait), and 200 wrong
    codes lock a side until the next boot. A right code (constant-time compare) succeeds unless
    its source waits or its side is locked. **Math:** codes have 60 bits (12 characters of
    Crockford base32; the schema's minimum for a hand-made card is 8 characters, 40 bits). At most
    2 x 200 = 400 wrong guesses per boot reach the comparison, so the chance to hit a 60-bit code
    in a boot is at most 400 / 2^60, about 3.5e-16 (40 bits: 3.6e-10) - and every boot makes a new
    device code. A locked LAN side cannot lock the owner out: the hotspot side needs its WPA2
    password, shown only on the console (or the setup card, or a status LED), never on the
    LAN, and the portal's one-time ticket lets the owner's claim from the home network count on
    the hotspot side. On the LAN side, an attacker with many IPv6 /64s (e.g. unique-local
    prefixes) gets one backoff record per /64 - which the 200-guess budget caps; the LAN side
    **can** be locked on purpose, and the owner then falls back to the hotspot ticket or a power
    cycle (a new boot, a new device code).
  - **Reclaim:** a `nox-reclaim` marker on the boot partition forgets the owner at the next boot,
    before any extension can let anyone in: every paired device of every channel, every node
    certificate and opt-in, every pending pairing code, every overlay credential, every
    permission grant and the PIN (`revoke_everything`, tested to leave no valid credential);
    root removes the claim mark and the maintenance keys and asks for a fresh passphrase; the
    marker is securely deleted. Memory, settings and the owner's stored account secrets stay
    (os/README.md lists both).
  - **Root never runs Nox's code:** no unit running as root and no root setup program uses Nox's
    own Python environment (which Nox updates itself) - the console's QR code comes from the
    image's own encoder, the firewall runs on the system interpreter; `check-image.sh` enforces it. That is deliberate: physical access to
    the card is full access - whoever holds it could read and change everything on it anyway.

Accepted limits: physical access to the card is full access (the boot partition is plain FAT); the
service user can choose which unprivileged ports its own listener uses, and the firewall follows.
Root over SSH takes the security PIN **and** the maintenance passphrase **and** a key the owner
confirmed **and** a connection from the home network; while remote maintenance is on, whoever
holds one of its keys in the home network is root, and what root changed stays changed after it
is switched off. IPv6 clients from the home's global prefix are not "private" and are refused (fail
closed). **Setup without a setup card:** within the 30 minutes after power-on,
whoever reads the screen - a neighbour at the window at the same moment - can join the setup
hotspot and learn the claim code. The hotspot's 80-bit password keeps a recorded handshake from
revealing the home Wi-Fi password the portal carried, and PIN and passphrase never cross the
hotspot. A setup card (its own long hotspot password, the claim code only as a hash on the
device) closes the first point too; the manual names it.

## Known limits of network access

Paired devices in the home network (`nox.lan`, see [`NETWORK_ACCESS.md`](NETWORK_ACCESS.md)) are
protected as described there. Three limits are known and accepted for now:

- **The global pairing rate limit can be used up.** Wrong pairing codes are limited per source
  address and in total. Someone in the home network who floods the pairing endpoint uses up the
  total budget, and pairing then waits about a minute for everyone - including a legitimate new
  device. Already paired devices are not affected; nothing is unlocked by it.
- **First contact is trusted.** A device sees Nox's certificate for the first time while pairing.
  Someone who controls the network at that moment could put themselves in between, and the browser
  warning looks the same either way; comparing the SHA-256 fingerprint shown next to the QR code
  is the only check. Pair only on your own Wi-Fi, never on a network you do not control, and
  install Nox's certificate authority (its fingerprint is shown in the Devices tab) to make later
  connections verifiable.
- **Paired devices can use up the PIN's attempts.** A device's wrong PINs count towards the PIN's
  own lockout (5 wrong, then 15 minutes). One device is removed after its third wrong PIN, before
  it alone can trigger the lockout - but two or more paired devices in the wrong hands together
  can, and the PIN is then locked for 15 minutes on the computer as well. Nothing is unlocked by
  it; removing a device needs no PIN on the computer Nox runs on (or `nox unpair`), so the owner
  can always cut them off.
