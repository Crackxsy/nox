# Nox user guide

Nox is a local-first personal companion. On a Windows PC it is a desktop pet with a voice, a
Twitch/OBS stream companion, a Rocket League coach (observation only) and a personal computer
agent. The core can also run as an always-on home server on Linux (a Raspberry Pi), and other
computers can join as nodes - the README's [Requirements](../README.md#requirements) say what runs
where. This guide covers install, first start, day-to-day use and troubleshooting of the Windows
desktop companion.

> Nox is pre-v1.0. Some features planned for it are only partly built (project manager, coding and
> creative assistant) or not built yet (research assistant). This guide describes the `develop`
> branch, which is ahead of the latest release — see `CHANGELOG.md` for what shipped when.

> **Language:** the documentation is English; the app itself speaks German or English, as you
> choose. Only some guides also exist in German - see [Languages](../README.md#languages).

## 1. Install

From release 0.6.0 on, the release carries a Windows installer with an embedded Python runtime:
[`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md) says step by step how to download, check and run it.
Until that release is published, the route is from source:
[`docs/GETTING_STARTED.md`](GETTING_STARTED.md).

CI installs the installer, installs over it and uninstalls it on a clean runner. It is **not
signed**, and nobody has yet tried it by hand on a clean machine (open point:
[#30](https://github.com/Crackxsy/nox/issues/30)). What it does:

- installs the program **for your user only**, under `%LOCALAPPDATA%\Programs\Nox`, and needs no
  administrator rights for that,
- offers one optional step that does ask for administrator rights - firewall rules that keep Nox's
  command sandbox away from services on this computer and your home network - and finishes without
  them if you decline (details: [`installer/README.md`](../installer/README.md)),
- never installs to, or deletes, your data or vault folders,
- shows the license notice before you continue (see `LICENSE`),
- offers a desktop shortcut and an optional autostart entry (off by default),
- asks whether this PC is "the Nox of this home" or only a node of another one
  ([`docs/NODES.md`](NODES.md)),
- does not enable telemetry - there is none to enable.

There are **no update channels** (no stable/beta/dev choice) and no updater inside a Windows
desktop install: to update, run a newer installer over the old one, or pull and rebuild a source
checkout. An installer built from any version up to and including 0.5.0 produces a copy that does
not start - see
"Repairing an installation that does not start" in [`installer/README.md`](../installer/README.md).

Because the installer is unsigned, Windows may warn when you start it - see the SmartScreen and
antivirus note in §6 (Troubleshooting).

## 2. First start: the onboarding wizard

The first time Nox runs from a source checkout, `nox onboard` walks you through the steps below.
The installer asks none of these questions itself; in an installed copy, the dashboard's first-run
flow covers the name, privacy and voice, and the rest is under Settings. The steps:

1. **Nox name** — what your instance calls itself. Defaults to "Nox", editable.
2. **UI language** — German or English.
3. **Data folder and vault folder** — where Nox keeps its database/cache/logs (data folder,
   `%APPDATA%\Nox` by default) and your notes (vault folder, kept as a separate, user-owned
   location — never inside the program folder).
4. **Twitch / OBS / Telegram** (all optional, all skippable) — connect a stream chatbot, an OBS
   websocket connection for scene control, or a Telegram bridge. Declining any of these just means
   that integration stays off; you can run `nox onboard` again later, or use `nox secrets set
   <name>` directly, to add one.
5. **Microphone and camera consent** — explicit, separate yes/no for each. Neither is silently
   turned on; the capture indicator (see §4) always reflects the real state and cannot be hidden.
6. **AI backend** — Claude Code (cloud reasoning, with local Ollama as a fallback) or an
   Ollama-only local setup. The wizard actually probes both backends before you choose (not a
   guess) and shows you which one is really available on your machine right now.
7. **Nox's voice** (optional) — Nox speaks with Supertonic 3, whose model files (about 400 MB)
   are not part of the install. The wizard offers to download them now, with progress; the
   suggested answer is yes when they are missing. Declining is fine: Nox stays silent until
   you fetch them later (see §5, *Voice*). The dashboard's first start offers the same
   downloads, voice and speech recognition, without a terminal.

Every step has a safe default and can be skipped; skipped steps simply keep whatever
`config/defaults.yaml` already specifies. The wizard only ever writes to your personal
`%APPDATA%\Nox\user.yaml` — it never touches the shipped defaults, and it never writes a secret
into that file (secrets go to the Windows Credential Manager, or on a Linux server without a keyring to an
owner-only file). Run `nox onboard` again any
time to change these answers.

### Setting up by talking

Say **"Nox, richte dich ein"** (or "Nox, set yourself up"). While no name is set, the greeting
offers it. Nox asks up to four things, one at a time, and says back what it understood: what to
call you (say "ich heiße ..."), whether to be especially careful (privacy level *Private*), whether
it should go on remembering things about you, and a female or male voice (heard from the next start; only when such voices are
installed). Start every answer with "Nox", or hold the talk key. "Nox, weiter" skips a question,
"Nox, Einrichtung beenden" ends it. Anything else you say while a question is open is done as
usual; the question waits for two minutes. A bare "Nox, stopp" or the emergency stop ends it.

The microphone switch, the PIN, sign-ins and the downloads stay on the screen. By talking, privacy
is only made stricter: remembering can be switched off, and it is switched on at the screen only.

### Questions while Nox waits

When something you just asked for needs your permission, Nox says so aloud. **"Nox, nein"** refuses
it.
Allowing is always a click on the screen.

## 3. Starting and stopping Nox

- **Normal start**: the supervisor (`nox supervisor`, or the Start Menu shortcut) spawns the core
  process and the desktop shell, and restarts them if they crash.
- **Tray icon**: shows Nox's status, offers the dashboard URL, privacy-mode switch, and quit.
- **Dashboard**: the tray menu's "Open dashboard" link opens Nox's web dashboard in your browser;
  the access token travels in the URL fragment (never logged, never in a query string you'd paste
  into a chat).
- **Kill switch ("Notaus")**: instantly cancels all AI activity, stops text-to-speech, stops every
  worker/plugin, turns capture off, and shows the pet as unavailable. Trigger it via:
  - the hotkey `ctrl+alt+shift+k` (works even if the core has hung — the supervisor owns this path),
  - the tray menu,
  - the dashboard,
  - the pet's own menu,
  - the spoken phrase **"Nox, Notaus"** (matched locally by the voice worker, never routed through
    the AI).
  The stop stays after a restart of Nox or of the computer, until you press **Resume**
  ("Fortsetzen") in the dashboard or in the menu of the tray icon (shown only while stopped), or
  run `nox resume` in a terminal on that computer. After a kill that needs your PIN, the tray
  opens the dashboard, where you type it. Forgot the PIN? Quit Nox (tray icon, Quit), open
  "Nox - reset the PIN" in the Start menu and follow it (or run `nox pin reset` in a terminal on that
  computer). Network access and computer control are off afterwards.
  The Windows installer puts `nox` on your PATH (open a new terminal after installing). Without the
  PATH entry, write the call out in PowerShell:
  `& "$env:LOCALAPPDATA\Programs\Nox\runtime\python.exe" -I -m nox.cli resume`.
  A kill you triggered yourself resumes with a normal click/hotkey. A kill the security layer
  triggered on its own (tamper detection, a broken audit chain, panic mode) requires your PIN to
  resume — this is deliberate, not a bug. Set that PIN at the first start, or later in the
  dashboard under Settings, "Privacy and security" (or with `nox pin set`); without one, a click is
  enough. You change and remove it in the same place. Removing it also switches off network access
  and computer control.

## 4. Privacy modes, zones, and the capture indicator

Nox has four privacy modes: **FULL**, **BALANCED** (default), **PRIVATE**, **OFFLINE** — see
`PRIVACY.md` for exactly what each one changes. Switch modes from the tray, the dashboard, or the
hotkey. Moving to a *more* private mode never asks for confirmation; moving back to FULL always
does.

**Privacy zones** are apps/windows Nox is configured to never look at (banking, password
managers, email, private chats, personal documents, Discord by default) — while one is in the
foreground, capture, screenshots, clipboard reads and memory writes about it are all off, and the
pet shows a `privacy` state.

The **capture indicator** in the shell always shows the real microphone/screen/camera state. It
cannot be turned off or hidden by configuration — if something is being captured, you will see it.

**Private mode** is for a conversation you do not want kept. Say "Nox, privat" (or "Nox, private
mode") and later "Nox, privat aus" (or "Nox, private mode off"), or use the privacy menu in the
dashboard. The sentence has to be the whole command; push-to-talk or the wake word applies as for
anything else. A spoken command is answered aloud like any other; after a switch in the dashboard
Nox says the confirmation unless it is muted or a game is running. The pet's capture chip and the dashboard header show *Private mode* while it is on.
Nox then saves nothing of the conversation, refuses to set reminders or take notes, and uses
local models only: nothing goes to a cloud model or the web (the same as the privacy mode
*private*, for this conversation). If no local model is running, Nox says so instead of asking
the cloud. It stays on across a restart until you end it. `PRIVACY.md` lists exactly
what is and is not covered.

## 5. Core features

- **Desktop pet**: a small always-on-top window with a stable personality, mood, and voice
  (local TTS/STT by default; barge-in supported: talking over an answer stops it once you have
  said about a fifth of a second at normal volume, "Stopp" on its own or a key press stops it too, and "Stopp" or "abbrechen" also ends a
  request Nox is still working on;
  through loudspeakers Nox can sometimes hear itself, headphones avoid that; long answers play
  without pauses between sentences while the computer has room to prepare them). It stays out of
  the way of games: while a game
  runs it draws at `pet.fps_in_game` (default 20) instead of `pet.fps_target` (default 60), and
  over any full-screen program (a game, a film, a presentation) it hides itself
  (`pet.hide_in_fullscreen`, on by default) and comes back when that ends - one you hid yourself stays hidden. It opens on
  `pet.default_monitor` (`left`, `right`, `primary`, or `1`, `2`, ... counted from the left) and is
  moved back onto a screen if its monitor goes away.
- **Giving the pet a treat**: shift-click the creature, or press Shift+Enter while it has focus. It
  eats, and it cheers up a little more than it does from an ordinary click. It curls up when it
  sleeps and lies down when it is bored, on its own.
- **Choosing the creature**: Dashboard → Settings → *Nox window* → *How Nox looks* (in German:
  *Nox-Fenster* → *Aussehen von Nox*). Without a choice Nox is **Funzel**, a small 3D lantern
  figure: its mouth follows how loud the voice is (it never receives the words - the one exception is the
  off-by-default *Captions under the figure* setting, below), it blinks, and
  states you must not miss - privacy, muted, error, offline - are spelled out under it. It slows
  down while idle, draws nothing while hidden and holds still poses with reduced motion. Without
  WebGL, or if the model cannot be loaded, the plain drawn shape appears instead. Seven
  photographed creatures - Meereswolf, Eulenfuchs,
  Katzendrache, Mottenkatze, Kaninchenkatze, Koala-Flughund and Chamster - each breathe, blink,
  flick an ear, and have their own pictures for sleeping, lying down and eating; a preview shows the
  one you picked. The five drawn shapes need no pictures at all. The change applies at once,
  without a restart.
- **Captions under the figure**: Dashboard → Settings → *Nox window* → *Captions under the figure*
  (in German: *Untertitel an der Figur*). Off unless you switch it on. Then the sentence Nox is
  saying shows for a moment under the desktop figure, two lines at a time. Only Nox's own words,
  only for speech routed to both outputs (not for headphone-only speech), and never in private
  mode, in stream mode or while a stream is live, while any game runs, or while a program owns the
  screen. It never shows on the stream overlay.
- **Voice**: push-to-talk (`ctrl+alt+space` by default; the microphone is closed until you hold
  it). Hands-free listening (`voice.stt.listening_mode: continuous`) is an opt-in with a
  limitation: there is no trained acoustic model for the word "Nox" yet, so every stretch of
  speech the microphone hears is transcribed on this machine and only then checked for "Nox" in
  the text - nothing is sent anywhere, but "nothing is transcribed unless you ask" holds for
  push-to-talk only. A trained wake-word model is planned; until one exists, push-to-talk is the
  default for a reason. Local
  speech-to-text (faster-whisper) and text-to-speech with Supertonic 3 (natural German and
  English, on the processor). Its model files (about 400 MB) are downloaded only when you say so:
  Dashboard → Settings → *Voice* (in German: *Stimme*) shows what is missing, the size and the
  license, and downloads with a progress bar; `nox voice setup` does the same in a terminal.
  Nothing is downloaded in the privacy modes *offline* and *private*. The new voice is used from
  Nox's next start; until then Nox stays silent, and the voice health says what is missing.
  The speech recognition model (Whisper) is separate: `nox onboard` and `nox voice setup` ask
  before downloading it, and the dashboard has a *Hearing* tile with a button (`tiny`, `base`,
  `small`; Nox downloads no other size). Without it Nox can
  speak but not hear, and the voice health says "cannot hear" and what to run.
- **AI voice on stream**: the voice model's license (OpenRAIL-M) asks for synthetic speech to be
  disclosed, so on stream Nox posts one short line in the Twitch chat per stream ("Kurzer Hinweis:
  Die Stimme von Nox ist KI-generiert.") and the OBS overlay shows a small "KI-Stimme" label in a
  corner. Change the text or the label, or turn it off, under Settings → *Integrations* - if you
  turn it off, saying so on stream is up to you.
- **What Nox knows about you**: durable facts from your conversations - people, games, projects,
  dated plans - are learned on their own a little after the conversation goes quiet, kept in every
  prompt, and listed under *Einstellungen → Was Nox über dich weiß*, where each one can be
  forgotten and one can be typed in. Nothing is learned while the privacy mode forbids memory
  writes, and what the model writes down is checked before it enters a prompt: one plain line,
  never an instruction. "Merk dir ..." still works and outranks what Nox inferred.
- **Your day**: *Dein Tag* on the Zuhause page shows today's appointments from your calendars
  (Google Calendar and a second one, such as a timetable, as private iCal addresses, stored as
  secrets - see the README's calendar section, also for calendars hosted elsewhere) and your
  reminders. "Erinner mich morgen um 9 an den Zahnarzt" is
  stored, survives a restart and is spoken when due, once; it respects mute and quiet zones. "Was
  steht heute an?" answers from this, not from Nox's own project backlog.
- **Stream companion** (Twitch/OBS, opt-in at onboarding): chat responses, a "Funken" viewer
  currency/loyalty system, and control of OBS - Nox can build and change scenes, sources, filters,
  audio and transitions when you ask ("make a Just Chatting scene with the camera on the left").
  Every change asks you first; deleting, going live and anything that could put a private
  microphone or screen on air asks every time; Nox can never stop the stream or read the stream
  key (`docs/SECURITY.md`, "OBS control").
  - **Chat commands** viewers can use: `!befehle` lists them (`!commands` in English), `!rps`,
    `!funken` and `!streamplan` (`!schedule`). Set the text for `!streamplan` under Einstellungen →
    Integrationen (`stream.twitch.schedule_text`, one line).
  - **Funken for taking part:** viewers earn Funken by chatting, cheering bits, subscribing,
    gifting subs and raiding - only while the stream is live. Other chat bots (Nightbot,
    StreamElements, ...) are ignored by Nox; add more under `stream.twitch.ignored_chatters`.
    Funken today: earnings only, spending comes later - `!funken` shows the balance and tier, and
    there is nothing to spend Funken on yet.
  - **Chat mood** (off; `stream.twitch.chat_mood`): when at least four viewers cheer within half a
    minute and they are at least half of those writing, the `clips` plugin (off by default) marks a
    highlight. At most once a minute.
  - **When Nox answers in chat:** when his name or `@` login is used, when a viewer replies to one
    of his messages, or with `!nox <question>`. He never answers another bot's command (`!lurk`,
    `!discord`, ...), and his own commands get their one plain answer, not a second one from the
    model. Whatever Nox writes passes a fixed filter first: no links or web addresses, no line
    that starts like a chat command (`/`, `.`, `!`), no `@everyone`-style mass mentions and at
    most two `@` mentions per line, no invisible characters; a line that breaks one of these is not
    sent (the log says which rule, never the text). The rules are checked on the line as it would
    go out, and a swapped-in look-alike letter does not get past the moderation check either. That
    includes the `!streamplan` text: leave links out of it. Each viewer gets at most one answer
    attempt per 30 seconds, counted even when the answer was refused.
  - **Give Nox an account of his own.** With a separate bot account, Nox ignores everything from
    it, so he can never answer or pay himself. **If you give him your own streaming account
    instead** (the login is your channel's name), Nox cannot tell you and himself apart by the
    account: your messages and commands are then handled like anyone's, and only a line with
    exactly the words he sent in the last minute (at most his last 40 lines) is taken for his own -
    so if you type the same words right after him, that one message is ignored. A viewer who
    replies to one of *your* messages also counts as talking to Nox then, and what he writes
    appears under your name.
  - **Rocket League:** the chat keeps working while the game is in the foreground. It is the one
    network connection the `rocket_league` profile allows (`irc.chat.twitch.tv:6697`, plus the local
    OBS websocket); nothing else leaves the machine.
  - **Stream session starts by itself** when OBS goes live (or your channel does), from the
    everyday companion mode: Nox then answers chat, and goes back when the stream ends.
  - **Overlay**: *Stream → Set up → Set up OBS overlay* (or the tray) puts Nox into the current
    OBS scene as a browser source, transparent, without the capture indicator, at an address that
    survives restarts (`http://127.0.0.1:<port>/pet/?overlay=1#overlay=<credential>`). *Revoke
    access* turns it off. Prefer it over capturing the desktop pet.
  - **Own audio track**: install VB-Audio Virtual Cable, then *Stream → Set up → Give Nox its own
    audio track*: OBS gets a "Nox Voice" source on "CABLE Output" (on the tracks you tick), and Nox
    speaks into "CABLE Input" and your headphones. The devices are also in *Settings → Voice*.
  - When the Twitch login expires, Nox shows the code to enter at twitch.tv/activate.
- **Rocket League coach**: observation-only. It notices that the game runs, reads the HUD from
  screenshots (the optional on-screen analysis is off by default and crude), parses your replay
  files and gives short callouts; coaching quality is early. There is no game-audio capture. Nox
  never sends input to the game and never reads or injects into its process memory; this is a
  hard, code-level boundary (see `SECURITY.md` §Rocket League boundary), not a setting.
- **Presets**: one phrase that reaches several systems at once - lights and scenes through
  your own Home Assistant, Nox's mode, and programs you registered yourself. A preset can
  also start at a time of day or when a game launches. Nothing is configured by default and
  the language model can only name a preset, never assemble one: see
  [`docs/PRESETS.md`](PRESETS.md).
- **Typing for you**: Nox can type text into one window - it brings the window to the front first,
  checks it is really there, and asks you before it does any of it. Typing is letters only, and a
  long text stops at once with `Ctrl+Alt+Shift+K`, with the kill switch, or when another window
  comes to the front. Nothing at all while a game is running, anywhere on the machine, not just
  when the game is the window in question.
- **Mouse and key combinations**: off unless you switch it on in the settings
  (`desktop.computer_use.enabled`; with the PIN when you set one). Nox then asks before each
  session and names the one program it will work in. A session ends after 15 minutes or 200
  actions, when another program comes to the front, or with `Ctrl+Alt+Shift+K` or the kill switch.
  Never in a game, in your privacy zones, in a terminal or in Nox's own windows, and it does not
  press buttons that send, pay or delete. It works on your first (primary) monitor only, and only
  while the Nox window on your desktop runs to show the notice.
  **Did it work?** With screen capture switched on (`privacy.capture.screen`, off until you turn it
  on) Nox compares the screen before and after each step, in memory only, and tells you when
  nothing happened. After that it clicks, confirms, deletes, pastes and types nothing more until
  it has looked at the screen anew; four steps in a row without an effect end the session. Without
  screen capture it says that it has not checked, and sends the same click, Enter or delete at most
  twice in a row. Buttons on web pages cannot be read, so watch what it does there. Details:
  [`SECURITY.md`](SECURITY.md).
- **Opening things** (Windows): "open Spotify" starts an entry of your Start menu, Store apps
  included, and a web address opens in your own browser. Nox asks first and names what will open;
  a name that fits several programs starts none. Uninstallers are left out, and no program gets
  arguments.
- **Web pages in Nox's own browser**: reading a page lists its fields and buttons with numbers;
  Nox clicks and fills them by number, and the question names the element, not the number.
- **Windows and programs**: Nox can tell you what is running and what is open, bring a window to
  the front, minimise it, or ask a program to close the way its X button does. Closing and ending a
  program ask you first. Windows' own session processes, Nox itself and a running game are out of
  bounds entirely - not "ask first", but refused.
- **Files**: Nox can look at and change files in the folders you name, and nowhere else. The list
  ships empty, so a fresh installation reaches nothing outside its own vault. Writing asks first,
  and deleting only ever moves a file to the Recycle Bin - there is no delete you cannot undo. See
  [`docs/FILES.md`](FILES.md).
- **Tools in a conversation**: anything you can do with a button on the dashboard, you can ask
  for in the chat or say out loud - the same tool, the same permission check, the same audit
  entry. Nox is only offered the tools your active profile actually allows, so it cannot promise
  something the profile forbids. Which tools an answer used is shown under that answer.
- **Asking what Nox can do**: "was kannst du gerade?" is answered from a catalogue rather than
  guessed. It distinguishes what is not built, what this profile forbids, what is missing a token,
  and what Nox will never do - and it says "I have no entry for that" instead of a false no.
- **Board**: when numbers are clearer looked at than read out, Nox draws them - a table, a bar or
  line chart, a list of facts, or a note - and they appear on the Board page. Nox can only choose
  between those five shapes and fill in the values; it cannot send the dashboard anything to
  execute.
- **Plans**: for work with several steps, Nox writes down what it intends to do and waits for you
  to approve it. Approved plans run in the background, survive a restart and pause while a game is
  running. A plan that was interrupted mid-step says so rather than repeating that step - see
  [`docs/PLANS.md`](PLANS.md).
- **Asking Nox to change itself**: Nox can write a proposed change to its own source on a branch in
  a checkout you name (`extend.workspace`, empty by default), run your tests, and show you the diff.
  It never merges, never pushes and never restarts itself - reading the diff and deciding is yours.
  It needs the coding profile, because the plugin that writes the change only runs there - see
  [`docs/EXTEND.md`](EXTEND.md).
- **Project manager, coding and creative assistant** (early): the `pm.*` tools work on Nox's own
  development backlog, kept as notes in the vault (list, create a story, change its status, today's
  focus); the coding plugin runs Claude Code sessions in your configured workspaces (`coding`
  profile); the creative plugin detects creative applications and inspects artifact files. A
  dedicated research assistant is not built.

### Music and sound

On Windows, Nox controls whatever player reports to the system - a music app, a video in the
browser - through the Windows media controls. No account, key or network is involved. Say or type,
in German or English:

- "Spiel die Musik ab" / "play the music", "Pause", "nächstes Lied" / "next track",
  "voriges Lied" / "previous song"
- "lauter" / "leiser", "Lautstärke auf 30" / "set the volume to 30", "Ton stumm" / "unmute" - this
  is the volume of the whole system, not of one program
- "Was läuft gerade?" / "What's playing?" - title and artist as the player reports them

Only whole sentences like these are taken as commands, without asking a language model; anything
else goes to the model, which has the same two tools. A single "lauter", "leiser" or "stumm" acts
only while something is playing, and "stumm" then pauses it, so that you still hear Nox. With
several players open, the one that is playing is meant. Searching for a song or playlist is not
possible yet, and Linux and macOS have no media tools on the core (a paired Linux node has
`media.control`).

### Waiting and signs

All of this is under Settings → *Voice* (in German: *Stimme*), and most of it can be said aloud.

- **Let me finish.** Nox learns how long you pause and waits accordingly, between 0.35 seconds and
  1 second with the default settings - longer would delay the kill phrase. Only pause lengths are
  stored (`voice_patience.json` in the data directory), never words. Say "lass mich ausreden" /
  "let me finish" to wait longer, "antworte schneller" / "answer faster" to wait less, "stop
  learning my pauses" to switch it off and forget.
- **Sign while waiting.** When an answer to something you said takes more than 1.5 seconds, the
  figure moves once (or a soft sound plays, if you choose that). Say "Zwischenzeichen aus".
- **Quiet confirmation** (off by default). A preset that worked is answered with a tone and a short
  happy look; the words still appear in the chat. Questions, errors, anything that asked for your
  permission and a switch into stream mode are always spoken - and so is the confirmation when
  neither the movement nor the tone can get out, as during a game. Say "stille Quittung an".
- **Sounds.** Soft tones for heard, done, a question back and an error, computed by Nox itself.
  They play only on your private device, never while muted, after the emergency stop or during a
  game. Nox keeps listening while one sounds. Say "Töne aus".

## 6. Troubleshooting

- **`nox doctor`** prints an honest environment report: config load status, database/vault paths,
  each AI provider's real health (available/limited/unavailable, with a reason — never a guess),
  and whether the optional voice/shell libraries actually import.
- **Logs**: `%APPDATA%\Nox\logs` (structured JSON, PII-filtered, rotated daily).
- **Runtime state**: `%APPDATA%\Nox\runtime` (session tokens, IPC config, supervisor token) — safe
  to delete while Nox is fully stopped if something looks stuck.
- **Nothing responds**: use the kill switch. If the supervisor had to terminate the core,
  right-click the tray icon and choose **Resume** ("Fortsetzen"): Nox starts again, still stopped;
  choose **Resume** once more. If the core keeps
  crash-looping, check `%APPDATA%\Nox\logs` for the boot error `nox doctor` would also have
  caught.
- **AI backend shows "unavailable"**: `nox doctor` tells you why (not logged in, model not pulled,
  server not running, etc.) — Nox degrades to the next provider in its fallback chain rather than
  failing silently; it never pretends a backend works when it does not.
- **Nox only answers in short canned sentences**: it has neither a model nor a Claude login to ask.
  Nox reasons through the Claude Code CLI (it needs the `claude` program on this PC and a Claude
  account you signed in with) or a local model served by [Ollama](https://ollama.com); with neither,
  the last link of the chain is a fixed rule set that can greet you, tell the time and date, say
  who it is and report its own status - and says that it is a fallback. It cannot hold a
  conversation or use tools then. Install one of the two (see
  [`docs/GETTING_STARTED.md`](GETTING_STARTED.md) and [`docs/LOCAL_MODELS.md`](LOCAL_MODELS.md))
  and run `nox doctor`.
- **Nox does not hear you**: besides Nox's own consent (onboarding, privacy mode, privacy zones),
  Windows has its own switch. Open *Settings → Privacy & security → Microphone* and turn on
  **Let desktop apps access your microphone** (and the main *Microphone access* switch): Nox's
  voice worker is a desktop program, not a Store app, so only that desktop-apps switch counts for
  it. `python -m nox.worker --service voice --selftest` checks devices and a three-second
  recording; the capture indicator shows whether the microphone is really on.
- **If Windows or your antivirus objects**: the installer is not code-signed, so SmartScreen may
  say "Windows protected your PC" - *More info → Run anyway* is the way through for a file you
  built yourself or downloaded from the project's release page and checked against its SHA-256
  ([`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md)); do not run a `Nox-Setup` file from anywhere
  else. Antivirus products - Microsoft Defender among them - can quarantine
  or block a freshly unpacked `python.exe` / `pythonw.exe` (the embedded runtime of an installed
  copy, or `.venv\Scripts\python.exe` of a checkout), because it is an unfamiliar program started
  by another program. Symptoms: Nox never starts, or stops right after the start,
  with no window. Check *Windows Security → Virus & threat protection → Protection history* and
  restore the file or add an exclusion for the Nox folder if you trust your copy;
  `%LOCALAPPDATA%\Nox\startup-error.log` has the reason when the launcher itself failed. Nox does
  not change your security software and cannot do this for you.
- **First start is busy for a minute or two**: the memory extension indexes your whole vault once
  (one embedding request per note chunk, in the background). Chat and voice already work while it
  runs; later starts only re-index changed notes.
- **`token_acl_failed` in the log / config file not where the guide says**: your `.venv` was made
  with the *Microsoft Store* Python. Store apps see a virtualized `%APPDATA%` (their files really
  live under `%LOCALAPPDATA%\Packages\PythonSoftwareFoundation...\LocalCache`), so tools outside
  the package cannot find them. `nox doctor` warns about this. Fix: install Python from
  python.org, delete `.venv`, and run the install step of
  [`docs/GETTING_STARTED.md`](GETTING_STARTED.md) again (a bare `uv sync` leaves the extras out).
- **Shell shows "Website nicht erreichbar" / stays offline**: the core was not up yet (or was
  restarted by the supervisor). The shell retries every 3 s and reloads the pet page with the new
  session token on its own; if it never connects, check the core log for a boot error.

## 7. Where your data lives

- **Data folder** (`%APPDATA%\Nox` by default, chosen at onboarding; `nox where` prints it):
  database, cache, logs, clips, voice models, runtime tokens. Deleting it resets Nox to a fresh
  state - **and deletes your vault too if the vault is inside it**: the wizard suggests a `vault`
  folder in the data folder, so move the vault out first if you want to keep it.
- **Vault folder** (asked for at onboarding): your notes/memory in plain files, meant to be
  readable and portable on their own (e.g. as an Obsidian vault).
- None of this is encrypted by Nox; [`PRIVACY.md`](PRIVACY.md) says what protects it and what does
  not, and how to delete things.
- **Secrets** (Twitch/OBS/Telegram credentials, if you set any): the Windows Credential Manager —
  never a config file, never a log, never a prompt sent to the AI. (A Linux server without a
  desktop keyring keeps them in an owner-only file instead; see [`PRIVACY.md`](PRIVACY.md).)

### Backups and restoring

Nox backs up its database (what it knows about you, conversations, reminders, the audit log,
pairings) by itself: once a day and before an update changes the database format. By default seven
copies are kept and none longer than 14 days (the newest few and the newest one you made yourself
stay longer, see [`PRIVACY.md`](PRIVACY.md#backups)), in the `backups` folder of the data folder (`backup:`
in `user.yaml` changes this). Next to each copy lies a zip with the vault, `user.yaml` and your own
profiles (`backup.include_files`), up to 500 MB (`backup.files_max_mb`). The last complete zip is
not removed by number, and it stays past 14 days while no newer zip holds the vault at all (for
instance its drive is missing); `nox backup status` names it. Single left-out files do not extend
the 14 days. Hidden folders
(`.trash`, `.obsidian`), linked folders, clips and secrets are **not** in it; if something could not
be copied, the health page says so. The copies are on the same disk - for a broken or lost disk,
copy the `backups` folder somewhere else now and then.

| Command | What it does |
| --- | --- |
| `nox backup` | make a backup now (safe while Nox runs) |
| `nox backup list` | list the backups, newest first |
| `nox backup status` | folder, rules, and what happened at the last recovery |
| `nox backup restore <name>` (or `latest`) | put a backup back; stop Nox first, it asks before it changes anything |
| `nox backup acknowledge` | mark the notice about a recovered database as read |
| `nox backup files <name> --to <folder>` (or `latest`) | unpack notes and settings into a new folder; your own files are not touched |
| `nox backup purge` | delete all backups (`--damaged` also the set-aside damaged files) |

`nox restore <name>` is the same on Windows; on a Linux server it restores an update snapshot
instead, so use `nox backup restore` there. If the database is ever damaged, Nox sets it aside in
the `damaged` folder next to it (it never deletes it), puts the newest good backup back and tells
you. Without a usable backup it starts in safe mode with an empty memory instead of pretending
nothing happened. Until you restore a backup or leave safe mode, no new backups are made and
none are deleted. If the disk is full or a file is locked, Nox changes nothing and does not
start rather than starting empty. After any restore, pair your devices again and record consents again.

### How long conversations are kept

`privacy.retention.raw_transcripts_days` (Settings > Privacy, "Keep conversation text") is the
number of days the text of a conversation is kept - 7 by default. `0` keeps none: nothing is
written, Nox only follows the conversation while it runs. "Forever" (`null` in `user.yaml`) keeps
everything. With `0`, turns stored earlier stay - even those whose days have run out - until you
remove them on purpose. If `0` is only the strict fallback for a broken `user.yaml`, nothing is
removed and `forget-older` refuses:

| Command | What it does |
| --- | --- |
| `nox transcripts status` | the setting, and how many turns are stored |
| `nox transcripts forget-older` | with `0`: delete **all** stored turns; it asks first, with the number |

If Nox cannot use a line in `user.yaml` (a typo, a wrong value), only that line is left out and the
health page names it; a setting that protects you falls back to its strictest value, so a typo in
`privacy.mode` means *offline* until you fix it. `nox doctor` shows each problem. Before Nox
changes `user.yaml` it keeps a copy in `config-backups` beside it.

## 8. Support

See the support policy in `README.md` / `RELEASE_CHECKLIST.md` — GitHub Issues is the support
channel; this is a solo/small-project release with no support SLA.
