# Changelog

All notable changes to Nox are documented here, in [Keep a Changelog](https://keepachangelog.com/)
style. Versioning follows [Semantic Versioning](https://semver.org/). Every release is tagged;
changelog entries are reviewed before merge, not added after the fact.

Nox is pre-v1.0 as of this writing. See `docs/RELEASE_CHECKLIST.md` for what v1.0 itself requires.

## [Unreleased]

### Added (setting up by talking)

- "Nox, richte dich ein" asks for your name, a stricter privacy level, whether to keep remembering
  and a voice. A name is written only after your yes; by talking privacy is only made stricter and
  memory only switched off.
- A permission question of a spoken request is said aloud, and "Nox, nein" refuses it. Allowing
  stays a click on the screen.

### Security (hardening)

- On Windows a secrets file another account owns or may change is refused; one it may only read is
  rewritten for the user, byte for byte.
- A secrets file holding more than Nox writes is refused and left as it is.
- A permission rule can no longer allow every tool at high risk.
- MCP servers running without a sandbox show on the health page.

### Fixed (hardening)

- A text file cut off inside a character is read as UTF-8.
- An unreadable or write-protected secret store says so instead of reporting a missing token or a
  bare error.
- The sandbox proxy tries every address of a host.
- Two processes no longer get the same sandbox container.
- Sandbox work folders that could not be removed are retried and shown on the health page.

### Changed (screen control)

- Screen control and screenshots stay on the primary monitor, every step is checked for a visible
  effect, and after a click, key or text that showed nothing nothing more is set off until the
  screen was looked at again.

### Fixed (work mode follow-up)

- While cloud or memory are closed, only a whole spoken order starts or ends the stream; talk that
  merely mentions a stream no longer leaves work or offline mode.
- After a game, work mode comes back only with a profile that keeps cloud and memory closed, and a
  mode chosen during the game is the one restored.
- "Arbeitsmodus" and a preset's work step apply the work profile when the mode was on without it.

### Fixed (mode switch during a game)

- Switching the mode while a game runs no longer counts as the end of the game: background
  tasks stay paused, and tones, captions and the voice process priority stay as they were.

### Added (recent errors)

- Settings, System shows the last errors, also after a restart or power cut: time, module, event
  and kind of error. They are kept in a small error log next to the logs.

### Added (removing a second PC)

- `nox-node unpair` signs a PC off at the Nox at home and deletes its key; uninstalling a node
  asks whether to do that. A Nox that cannot be reached is named, to remove the device there.

### Fixed (release checks)

- A release manifest dated after the last day of the key that signed it is refused, also when
  this computer's clock is set back.

### Changed (Home Assistant connection)

- The access token no longer goes unencrypted to another computer by itself: Nox tries TLS. A
  Home Assistant on your network without HTTPS stays disconnected until you enter its address
  under Settings, Home, "Unencrypted allowed for" (`home.cleartext_host`).

### Added (work mode)

- A work mode, chosen in the dashboard or by voice: only the local model, nothing is stored.
- Off by default: cheering in the stream chat saves a clip from the replay buffer.

### Fixed (work and offline mode)

- Work and offline mode also hold for the conversation and are never lifted automatically.
- MCP sandbox hint and the node check after the audit clean-up.
- The unused speaking style field is gone.

### Fixed (after wave 2)

- "Vergiss ..." deletes only when said at the computer (local voice, shell, dashboard there); from
  a paired device or the phone Nox says where it works.
- An office document with an oversized table of contents is refused before it is read.
- Nox's browser acts on an element number only as it was when the question was asked, also on a
  paired PC.

### Security (PINs, zones and hooks)

- Wrong PINs from paired devices are counted apart from the entry on the computer itself and no
  longer lock it. The counts survive a restart.
- A new PIN that is easy to guess is refused, also while claiming a Nox-OS device. PINs that are
  already set keep working.
- The stop hooks no longer wait for a slow listener.
- On Linux, folder limits and allow rules treat upper and lower case as different.
- Privacy zones know more German window titles, and umlauts written out (`ae`, `oe`, `ue`).
- A window counts as one of Nox's by its title only when the title says "Nox" as a word.
- Restricting access to Nox's token and node folders has a time limit on Windows, and a failure for
  the node folder is logged.

### Added (stream guard)

- While a stream is live, secrets, contact data, addresses, user paths and known full names are held back from
  speech, chat, OBS text and plan steps (`stream.guard.private_names`). Twitch chat always holds back secrets.

### Changed (stream guard)

- Calendar and reminder lists are closed to the model while a stream is live.

### Changed (local first and Claude costs)

- Nox asks the local model first; Claude answers hard turns, when you say 'ask Claude', or when no
  local model does.
- Claude is used on the subscription only: no API key, paid login or extra usage unless
  `ai.providers.claude_code.allow_paid_usage` is on.
- Every call to Claude is recorded in the audit log with time, reason, model, size and cost kind,
  never its content.
- Saying no to Claude keeps that turn local, and its question and answer out of later cloud prompts
  and automatic memory.
- Extra usage or an API key ends the running call everywhere, and coding sessions end in private
  or offline mode.
- The Claude-first order written by onboarding is now read as local first.
- Switching to a privacy mode without cloud ends a running cloud answer or skill build.

### Fixed (first steps)

- A failed start says why; setup offers to start Nox and says where its icon is.
- The first start is retried if the browser did not open.
- Without an AI model Nox says where to set one up.
- The privacy statement describes hands-free listening correctly, also for nodes without a screen.
- The dashboard shows every setting's explanation, can repeat the setup, links to new versions and
  explains a missing sign-in in plain words.

### Changed (network access, tokens and start)

- Network access now runs only in a confirmed home network. After updating, open the Devices page
  and pair a device once (or run `nox pair`); the page, health and `nox pair` say when it is paused
  and how to resume. It cannot be confirmed on PPPoE, dial-up or mobile links.
- Switching network access off while it is paused can no longer be undone by pairing, and no node
  codes are given out while it is paused.
- Overlay credentials unused for 90 days expire; overlays that are open stay valid.
- The pet and dashboard pages get their own token, which no longer counts as the shell.
- A second start leaves the access token alone and says that Nox is already running.
- A damaged PIN lockout record counts as one lockout that runs out normally; unreadable state falls
  back to the previous one; certificates are written atomically and a damaged CA is never replaced
  silently; a slow sandbox start is cancelled on stop.

### Changed (confirmations and clips)

- Confirmation texts name the worst case (consent given by others, deleting all captures, a cloud
  model seeing a picture or transcript).
- Clip export and trim never overwrite an existing file.
- Titles of protected windows are not given to the model, and full paths work as own privacy zones.

### Changed (check these after an update)

- Routines can call any tool; programs a routine opens stay running; a routine phrase inside a
  negation or a longer sentence no longer starts it.
- Nox's browser uses fields and buttons by number; web search is not offered while no search
  server is set.
- A computer-use session names one program; another program in front ends it. The user guide now
  describes mouse and key combinations.
The [release notes](docs/releases/v0.6.0.md) list what else to check.

- **Screenshots are off until you turn them on.** Before, they were allowed from the start.
  Whatever needs a picture of your screen, such as the Rocket League coach's look at the game or an
  OBS screenshot, is refused until you switch on *Screen allowed* under Settings › Privacy and security. If your
  `user.yaml` already says `privacy.capture.screen: true`, it stays on.
- **A new installation does not listen until you have said yes**, in the first start, in Settings
  or in `nox onboard`. An installation you already use keeps its microphone setting.
- **Pictures do not stay.** While it runs, Nox deletes the screen, camera and browser pictures in
  its captures folder after one hour, including older ones an earlier version left there. Copy what
  you want to keep.
- **With a security PIN set**, a recording consent is entered in the dashboard with the PIN (asked
  in a conversation, Nox declines and says so), and switching on the learning of facts about you
  asks for it.
- **Tools of MCP servers and self-built skills are checked more thoroughly by their name**, also in
  German and when words are written together. A name that points at locks, doors, gates, alarms or
  valves, or that Nox keeps for itself, is refused, so a tool you had before may be missing.
- **Breaking: `hands.accept_weak_sandbox` needs an end date.** It only counts together with
  `hands.accept_weak_sandbox_until` (`YYYY-MM-DD`, at most 7 days ahead). Without one, or after it,
  it reads as off; the health page says so.
- **Home Assistant: a cover without a device class is no longer moved** (stopping it still works).
  If it is a blind, add it to `home.blind_covers`.

### Security (self-extension, sandbox and logs)

- **Self-extension no longer works in your checkout.** The coding session writes in a throwaway
  folder, and the proposal branch is built from file contents only. The branch you are on is never
  switched. A checkout with submodules, `include` entries in its git config or git hooks inside the
  checkout is refused, as is one with uncommitted changes.
- **A proposal's tests run only in a strong sandbox**, on a copy of the committed files and without
  network. Without such a sandbox they do not run, and the proposal does not count as passed
  ([`docs/EXTEND.md`](docs/EXTEND.md)).
- **Worker processes get a fixed list of environment variables**, not everything Nox was started
  with, and starting a worker that is already there does not create a second one.
- **The sandbox has more limits.** On Linux and Windows a run is ended when its work folder grows
  by more than 2 GiB. Its allowed network access is capped at 64 connections and 2 GiB per run,
  and a connection with no traffic for five minutes is closed.
- **Logs also mask phone numbers, IP addresses, street addresses and your account name in paths.**
  This works by patterns and does not catch everything.

### Changed (Home Assistant)

- Short home commands are carried out without a model only when names, numbers and every word are
  understood; anything else goes to the model.
- Smoke, gas, carbon monoxide and water alarms are announced at once and repeated every 30 minutes
  while they stay on.
- `home.never_bulk` names devices that are only switched when named alone, and `home.relays` marks
  lights and switches wired to something unknown: no short command, scene or group moves them. If
  one of the two lists cannot be read, lights, scenes and commands for several devices wait.
- **`home.areas_allowed` now also limits what Nox lists and reads**, not only what it switches.
  `home.roomless_allowed` releases entries without a room, such as scenes.
- Nox warns when the access token goes to another computer unencrypted (`http`).
- When the Home Assistant host gets a new address while Nox runs, the block that keeps commands
  and the browser away from it follows.

### Fixed (backups, deleting and settings)

- **Restoring a backup no longer brings back what you deleted.** What Nox removed because it had
  expired does not count as deleted.
- **A long pause no longer leaves a single backup.** Up to three automatic copies and the newest
  one you made yourself outlive the age limit. With automatic backups off, only your own newest
  one does.
- A recovery notice that cannot be read pauses backups and rotation until you run
  `nox backup acknowledge`. The audit check also notices when the end of the log was cut off.
- **Backups and history can be deleted in the dashboard** (Settings › Privacy and security) with
  your PIN, on the computer Nox runs on.
- **Uninstalling on Windows asks whether to remove your data.** Keeping it is the default.
- **Some data now expires.** Rocket League data past its retention time is deleted, and the log of
  messages from the phone after 30 days.
- **A removed self-built skill can be restored.** Nox asks before removing it and moves it to a
  trash folder that keeps the last 20. There is no restore button yet.

### Fixed (privacy zones, questions and settings)

- **You can protect your own programs and window titles** (Settings › Privacy and security).
  Adding is free; removing needs your PIN if one is set. Changing the zones removes the saved
  window titles. More bank and health titles are protected from the start.
- A question before an action now says in one plain sentence what the tool does.
- Two settings saved at the same moment no longer overwrite each other, and a broken `user.yaml`
  is reported with its line number.

### Security (screenshots, pictures and window titles)

- **The captures folder is yours alone.** Nox restricts it to your account before each picture;
  where that fails, the picture is not taken or not kept. A folder that is a symlink or junction is
  not used, and only files Nox named are removed. With the senses tools on, `captures.list` and
  `captures.delete` show and remove the pictures.
- **Protected zones are blanked in screenshots on Windows**, in every visible window of a zone and
  not only the one in front. This does not cover Linux, pictures from a paired device or
  screenshots of creative apps; the latter are also not deleted by themselves
  ([`docs/PRIVACY.md`](docs/PRIVACY.md)).
- **No window title is kept in private or offline mode**, panic included. Switching to them also
  removes the titles from the saved state history. A stop removes the current title. Backups made
  earlier keep titles until they are rotated out.

### Fixed (stop, panic, safety notices and voice)

- **The panic button now switches OBS to your privacy scene before the OBS extension is stopped.**
  Before, the extension was stopped first and the picture stayed as it was. Nox then leaves that
  scene alone until you resume. If the switch fails or OBS has no such scene, Nox warns you. Check
  the picture after a panic all the same.
- **You are told when a stop did not work**, in German or English and with what to do next. A stop
  from the tray or a hotkey that fails or stays incomplete also opens a warning that stays until
  you close it.
- **Security and data-loss notices stay until you deal with them.** A tool call cannot dismiss
  them, and they appear, without being spoken, even with proactivity off. Security notices also
  show at the tray icon.
- **A crashed voice service is started again**, up to three times in ten minutes and never while
  Nox is stopped. A notice says when it ends and when Nox gives up, unless proactivity is off;
  resume starts it again.
- **Muted stays muted** when you mute while the speech models still load, or when the voice service
  is started again.
- Without a desktop shell, the watchdog now prints why it is in safe mode and how to leave it. A
  desktop shell that keeps ending is noted in its log, and resume gives it new tries.

### Added (first start and memory)

- **The first start asks before Nox listens and says what it remembers**: a yes or no for the
  microphone, and a step on what is kept, for how long and where to delete it. It comes back after
  a reload until you finish or skip it. `nox onboard` no longer suggests "yes" for a microphone
  that is not already on.
- **The switch *Learn things about me from conversations*** (Settings › About you) takes effect at
  once. Off, Nox notes nothing new about you on its own and drops what was still waiting;
  "remember this" still works.
- Nox can say what it is able to perceive right now (privacy mode and zone, microphone, camera,
  screen, window titles), and a newly installed local vision model is found at once.
- **Nox-OS images install Debian's security updates every day** and restart at 04:00 where an
  update needs it. Kernel and firmware from the Raspberry Pi archive are not covered.

### Fixed (PIN and setup)

- The PIN still counts as set when `security.secret_store` is changed or the keyring is emptied.
  It cannot be checked then, and Nox names `nox pin reset` as the way out.
- The 15-minute lockout after too many wrong PINs no longer goes by the computer's date alone.
- The dashboard's Stream page asks for the PIN where switching to stream mode needs it.
- `scripts/setup.ps1` stops before installing anything when it finds an ARM64 Python on Windows,
  and says to install the x86-64 one.
- [`docs/PRIVACY.md`](docs/PRIVACY.md) now says that deleted things can stay in backups longer than
  14 days.

### Fixed (stopping plugin tools)

- A resume waits for a stop that is still running instead of being overtaken by it.
- The tray stop goes to the supervisor when the core does not answer.
- A reply to the phone that hangs no longer delays a `/kill` sent after it.
- A listener or privacy step that hangs no longer keeps the kill switch from stopping everything else.
- The kill switch no longer waits without limit for a stop step that hangs while cleaning up.
- **Stop ends the work, not only the waiting.** A plugin tool call that is stopped, replaced by new
  input or past its time limit is now cancelled in the plugin's process too, self-built skills
  included. A coding session ends its Claude Code CLI and everything it started, also during a
  repair attempt, and a repair that succeeds is reported as finished instead of failed.
- **Self-extension:** a cancelled proposal ends its test run.
### Security
- Words that may not be yours (for example while Nox controls a PC) start no routine and switch no
  mode, setting or music. Saying stop also ends a computer-use session. Over remote access,
  "Vergiss …" reads nothing out and deletes nothing; it says that this works at the computer.
- While Nox controls input, only requests named in one list stay usable.
- Restarting the computer with the date set forward no longer ends a PIN lockout.
- Nox no longer accepts a package's licence terms for you.
- Your own privacy zones also hold for typing and clicking on paired PCs (update the node).
- CI and the installer build pin every GitHub action to a commit and install uv from hashed
  requirements; CI and `scripts/setup.ps1` refuse a `uv.lock` that no longer fits the project.
- `installer/README.md` says how to check a downloaded Windows installer against the signed
  release manifest, with the trusted keys named outside the release.
- `scripts/setup.ps1` stops at Microsoft Store Python instead of saying Nox will run with it.

### Fixed (modes and request limits)

- A mode is switched together with its security profile or not at all. If the profile cannot be
  applied, Nox says so, keeps the previous mode and never allows more than before. A switch that was
  meant to restrict may then fall back to the configured profile or to `offline`.
- With a PIN set, a mode switch that would allow more than both the current and the configured
  profile (cloud, memory, screenshots, folders, tools, hosts, rules) asks for it; voice and presets
  cannot enter a PIN and are refused. The shipped everyday modes need none on the default setup while the profiles are unedited.
- A detected Rocket League match follows the same rule: where the game profile would need the PIN,
  only the mode changes. The end of the game restores the profile that was active before it.
- Only loopback addresses and `localhost` count as this computer.
- A chat message is limited to 16,000 characters.

### Fixed
- Questions in whole sentences now find what Nox remembered, including notes without an
  embedding; missing embeddings are made up once Ollama is back.
- The part of an answer you heard before cutting it off is kept. Words the recogniser hardly
  trusts run no command until you say them again.
- Saying only "Nox" gets a tone and a movement, a failed recognition is said aloud, and markup,
  links, emojis and code blocks are no longer read out.
- Long typing can be stopped with the stop hotkey, the kill switch or a window switch.
- A satellite whose speech engines do not start retries at most once a minute and keeps nothing
  half-loaded.
- "Rollo auf 40 Prozent" moves a blind to that position instead of opening it, and "um 5 Grad
  wärmer" is no longer taken as a target temperature.
- "Rollo ein bisschen runter" or "etwas hoch" no longer moves a blind all the way; how far is left
  to the model, also for switching a lamp on or off.
- **Stopping ends the programs Nox started.** After a cancel, "stop", the emergency stop or a
  tool's time limit, preset actions, the test run of a change proposal, git, clip trimming,
  package installs, cloud calls, notifications, media commands, MCP servers, plugins, workers,
  model downloads and the automation browser no longer run on, and neither does what they
  started themselves. An application a program opened and left behind stays open. A preset
  action may now use its whole configured time, and a package install has 15 minutes. On Linux
  a cancelled package command is asked to end, not killed.
- **Backups hold the notes and settings.** A backup held the database only. A zip next to each
  copy now holds the vault, `user.yaml` and own profiles, rotated and purged with it
  (`backup.include_files`, `backup.files_max_mb`); `nox backup files <name> --to <folder>` unpacks
  it without writing over anything. The health page says when the newest one is incomplete.
### Fixed (status display)

- A stop now lets go of everything: the model request is closed while Nox is speaking, a
  voice satellite drops the rest of an answer, a cancelled session close still ends its
  process, and nothing that was waiting starts during shutdown.
- A dashboard or pet that loads or reloads shows the microphone, camera and screen permissions in
  force, not "nothing" until the next change.
- The settings switches for these devices show the value in force; after an unreadable privacy file
  they no longer read "on".
- No green dot or "everything is running" while the state is unknown, disconnected or only partly
  working; computers and home devices show "unknown" without a connection; paired phones read
  "paired" instead of "active".
- The OBS pre-flight check reports `unknown` instead of `green` while items are unchecked.
- Plainer German and English texts for microphone and voice problems.
- Cloud permission is included after a reload, and the pet says "allowed" instead of "active".
### Fixed (plugins)
- **Home Assistant:** switching to private or offline ends the open session and no further call is
  sent. A scene or group holding a lock, garage door, alarm panel, script or automation is
  refused. Unreachable devices are no longer reported as switched, set points stay inside the
  device's limits, hidden and diagnostic entities are left alone, houses larger than 1 MiB
  connect, and the last state of every device arrives despite the rate limit.
- **OBS:** a privacy scene that does not exist is shown in health and fails the preflight. A
  preflight with unchecked items is never green: without a failure or warning it is unknown, and
  it names them.
- **Telegram:** messages older than five minutes are not carried out; long texts are split
  instead of cut.
- **Twitch:** a line Twitch turns down is an error with its reason. Two sentences such as
  "gut. Top gespielt" are no longer blocked as a link.
- **Coding:** a CLI writing much error output no longer blocks, and the end of it is kept.
- **After an emergency stop** "resume" starts the plugins again. A plugin that never registers is
  reported as failed, plugin calls name their target to rules and the audit log, and errors in a
  sandboxed plugin's event handlers are logged.
- A call on several devices is checked device by device, the strictest answer counting. Every
  part of a split Telegram text counts against the rate limit. A switch to private while the Home
  Assistant session is still being opened leaves none behind, and with rooms restricted a scene or
  group is refused unless every member is in an allowed room.

### Added
- Nox opens installed programs, web pages, files and folders by name, after asking; it searches
  your folders and reads Office documents.
- "Vergiss, dass …" / "forget that …" removes remembered facts after asking which.
- "In 10 Minuten nochmal" / "Schlummern" puts off the reminder that just went off.
- A notice when Nox is given up without a window or the window stays gone, with a retry.
- See and delete what Nox's own browser keeps (`browserdata.size`, `browserdata.delete`).
- A voice satellite can be given its room (`nox-node voice setup --room`), and Nox is told that
  unqualified commands spoken there mean that room.
- **The release carries the Windows installer.** The release workflow builds
  `Nox-Setup-<version>.exe` from the tag, installs, upgrades and uninstalls it on a throw-away
  runner, and attaches it with its SHA-256; it is listed in the signed manifest like the other
  files. The installer is still not code-signed. Install guide in English and German
  (`docs/INSTALL_WINDOWS.md`), release notes in `docs/releases/`.

### Security
- **Recording consents run out after 30 days.** Stored consents count from the day they were
  given; granting one again starts a new period. The confirmation of a recording names who agreed,
  the wording and the dates.
- **A long recording stops** as soon as the microphone is no longer allowed or the consent is
  withdrawn or expires, and what was recorded is discarded. It cannot run without a visible
  indicator, and it is not offered while no recording backend is connected.
- **Approving a plan shows what runs.** The question before `plans.start` lists every step with
  tool, risk and arguments, with secrets hidden; `plans.list` carries them for the windows on this
  computer only.
- **A story title cannot leave the stories folder.** `/` and `\` are refused, and characters a
  filename cannot hold are kept in the title only.
- **Removing or resetting the PIN switches off network access and computer control**, at once and in
  `user.yaml`. If that cannot be saved, the PIN stays. Connected nodes and satellites
  are disconnected and the node port closes.
- **With a PIN set, switching on any learned skill asks for it**, not only one with a new host or a
  stored key.
- **The PIN is set, changed and removed in the dashboard**, at the first start and under Settings,
  "Privacy and security"; a paired device still cannot. A forgotten PIN has a Start menu entry,
  "Nox - reset the PIN".
- **Reading notes is limited.** `vault.read` reads Markdown notes only and hands out a long note in
  parts of 20,000 characters.
- **Inbox notes carry their real origin.** The model can no longer set `source` or `confidence` of a
  note written to the inbox; words not known to be your own are marked unconfirmed. Such a note is not searched and not put
  into a prompt; it stays in the inbox, and removing `:unconfirmed` from its `source` confirms it.
- **Deleted text leaves the database file.** Forgetting a fact and deleting all conversation turns
  overwrite the text and empty the write-ahead log. Backups made earlier keep it until they expire.
- **Changes to what Nox knows about you are audited:** adding, confirming and forgetting a fact,
  by number and without its text.
- **Paired devices expire when unused.** A phone or tablet that has not been seen for 90 days is
  removed, shown as removed in the list and has to be paired again. This also applies to devices
  paired earlier.
- **Network pairing limits.** A pairing request is given up on as soon as it is too long, and a
  new device still gets an attempt when the shared limit is used up.
- `nox pair` says where to switch network access on in the dashboard.
- **The local server is stricter.** It answers only requests addressed to this computer and
  WebSocket upgrades from its own pages or from programs. The pet and the dashboard are served
  with a content security policy and cannot be framed. Connections that have not logged in,
  requests in progress per client and repeated warnings in the log are capped. A worker or plugin
  that sends events too fast has the surplus dropped and is disconnected only if it keeps going,
  and answers the core asked for no longer count against the rate limit.
- A plugin that does not come with Nox is no longer treated like a shipped one because its tool
  carries a known name. It counts as a network tool unless the sandbox holds it to no hosts, and
  keeps what it is given unless it only reads.

### Security
- **Privacy rules follow what a tool does, not what it is called.** Every tool of Nox and of its
  bundled plugins now states whether it uses the network, keeps words of the conversation, or takes
  a picture or sound. Pictures from OBS, the browser, the Rocket League and the creative plugin
  follow the screen switch and privacy zones; coding sessions, change proposals and learning a skill
  count as online. A tool that states nothing counts as online and as keeping what it is given, so
  **self-built skills and other plugins that do more than read are refused in private mode**.
- **The capability report agrees with the call.** It no longer lists network tools as usable in
  private or offline mode.
- **"Remember for this session" is offered only where it works.** For medium and high risk in a
  conversation it had no effect, because the call's own result cancelled it.
- **The dashboard asks for the security PIN.** A security or privacy setting, a preset change and
  adding, approving or switching on an MCP server were refused with a PIN set, because no PIN could
  be entered. A dialog now asks after the refusal and says when the PIN is wrong or locked, or that
  one has to be set first (`nox pin set`). The PIN is not stored.
- **Saving asks after note text.** Once text from your notes has gone into a conversation,
  writing a memory or an inbox note from it asks first. A plan keeps what its conversation held,
  so its saving steps ask one by one. Pasted text answered by a shortcut counts as pasted too.
- **Notes, memory and files are closed on stream.** While a stream is live, conversations are
  refused `memory.search`, `vault.read`, `file.list`, `file.read` and the `pm.*` tools that read
  the vault.
- **A sandboxed MCP server connects only where its entry says.** A local server now needs `hosts`
  in `user.yaml` (`api.example.org` for port 443, or `host:port`); without the list it has no
  network. **Existing servers that use the network need the list added**, and a changed list asks
  for approval again. The dashboard takes the list when a server is added, shows it before the
  approval, and a server says when its list opens nothing.
- **The audit log stores targets without URL parameters or secrets.** Entries past their retention
  period are removed only from a chain that verifies, and each removal is itself written into it.
- **Model downloads** go through the egress guard: HTTPS to the model host and its CDNs only. The
  Ollama client used by the setup wizard's check reaches this machine only.
- **Overlay credentials:** a failed write changes nothing, and a file that cannot be read is kept
  under a new name instead of being written over.

### Added
- **Captions for headphone answers.** *Captions under the figure* showed nothing with the usual
  headphone routing. The new switch *Captions for headphone answers too*
  (`pet.subtitles_private`, off by default) captions those answers as well, with the same limits:
  never in private mode, on a stream or during a game. The figure is visible in screen shares and
  recordings, which is why it is a switch of its own.
- **Funzel is livelier.** It waves when it appears, ducks and smiles at a click, looks towards the
  pointer and now and then looks around, stretches, yawns or wonders while idle. A saved clip, a
  finished or failed coding session, a reminder, a security or data-loss warning and a raid, sub or bits in
  Twitch chat show on its face for four seconds (not in the quiet hours or with the microphone
  off). It **dances only when asked**: double click, or T on the
  focused figure. A happy state is one burst of hops instead of bouncing for as long as it lasts.
  Muted, in a privacy zone, stopped or asleep it holds still; so it does under reduced motion.
- **Music and sound on this PC (Windows).** "Play", "Pause", "nächstes Lied", "Lautstärke auf 30"
  or "was läuft gerade?", said or typed in German or English, controls whatever player reports to
  Windows, without an account or a key. The model gets the same through `media.control` and the new
  `media.now_playing`; titles count as untrusted text and are not read out in panic or safe mode.

### Fixed
- With node network on, a tool run on this computer gets its own preparation again (the page of a
  browser action, whether a field takes a secret, the resolved file path).
- A status change finds a story by its exact id (a story no longer matches one whose id only starts the same).
- One unreadable or duplicate note no longer empties the project index; skipped notes and a failed
  reindex show in the `pm` health check.
- Story notes are written in one step, and not over an edit made in the meantime.
- Plans: wrong step arguments are refused when proposing, an unknown tool gets similar names instead
  of the whole list, and paused, cancelled and older plans stay in the history.
- **Files are not lost by replacing them.** A file that a write or a move replaces goes to the
  Recycle Bin first, writes are swapped in whole, and a configured folder itself is never moved or
  deleted. Reading a large file loads only what is returned, one unreadable entry no longer hides a
  folder listing, and single files can be moved to another drive.
- **Tighter limits for files.** Nox's own folders, key and password files and privacy-zone paths are
  out of reach inside every configured folder; reading something that looks sensitive asks first.
  Profile folders and rules hold for both ends of a move and for calls sent through the device
  router, and a folder is looked through before it is moved, replaced or deleted.
- **Tighter limits for mouse and keyboard.** Nothing is sent into privacy zones or terminals.
  Shift+Delete and Ctrl+Enter are never pressed, and send, pay, order and delete steps that Nox can
  recognise are left to you, also on Delphi and WinForms buttons and in typed text.
- **Privacy choices survive a restart.** A stricter privacy mode, a capture device switched off and
  private mode are still in force after Nox starts again; a kept choice never relaxes the
  configuration. The banking privacy zone knows more banks, brokers and banking programs, and a
  zone takes effect even when storing the window sample fails. Private mode now stays on across a
  restart, and so does the offline mode that panic switches to, until you choose another level. If
  the saved choice cannot be read or written, Nox takes the strictest state and says so.
- **Private and stream turns, voice failures and unreadable notes.** Nothing is learned from a
  turn that was private at any point, including in modes without cloud access. While a stream runs
  or Nox is in stream mode, whatever the other mode, nothing is learned, the profile and retrieved
  memories are left out of the prompt, the conversation is kept apart from the one off air, and a
  turn that began off air is ended or says no more than that Nox is on air. A live Twitch
  channel counts as a running stream, also without OBS. A failing voice no longer costs the
  answer. A note that cannot be read is skipped and no longer ends the vault scan, and
  `nox: ignore` also holds with a byte order mark or stray spaces around the `---` lines. A note
  that opens with `---` but has no readable frontmatter block is not indexed.
- **Private mode refuses every tool that keeps text.** Reminders, plans, watches, clip tags and
  similar were still saved while it was on.
- **Memory keeps to what you confirmed.** Unconfirmed facts no longer reach the model through
  search, anything that keeps text (memory, note, reminder, plan) asks first when the
  conversation holds text from outside, and
  "remember this" is listed where you can delete it (earlier invisible notes appear there to be
  confirmed). Forgotten facts are not learned again, every fact stays listed past 200, new privacy
  zones and `nox: ignore` apply when notes are read, expired entries are deleted hourly, and the
  health page says when search is keyword only.
- **A stop ends a running answer reliably.** Also when a tool is just running into its time limit
  or the answer was interrupted before: "Stopp", the kill switch, quitting and ending private mode
  cancel it again, and the kill switch ends running tools without waiting for the answer first.
- **Phone commands no longer wait for a chat.** While an answer for the phone was still being
  written, `/kill` and `/privacy` sent after it were only handled once the answer was done. Phone
  chats now run beside the commands: still one at a time and in order, `/kill` drops them, and an
  unpaired device gets no pending answer.
- **"Stopp" works while Nox is still thinking.** A stop phrase on its own ("Stopp", "Nox, stopp",
  "abbrechen", "cancel") now ends the answer while the model or a tool is still at work, not only
  once Nox speaks, and is no longer sent to the model as a new question. Said without the name it
  ends a spoken request only, never a typed one.
- **A tool call a plugin makes follows the same rules as every other one.** It went to the tool
  directly after the permission check. It now has its input checked, is written to the audit log
  under the plugin's name, has a time limit and is stopped by the kill switch. An "allow" you
  had Nox remember for your own request does not count for it.
- **A tool that did not work is no longer counted as a success.** When a tool answered that it had
  failed (a refused file write, a device that is offline), Nox recorded the call as "ok". It is now
  recorded as failed, the model is told that it did not work and why, and presets, plans, watchers
  and the dashboard see a failure too. A preset says a tool's reason as one short line, and the
  conversation that hears it treats those words like any other content Nox did not write.
- **Home commands: a room, a question, a "not".** "Alle Lichter im Wohnzimmer aus" switched the
  whole home, "Ist das Licht in der Küche an" switched the light on, and "nicht ausmachen" switched
  it off. A sentence is now only executed when every word of it is accounted for: a named room
  limits "alle", "außer"/"except" leaves rooms or devices out, and a question, a negation, a
  condition, a delay or an unknown room switches nothing (the reply is "not understood"). Polite
  requests ("kannst du das Licht anmachen?") stay commands. "Flurlicht" is read as the light in the
  Flur, and "Licht aus" without a room works where all lights are in one place. The refusal list also
  sees inside compounds ("Rolltor", "Haustuer", "Tiefgaragenrollladen"). A switch, or a cover without
  a device class, with such a name or room is no longer listed, and none of them is listed when the
  registries cannot be read.
- **The watchdog's control token stays with the core.** Processes the core started inherited it
  through their environment, and the desktop shell was handed it although it reads the protected
  token file. The core now removes it from its environment once read, and only the core gets it.
- **Home commands move only what is clearly harmless.** A way in can have any name ("Zufahrt",
  "Pforte"), so such a sentence now switches a socket only if it reports `outlet`, and a cover only if
  its device class and its name both say it is a blind, curtain or awning. Other switches, covers and
  scenes are left to the chat; "alle" leaves them out and says how many. `home.quick_targets`
  releases single ones.
- A coding session now runs with its own fixed settings only. The workspace's Claude Code
  settings and project instructions (`CLAUDE.md`) are no longer loaded.
- **An emergency stop through the watchdog counts only once it has happened.** The core confirmed
  the watchdog's stop on receipt, so a stop that then failed or hung went unnoticed. The core now
  also reports the outcome, and without a success report in time the watchdog ends the processes.
  A plugin or MCP server that did not stop now counts as a failed stop, and so do the Claude Code
  session, a running skill build and computer use, whose stops now show in the kill report.
  An MCP server process that did not end is kept and ended again by the next stop, no second one is
  started beside it, and a server still starting is ended too. A kill ends a skill build at once,
  with everything it started. A skill still starting in its sandbox does not come up, and a stop
  asked for by a plugin goes on although it stops that plugin too. Switching off or removing a
  server or a skill takes effect even when saving or stopping fails, and says so.
- First start: "Next" on the privacy step no longer loosens a level that was tightened elsewhere
  while the step was open.
- First start: the last page says how to talk to Nox, with the push-to-talk key that is set, and
  says when speaking will not work yet (microphone off, files missing, restart needed).
- **A model that hangs no longer takes the whole time with it.** The fallback now gets its share
  of the time limit, a chat answer has to start within 20 seconds
  (`ai.router.first_chunk_timeout_s`) before the next model is asked, and the fixed answers are
  reached in any case. A cloud model is still never asked in the private or offline mode, and a
  model that has already started a tool is not followed by a second one.
- Switching to "Local only" or "Offline" now stops a local model download that is already
  running, as it does for the voice downloads.
- First start: a new step says what Nox can think with. A signed-in Claude Code or a local model
  is recognised; without one the local setup is offered with its download size and starts only on
  a click, and a privacy level that leaves only fixed sentences says so.
- First start: the privacy choice now comes after the downloads, so a strict level no longer
  blocks the voice and speech recognition before they could be fetched; choosing such a level
  with something still missing says so and leads back.
- "Remember for this session" now covers only the target it was given for (that file, device or
  recipient) instead of the whole tool. Answers remembered before this change are asked again.
- Smart home: a scene, a switch or a cover that Nox decides on now asks first. A click on this
  computer's dashboard and a step of your own preset run as before, and stopping a cover never
  asks.
- The desktop's permission dialog closes as soon as the question is decided elsewhere (the
  dashboard, a paired device or the timeout) instead of staying on screen.

### Added
- **Forgotten PIN.** `nox pin reset` removes it, only at the computer Nox runs on: in a terminal,
  with Nox stopped, after a typed confirmation, and written to the audit log.
- **Private mode.** A switch for one conversation ("Nox, privat" at this computer's microphone,
  or the dashboard's privacy menu; off after every start). While it is on, Nox uses local
  providers only (it runs as the privacy mode PRIVATE: no cloud model, no web request that carries
  the conversation) and saves nothing: no history, facts, memories, notes, reminders, or free text
  in the audit log and the log. If no local model answers, Nox says so and never asks the cloud, also not as a fallback when it comes on during a request. A sentence that only names the mode switches nothing and asks no model.
- **Voice: let me finish.** Nox learns the length of your pauses (numbers only) and waits
  accordingly, within fixed bounds that keep the kill phrase within reach; "lass mich ausreden" / "answer faster" adjust it.
- **Voice: a sign while waiting.** One movement or soft sound when an answer takes a while.
- **Voice: quiet confirmation** (off by default): a preset that worked gets a tone and a nod
  instead of a sentence. Questions, errors and security-relevant cases are always spoken, and so
  is the confirmation when neither the movement nor the tone can get out.
- **Voice: Nox's own sounds** for heard, done, a question back and an error, generated in code,
  quiet, switchable, and kept out of the speech input. Listening goes on while one sounds, so a
  stop or kill phrase said into a tone is still heard.
- **The figure sleeps and wakes.** While Nox is muted, the microphone is not allowed, or the
  user's quiet hours are on and nothing has happened for a few minutes, the figure sleeps: eyes
  shut, slow breath, little drawing. The reason is always written next to it ("stumm",
  "Mikrofon aus", "Ruhezeit"). When something wakes it, it stretches once, without holding the
  answer back; under reduced motion it just wakes. In the quiet hours it also moves less while
  awake. Only states that already existed are shown: no new permission, no new data to the page.
  Why the figure rests goes to the desktop pet alone: the core sends every other role (dashboard,
  phone, plugin, paired device) the event without it, and the stream overlay sees `pet.*` events
  through an allow-list. A page that loads late is told through `state.get`, and the push-to-talk
  key wakes the quiet-hours sleep at once. In the offline mode the figure writes both words.
- **The figure shows doubt and asking back, in words and in posture.** When what Nox heard was
  recognised with low confidence the figure tilts its head and says "unsicher"; while a question
  waits for the user's answer (a permission prompt) it stands attentive and says "wartet auf
  Antwort". The posture only ever backs up the word, ends with the answer, never holds an
  answer back, and the figure holds one resting pose under reduced motion. Errors, mute and
  privacy keep their own pose; an open question outranks sleep (the figure wakes and says "wartet
  auf Antwort") while the reason it would sleep ("Mikrofon aus", "Ruhezeit") and the offline mode
  stay written next to it. A question lasts only until the time the core gave it (at most ten
  minutes), and a turn that is cancelled while it waits closes its question with a denied,
  audited decision, so no page keeps asking. A page that loads late is told the posture too. The
  mouth keeps following the voice. The core decides from a number (the recognition confidence) and from the open questions,
  never from what was said; the posture goes to the desktop pet alone, like why the figure rests.
- **Captions under the figure** (off by default; "Untertitel an der Figur" in the settings).
  Each sentence Nox says appears for a moment below the desktop pet, two lines at a time, and goes
  after the sentence. Only Nox's own sentences, and only those routed to both outputs: speech for
  the headphones alone is never turned into text, because the pet window is not hidden from a
  screen capture. Never on the stream overlay, never in private mode (also when it is switched on
  while a caption is up), never in stream mode or while a stream is live, never while any game
  runs or a program owns the screen (the same fail-closed game check the input modules use, asked
  at every sentence). Secret values, e-mail addresses and user names in paths are masked before
  the text leaves the core. The words reach the pet page only through a `subtitle.*` event of
  their own, which no other role may receive; the page still never sees the raw conversation.
- **A setting that is a switch accepts only `true` or `false`.** `config.set` refuses the string
  "false" (or 0, null, ...) for a switch, and the live appliers switch a capture, computer use or
  captions on only for a real `true` (`bool("false")` is `True`).

### Security
- **A restart no longer lifts a stop or a panic.** Both are written down and stay until you resume
  them, also when the stored file is damaged or gone. Resume in the dashboard or the tray menu, or
  run `nox resume` on a machine without a screen.
- While Nox controls mouse and keyboard, on this PC or a paired one, the desktop now says so:
  a notice on top of other windows with a stop button, and its own tray icon. A session on this
  PC also ends by itself when its time or action budget is used up, instead of only at the next
  action.
- A plugin publishes only the events its manifest declares, in its own namespace or in one of
  the shared ones (`clip`, `game`, `stream`). Remote messages are accepted from the Telegram
  plugin only.
- A voice or plugin worker no longer applies a registration reply of a connection that was lost
  before the reply was processed. Such a reply could open microphone, camera, screen or cloud
  again, or leave the private mode, although the worker had just closed everything.
- Events to everyone but the shell and the dashboard are an allow-list, field by field: a
  paired device, a plugin or a worker no longer receives failure texts or file paths, and
  unknown events and fields are not sent.
- Masking of long texts no longer blocks the event loop; `health.detail` is cut to 500
  characters, and a comma in a folder name no longer ends a masked path.
- **The speech model (Whisper) is checked against a fixed SHA-256, like the voice files.** The
  `tiny`, `base` and `small` files are pinned to their size and SHA-256 next to the pinned revision.
  The download discards a file that differs, and the engine loads a model only when its files match
  - also one that is already on disk (an older install's cache layout included). A size without a
  recorded hash (`medium`, `large-v3-turbo`) is never downloaded or loaded, also not from files
  placed by hand; the voice health line says "no recorded SHA-256" or "do not match" in fixed words,
  without a path. The dashboard shows a damaged model as missing, so the download is offered again.
- **The voice worker no longer listens before the core has allowed it.** It started with the
  microphone allowed and only learned otherwise from the next privacy change, so a microphone
  switched off in the configuration (or panic, safe mode, a privacy zone already in force when it
  connected) did not stop it from listening. The core now sends the capture state in force with
  the registration reply, on the first connection and after every reconnect; the worker stays deaf
  until then, closes the microphone while the connection is lost, and takes a missing or unclear
  answer as "off".
- **Extensions start with nothing allowed, too.** The Rocket League extension could capture the
  screen right after it started even when screen capture was off, panic, safe mode or a privacy
  zone was already in force, and an extension's network access followed "balanced" until the first
  mode change. Every extension now starts offline with no capture allowed; the core hands over the
  privacy mode and the state of microphone, camera, screen and cloud when the extension registers,
  a lost connection closes everything again, and a missing answer counts as "off".
- **Privacy changes can no longer overtake each other.** Every capture and mode state, and the
  state sent with a registration, carries a rising number and the identity of the running core;
  the voice worker and extensions ignore an older "allowed" or a looser mode that arrives after a
  newer one, also when the newer change is processed before the registration reply. Before that
  reply, a change can only close. A failed re-registration of the voice worker is tried again a
  few times; until it succeeds the voice tile says the microphone is not allowed instead of
  claiming Nox listens. The capture indicator of the computer tools no longer reports a kind as
  on that the privacy settings do not allow.
- **Rocket League calibration respects the screen setting.** `rl.calibrate` takes its screenshot
  through the same gate as the capture loops: while screen capture is not allowed it refuses
  with a reason and captures and stores nothing.
- **Extensions reconnect after a lost connection** and register again; until then they stay
  offline with nothing allowed, and their health line says "lost its connection to the core".
- **`mic.record_long` also checks whether the microphone is allowed**, not only the stored consent,
  so a recording backend wired later cannot record past the privacy settings.

### Fixed
- **Follow-up questions work.** With hands-free listening, the sentence after Nox's answer no
  longer needs the name: one per answer, at most five in a row, within
  `voice.stt.conversation_window_s` of the answer (now 8 s by default, was 20; 0 = off). Before,
  such sentences were transcribed and then ignored. Because such a sentence may come from somebody
  else or a television, it switches nothing, changes nothing (tools only read), leaves private mode
  as it is and is not learned from.
- **Deleting never destroys.** On a network or removable drive, with the Recycle Bin switched off,
  or for something larger than the bin, `file.delete` could remove files for good while reporting
  them as recoverable. It now refuses there, and wherever that cannot be established, and says why.
- **No folders, user names or device names from the voice package.** Voice logs and tile
  details drop paths and the user name, the capture notice carries a health code instead of a
  system message, a refused download keeps its HTTP status, an invalid voice config its field and
  kind of error, and a failed download says what to do next.
- **`/health` no longer repeats the speech detector's exception texts.** The energy-fallback note
  says `model_missing`, `hash_unknown`, `load_failed`, `run_failed` or `too_slow`; the text, which
  can name folders on this machine, goes to the worker's log only. `/health` needs no sign-in.
- **Every `/health` reason is now a fixed code.** The notes folder, disk and audit-log checks, the
  microphone, the AI providers, plugins, calendars, sensors and the stream sign-ins answer with
  short documented codes (`vault_unreadable`, `mic_no_input`, `probe_error`, ...) instead of text
  that could carry a folder, a device name or an exception. What went wrong is in the local log
  (`health.detail`, with the usual masking), and a check that answers in its own words is reported
  as `detail_in_log`. The dashboard words every code in German and English; the codes and what they
  mean are listed in `src/nox/core/health_reasons.py`.
- **A paired device sees health codes, not this computer's details.** The provider rail, the plugin
  list, the capability overview and the health history on a phone or tablet show the same codes as
  `/health` (worded in German and English); the `plugin.*` and `ai.*` events the hub pushes to it
  carry codes or nothing instead of a plugin's or a provider's own words. A provider's version,
  model name or exception text, a plugin's error and old history rows in their own words stay with
  the shell and the dashboard on the computer Nox runs on. Decided in the core, per role.
- **`/health` shows no self-chosen component names.** A plugin's check is named after its folder; a
  name outside the fixed shape (a path, a line break, a sentence, too long) appears as a stable
  placeholder (`plugin.#3f09a2c1`) that no other component can take, and the real name goes to the
  local log. The system level's reason is a code (`critical_degraded`) instead of the list of
  failing components.
- **The health detail log keeps file names, not folders or user names** - also for paths with
  spaces, shares, `file:` URLs and umlauts - and no longer writes a new warning every round for a
  detail whose counts move (free megabytes, failure counts); a new HTTP status or error number is
  logged at once, and a failure that comes back after recovering is logged again. Provider texts
  and the start greeting are matched by whole words and exact codes: "disconnected" is no
  connection failure, and an unverified sign-in no longer gets the advice for an expired one.
- **Dashboard: the health sentences follow a language switch,** and fall back to English when the
  German part cannot be fetched, instead of showing raw codes.
- **A left click on the tray icon opens the dashboard.** It used to hide the figure; showing
  and hiding Nox is in the tray menu.
- **A first start that speaks, or says why not.** `scripts/setup.ps1` installs the
  `voice-supertonic` extra the default voice needs, like the other installers. The wizard no
  longer points at a dashboard address without a session token (which only shows "no token") and
  gives a start command that works from a source checkout. The shell opens the dashboard by itself
  on the first start. When the `voice` health line says the
  voice worker is not running, or that Nox cannot speak or hear, the shell shows a notification
  and keeps it in the tray tooltip.

### Added
- **Voice and hearing without a terminal.** The first start has a fourth step that offers the
  voice files and the speech-recognition model, each with size, license and its own button; the
  speech model also has a tile under Settings -> Voice (`voice.hearing.*`, same privacy rules as
  the voice download). Texts no longer claim that Piper speaks until the download: Nox ships no
  Piper voice files and cannot fetch them.
- **Pet: Funzel, a 3D figure (`pet.variant: funzel`).** Drawn with three.js in its own lazy chunk
  (the other creatures do not download it; about 160 KB gzip, budget 175). All functional states and the 21
  expressions map to six animations and morph targets, the mouth follows `tts.level`, it blinks,
  privacy, muted, error and offline are labelled, frames drop while idle or resting and stop while
  the window is hidden, reduced motion holds the poses, and without WebGL or the model the plain 2D
  pet appears. The renderer knows only clip and morph names, so another model with the same names
  needs no code. New runtime dependency: `three` (MIT). The model (about 56,000 triangles) adds 3 MB to the pet page, the
  installer and the release's UI archive. **`funzel` is the new default**: it applies to every
  installation that never chose a creature, not only to new ones; a saved choice stays.
- **Voice: the speech model is never downloaded by itself.** `faster-whisper` fetched its model
  from Hugging Face on first use - unasked, unpinned, also in the privacy modes `offline` and
  `private`. The engine now only reads from disk and reports a missing model with the command to
  install it; `nox voice setup` downloads it, pinned to one commit of the model repository, only
  after a yes and never in `offline`/`private` (`tiny`, `base`, `small` have pins). Older caches
  keep working. `nox onboard` offers the model too (its own question, defaulting to yes when the
  microphone is on); the dashboard tile still covers the TTS files only.
- **Voice: a missing speech model no longer ends the voice worker.** It stays up and speaks; the
  voice health line says "cannot hear", why, and what to run. The same goes for a voice that
  cannot load ("cannot speak").
- **Voice: "Nox" - pause - request works in `continuous` mode.** After the name alone, the next
  sentence starting within 8 s is addressed to Nox, also without a wake-word model. Only the name or a known
  spelling opens this window, not a word that merely sounds close; mute, a closed capture gate
  and a kill end it.
- **Voice: virtual output devices count as unknown**, not as silent, so the echo threshold applies.
- **Voice: the worker steps back from a game.** It runs at normal priority instead of above
  normal, drops to below normal while a game is in the foreground (`voice.performance`), and
  `voice.performance.cpu_threads` caps the speech-recognition threads. Frame-rate effect not
  measured.
- **Voice: the sentence ends after 400 ms of silence** (`voice.vad.end_silence_ms`, was 600 ms),
  now that the detector does not flicker inside a sentence.
- **Voice: Nox takes its own voice for yours less often (echo protection, version 1).** Nox finds
  out what it plays on - Windows: the audio endpoint's form factor from the registry (read only),
  Linux: `pactl`, macOS: `system_profiler` (untested on real hardware), each backed by a guess from
  the device name. Over loudspeakers (or an output it cannot identify) it asks the barge-in gate for
  speech at -30 dBFS for 240 ms before an answer is cut off, and it drops transcripts that are made
  of its own recent words. The detector stays open, so the kill phrase and a stop phrase are heard
  also when said quietly. Headphones and stream-only output change nothing. `voice.echo` has `mode`
  (`auto`, `off`, `threshold`, `half_duplex`), `start_db`, `min_ms` and `tail_ms`. This is not echo
  cancellation (limits in the README); the voice health line says "headphones recommended" for
  loudspeakers.
- **Voice: a neural speech detector instead of a loudness threshold.** The capture loop decided
  "speech" by loudness alone, so music, a game or a television opened segments like a voice. The
  default is now Silero VAD (MIT, ONNX Runtime, about 0.1 ms per 32 ms block on one thread, budget
  40 ms) with hysteresis (start 0.5, end 0.35; `voice.vad` in the configuration). On synthetic
  test signals the energy detector called 97-100 % of the frames of music and game sound speech,
  Silero 0 %, and Silero still hears speech at -45 dBFS. The model is the copy inside
  `faster-whisper` (nothing is downloaded) and is only loaded when its SHA-256 is known; the
  energy detector stays as the fallback and takes over by itself - with a note on the voice health
  line - when the model or `onnxruntime` is missing, fails or misses the time budget. The `voice`
  extra now names `onnxruntime` itself. The worker heartbeat carries an optional note about the
  input side (`capture_hint`), shown with the voice health line without making it `limited`.
- **Voice: a long answer is one continuous stream.** While a sentence is heard, the sentences
  already waiting are synthesised ahead (`voice.tts.prefetch_sentences`, default 1, at most 2; a
  bounded buffer per sentence, `voice.tts.prefetch_buffer_s`; only while the system CPU load is
  under `voice.tts.prefetch_cpu_ceiling`, default 85 %, so a game keeps its frames). The output
  device keeps one stream open between sentences and plays silence in the gaps instead of opening
  and closing the device per sentence; the first and last 4 ms of a sentence are faded
  (`voice.tts.edge_fade_ms`) so the seam does not click. An interruption cancels the look-ahead on
  the spot (synthesis stopped, buffered audio dropped). A callout's missing clip is still spoken
  from its words, before the first chunk only. `TtsRequest.style` (optional emphasis and tempo per
  sentence) is carried to the engine unchanged; no engine reads it yet and there is no new voice.
- **Voice: the silence an engine leaves around a sentence is cut.** The default engine puts about
  0.5 s of silence in front of a sentence and 0.6 to 0.7 s behind it; played one after another that
  is more than a second of dead air per boundary. The first and last silence is removed at the
  output (`voice.tts.trim_silence`, threshold `voice.tts.silence_threshold_db`, default -50 dBFS;
  10 ms in front and 60 ms behind are kept, a pause inside the sentence is not touched). The turn
  latency is therefore the time to the first *sound*; a test with an output that knows when the
  first audible sample plays holds the two numbers together.
- **Voice: one rule for where a sentence ends.** The orchestrator cut answers at every full stop
  ("am 9. Mai", "z. B.", "Dr. Meier", "ca. 5" became several sentences, each with a pause and a
  falling voice). It now uses the splitter of the engines (`nox.voice.tts.sentences`): abbreviations,
  initials, dates and ordinals ("am 9. Mai", "am 22.11. um fünf"), list markers ("1.", "Schritt 2."),
  decimals and thousands, closing quotes. Text fed in pieces gives the same sentences as the whole
  text; a number followed by a full stop waits for the word after it.
- **Voice: numbers, dates, units and abbreviations are said in words** (`nox.voice.tts.normalize`,
  `voice.tts.normalize_text`, German with a small English table): dates, times, money, units,
  percent, decimals, ordinals where their ending is certain, "z. B." and the like; deterministic
  and local. When in doubt the text stays as it is (telephone and account numbers, codes, ratios,
  ranges, versions, "100%ig", plain four-digit numbers, dates without a year or a word such as
  "am"), and a full stop that ends a sentence is never removed. A request can opt out
  (`TtsRequest.normalize`). The text on screen and in events is unchanged.
- **Voice: the silence between sentences is measured.** `voice.latency` now returns
  `sentence_gap_ms` (P50/P95 over the last 100 gaps, for sentences that were already waiting),
  `sentence_gaps`, the budget (95th percentile under 120 ms) and whether it is met. The budget is
  judged on gaps of the last ten minutes whose sentence was meant to be prepared ahead: gaps behind
  a sentence that was deliberately not prepared (look-ahead off, or the machine busy with a game)
  are counted separately and never make health `limited`. The worker heartbeat carries the judged
  95th percentile, and the voice health line turns `limited` ("speech pauses between sentences")
  when it is over the budget for at least eight gaps. A test runs the pipeline on a virtual clock
  and holds it to the budget with the look-ahead, and shows what it costs without.
- **Voice: talking over Nox is decided in one place and needs real speech.** A detected segment
  must add up to `voice.barge_in_min_ms` (default 180 ms, at most 300) of speech at or above
  `voice.barge_in_min_db` (default -38 dBFS), counted from its onset; a short cough or a quiet noise
  no longer ends an answer. It is a loudness rule, not echo cancellation: a loud echo of Nox's own
  voice through loudspeakers can still pass. A rule that needs more (loudspeakers) hands a stricter
  threshold to the same gate (`barge_threshold`) instead of adding a delay of its own. Push-to-talk,
  the kill phrase and a stop phrase said on its own ("Stopp", "Nox, stop") never wait for it. Set
  `barge_in_min_ms: 0` for the old behaviour.
- **A test workshop for the stream code** (`tests/workshop/`, `tests/unit/workshop/`; test support
  only, nothing ships): a fake OBS that speaks obs-websocket v5 (hello, authentication with its
  close codes, subscriptions per event category, request statuses, output states with OBS's own
  `outputActive` values) with a small stateful OBS
  behind it (scenes, sources, filters, stream / record / replay-buffer outputs) and scripted
  failures (a refused request, an answer that never comes, a connection cut in the middle of a
  request, refused connections, a server that never says hello); a fake Twitch chat server with
  the login, `CAP`, `JOIN`, `ROOMSTATE`, `PING`, chat lines with the full tag set, user notices,
  `RECONNECT`, Twitch's send rules (20 per 30 s and one per second without a moderator role, an
  hour of being ignored after going over, no identical message within 30 s) and failures
  (refused login, refused or cut connections, a connection that goes quiet); two recordings of
  event shapes with invented content that can be replayed, and a check that keeps recordings
  free of real names, links, addresses and credentials. Over 150 new tests hold `nox.stream.obs_ws`,
  the OBS plugin, the Twitch chat client and the Twitch plugin to those fakes (login, wrong
  password, recovery, request matching, timeouts, cuts in the middle of a request, reconnects and
  the wait between attempts, notices, the plugin's send budget against Twitch's, health reasons),
  and the fakes themselves to the specifications with clients that share no code with Nox. No
  product behaviour changed. Guide: `tests/workshop/README.md`.
- **Release train** (`docs/RELEASES.md`): three stages - development `X.Y.Z.devN`, candidate
  `X.Y.ZrcN` (tag `vX.Y.Z-rcN`, GitHub pre-release), release `X.Y.Z` - a release every two weeks
  with a one-day code freeze, patches at any time, and no release waits for a feature. The version
  is written in one place (`src/nox/__init__.py`; `develop` is `0.6.0.dev0`); `uv.lock` no longer
  repeats it, so a new version number alone no longer looks like changed libraries to a node's
  code-only update. Versions are ordered the same by Nox, the Linux installer and the node
  launcher (a development build is older than every candidate and release of its number, and
  `rc10` is newer than `rc2`); a development version is never built into a manifest, signed or
  installed as a release. A node on a development build asks before it updates, and a plain
  `nox update` on a candidate waits for its release. `scripts/release_train.py` sets the version,
  checks a release tag and cuts this changelog.
- **Which build is running:** `nox --version`, `nox doctor`, `/health` and the dashboard's System
  page show the version and the short commit, stamped when a copy is made (`unknown` when it cannot
  be said; installed copies never run git). `nox --version` on its own, which ended in "Missing
  command" before, now answers.
- **A dry run of the release** (by hand, and on pull requests that touch the release machinery):
  builds and checks every release file and the manifest, signs and publishes nothing, and has no
  access to the signing key. A release now first refuses a tag that does not match the code or a
  candidate that is not marked as a pre-release.
- **Voice: the microphone is supervised and says when it is gone.** A capture loop that ends,
  fails or goes quiet while capture should be on is restarted with a growing delay (1, 2, 5, 10,
  then every 30 s, longer still for a microphone that keeps dropping out), the voice health line
  shows `limited` with the reason, and after three failures in a row the core says "Ich höre dich
  gerade nicht." once and "Ich höre dich wieder." once when audio is back - never on every retry,
  and only where unprompted speech is allowed (new event `voice.capture_notice`, decided by
  `SpeechPolicy`). A closed gate (muted, push-to-talk waiting, privacy off) is not a failure, and a
  restart never opens a device the gate keeps closed. A device that cannot be opened no longer
  breaks the push-to-talk request or the worker's start. Limit: PortAudio lists only the devices
  present when audio was initialised, so a headset plugged in later is reliably found at the next
  restart of the voice service.
- **Voice: turn latency is measured.** Every voice turn is timed from the end of the utterance to
  the first audio chunk (transcription, wait for the first sentence, synthesis); one `voice.turn_latency`
  log line per turn and a new request `voice.latency` with P50/P95 over the last 50 turns. Local
  only, milliseconds only. The worker heartbeat carries the microphone state (additive fields).
- **Nox-OS first boot without a screen** (`os/pi-gen/stage-nox/04-firstboot`, os/README.md):
  a provisioning file on the boot partition (`nox-provision.json`, versioned JSON schema in
  `os/provisioning/`: Wi-Fi, country, hostname, time zone, locale, the setup card's claim-code hash
  and hotspot password) is validated strictly, imported (Wi-Fi as a root 0600 NetworkManager
  keyfile) and overwritten and deleted, never logged. A **setup window** of at most 30 minutes after
  power-on (root's `/run/nox-os/setup-mode`, seconds since boot; only a power cycle reopens it)
  while the device has no owner. When Nox has no network - or the claim code can only be learnt
  there - a **setup hotspot** `Nox-Setup-XXXX` (WPA2, a per-device password: the card's or 16
  random characters per boot - 80 bits - shown on a screen as text and Wi-Fi QR code) with
  captive DNS and a **captive portal** (own unprivileged user, no JavaScript, strict CSP, CSRF token plus Origin,
  rate limits, German and English, accessible): claim code and home Wi-Fi only - nothing applies
  without the right claim code, and PIN and passphrase are set only on the claim page over TLS;
  the hotspot comes back with the reason if joining fails. **Claim:**
  while unclaimed the core serves only `/claim/` and `/api/claim` on the LAN and the firewall keeps
  the node port closed; the one-time claim code (card, or screen and portal) checked by the root
  helper (per-source backoff, 200 wrong codes per side - LAN, hotspot - and boot lock only
  that side; the portal's one-time ticket keeps the hotspot path open) makes the claiming browser the owner's first device, sets PIN and passphrase, ends setup
  mode and opens the node port. New read-only request `noxos.claim.status` (for the onboarding wizard to come).
  A `nox-reclaim` marker on the boot partition forgets the owner at the next boot (all pairings
  and tokens revoked, the PIN cleared; other data stays). `systemd-firstboot.service` is masked (it failed on headless first boots). The QEMU smoke boots
  twice (provisioned with portal and claim; fresh with the window expiring).

### Fixed
- **Voice: the request after "Nox" keeps its capital letters and punctuation.** "Nox, merk dir:
  Treffen mit Anna am 3. Mai um 18:30 Uhr." reached the memory and the language model as "merk dir
  treffen mit anna am 3 mai um 18 30 uhr", "3,5" as "3 5". The request is now cut from the
  original transcript (the comment said so, a test fixed the opposite).
- **Voice: a steady background no longer holds a segment open for ever.** The energy detector
  (the fallback) only learned its noise floor from non-speech frames, so music or a fan counted as
  speech without end; after 5 s without a pause the floor now creeps up to it.
- **Docs: the wake word.** `USER_GUIDE.md` promised the wake word "Nox"; there is no trained model
  yet, so hands-free listening transcribes everything and looks for "Nox" in the text. Said so.

### Changed
- **The device side of the node code is cut along its responsibilities** (`nox.node.device`): the seven
  modules above the size rule in `docs/CODE_STANDARDS.md` (`safe_fs`, `agent`, `cli`, `voice`,
  `world`, `hands`, `update`) are now packages of modules of 100 to 570 lines, each saying what it
  owns (`docs/ARCHITECTURE-NODES.md`, module map). Code moved unchanged: behaviour, the wire
  protocol and the files on a device are the same, and the two imports the layer contract still
  ignores now name the module that holds them (`device.hands.args`, `device.voice.engines`).
- **The dashboard is rebuilt around four areas**: Heute, Nox (Gespräch, Ansichten,
  Clips, Verlauf), Geräte & Fähigkeiten, Einstellungen (eight pages instead of one form). Every page
  has the same header - what Nox is doing and its Modus, "n warten auf dich", the privacy level and
  **Stopp**, which now acts at once (Ctrl+Alt+Pause too) and is undone with "Fortsetzen" under the
  core's resume rules (PIN after a security-path stop; a paired device can stop but not resume). The
  old two-click Not-Aus with its optional "Grund" field is gone: every dashboard stop is recorded
  with the fixed reason `dashboard stop`. Stopp is also inside every sheet, menu and the first run,
  so it is never behind one. Mode and security profile are one **Modus** control; `mode.set`
  switches both. "Sag Nox, was er tun soll" at the bottom of every page opens a command palette
  (Ctrl+K): lights and scenes, the home command layer, Abläufe, every page and setting, "Nox
  fragen". One permission component in three places (inline on Heute and in the conversation, a
  sheet elsewhere) asks in plain words with the risk as a word and the time left. A first-run flow
  (name, privacy, voice) and empty states that say how to fill them. New design tokens (light and
  dark, WCAG 2.2 AA), phone-first layout with a bottom bar, areas loaded on demand; the start bundle
  fell from 118 KB to about 107 KB gzip including the dictionary (budget enforced in CI by `npm run
  size`). Old tab names (Status, Board, Presets, Remote, Audit) redirect to their new place.
- **Supertonic 3 is now the default voice** (`voice.tts.engine: supertonic`, voice `F3`, new
  `voice.tts.steps: 5`, editable 1-32). Its model files (~400 MB, OpenRAIL-M) are downloaded only
  after the user agrees: a new "Voice" tile in the dashboard's settings (missing files, size,
  license, download with a progress bar; the core runs `python -m nox.worker --download-supertonic
  --progress-json` and refuses before starting it in the privacy modes `offline`/`private`), an
  optional step in `nox onboard`, and `nox voice setup`. Until the files are there, Nox speaks with
  Piper and reports the voice as `limited`. The installer bundles the `voice-supertonic` extra.
- **One access policy for the two locks** (`nox.security.access`; no change in behavior): who may
  approve or change something while Nox's own hands are on the machine - synthetic input here
  (computer use) or a session on a paired PC - used to be spread over the request dispatcher, the
  permission-prompt handler, the node routes and the pairing helpers, with two single slots
  (`input_lock`, `node_guard`) that a third lock would have overwritten. It is now one
  `AccessPolicy` with a list of conditions (`InputLock`, `NodeSessionCondition`), a `ClientContext`
  built once per connection, and verdicts (`Allow`, `Refuse`, `NeedsPin`) that each surface turns
  into its own answer; the words of every refusal live next to it. Both locks use the same
  definition of "calm": unmuting the microphone counts as a change under either (the local lock
  had already been aligned with the node lock; it is now one function and pinned by a table of
  every client in every state). Wire format, PIN rules and approval behavior are unchanged.
- **The node code is split by where it runs** (`nox.node.wire`, `nox.node.device`,
  `nox.node.hub`): what both sides agree on (protocol, receipts, the manifest vocabulary, names,
  the argument models of tools both validate, the speech and path rules) sits in `wire`, what runs
  on a device in `device`, what runs on the core in `hub`. The two never import each other, a
  device does not import the core's runtime, and `lint-imports` (a new step of the Python CI job)
  fails the build when one does. A few helpers moved to `wire` so the core no longer loads a
  device's voice pipeline, and imports that only worked around a cycle are ordinary imports
  again. No behavior, wire format or file format changes; the old module paths are gone (this
  code has not shipped), and the module map in `docs/ARCHITECTURE-NODES.md` shows the new ones.
  The core now loads the imports its node code used to defer until first use at start-up; a device's
  import footprint is unchanged (the voice satellite loads 387 modules instead of 378).
- **The core's side of `nox node` hangs onto the core through named extension points** instead
  of overwriting attributes. New, additive core API: `Orchestrator.add_fact_source`,
  `ToolRegistry.add_availability_probe` / `availability`, `DefaultPermissionEngine.add_satellite_label`,
  `TokenStore.add_node_overlay_check`, and `nox.core.hooks.NamedHooks` behind them (registration
  order is call order, a name registers once, a second registration raises). The single slots
  `engine.satellite_label`, `tokens.node_overlay_allowed` and `core.node_probe` are gone; an
  extension that set one of them registers with the matching `add_*` method instead.
  `nox.node.hub.install` is now a package with typed ports for what it reads from the core, and
  installing it twice or on a core that lacks a part it needs fails with a clear message. No
  behavior, wire format, configuration or file format changes.
- **The documentation says what is true** (no code change): the user guide and getting started
  describe the installer as it is (per user under `%LOCALAPPDATA%`, no update channels, unsigned,
  not yet on a clean machine) and add notes on SmartScreen and antivirus, the Windows microphone
  switch and what Nox does without a model; the README has a platform table, current status rows
  and a languages section (the docs are English, three guides also exist in German, English is
  authoritative); the privacy statement says the database and vault are not encrypted at rest,
  where data lives and how to delete it; the Rocket League text no longer claims game-audio
  capture; the v1.0 release checklist and the review package carry status and evidence for every
  item and list what is still missing (signing key, Authenticode, SBOM, dependency scan); the
  install commands that point at release downloads say that no release carries them yet; secrets
  are described as the OS keyring or, on a Linux server without one, an owner-only file.

### Data safety
- A broken `user.yaml` no longer switches watching, sensors, the day overview, proactive
  remarks or automatic stream sessions back on, keeps chat and transcript retention at 0, and
  does not undo a stricter profile; a file that is not UTF-8 no longer stops the start.
- **Changed behaviour: `privacy.retention.raw_transcripts_days: 0` now keeps no conversation text**
  (it used to mean no expiry). The text of a turn is not written at all; Nox follows the
  conversation in memory until it stops. **To keep everything, set it to `null`** ("forever" in the
  dashboard's privacy settings). Nothing stored before is removed by this - not turns without an
  expiry, and not turns whose earlier days run out: with `0`, the hourly cleanup leaves every stored
  turn alone until you decide. Nox says once what changed, the health page counts the older turns,
  and only `nox transcripts forget-older` (asks first) removes them - every stored turn. It
  refuses while `0` is only the fallback for a broken or invalid settings file.
- **The database is backed up.** A verified copy before every schema migration and once a day,
  rotated (`backup:` - 7 copies, older ones than 14 days removed, the newest kept), with deleted rows
  removed from each copy.
  Copies and the files of a damaged database are kept owner-only - on Windows through their access
  list - and no copy passes through the system's temporary folder. An update applies all its
  database changes or none. When the backup before an update cannot be made, Nox does not start
  and says why in one sentence (for example: not enough space).
- **A secret file is written protected or not at all.** Tokens, keys and the MCP configuration are
  written to a new file (a link or an existing file at the path is not reused), restricted to your
  account while still empty, and removed again without content if that fails. A user or folder
  name with an umlaut no longer breaks the Windows permission step.
  New: `nox backup`, `nox backup list|status|restore|acknowledge|purge` and `nox restore`.
- **A damaged database no longer disappears behind an empty one.** It is set aside (never deleted),
  the newest good backup takes its place and you are told; without one Nox starts in safe mode. An
  empty file (which SQLite calls healthy) and a database that is gone although backups exist count
  too, and a database that merely cannot be read now is left alone. A restore revokes device
  pairings, node certificates, recording consents and remembered grants.
- **One wrong line in `user.yaml` no longer discards the whole file.** Unknown keys are ignored (and
  kept), invalid values fall back one by one, settings that protect you fall back to their strictest
  value (a file that cannot be read makes all of them strict), and the health page names them.
  Nox keeps a copy of `user.yaml` before changing it, and the configuration has migration steps.

### Added
- **Twitch chat, every interaction (Stream Bot):** `!befehle` (English `!commands`) lists all chat
  commands from one table, so the list cannot drift from what the bot answers; `!streamplan`
  (`!schedule`) answers `stream.twitch.schedule_text` - or says honestly that none is set; info
  commands answer at most once per 20 s for everyone, so a busy chat cannot turn the bot into a
  spammer. **Funken can now be earned by taking part:** chatting, cheered bits, subscriptions,
  gifted subs and raids request Funken at the configured `stream.funken.earn_per_*` rates (before,
  only an `!rps` win paid out; the configured rates were never used). The core still decides:
  cooldown, daily cap, "only while the stream is live". Other bots (`stream.twitch.ignored_chatters`,
  Nightbot, StreamElements, Moobot, ... by default) are never answered, paid or able to trigger a
  command, so two bots cannot answer each other's `!` lines.
- **Twitch connection heals itself:** a connection that went silent without Twitch closing it
  (sleep, Wi-Fi drop) is replaced after six minutes instead of listening to nothing for ever;
  Twitch's `RECONNECT` and a malformed login token (`Improperly formatted auth`) are handled.
- **The Twitch chat stays up in `rocket_league` mode** (profile, OBS and Twitch plugin): the
  profile's one exception to "no egress" is `irc.chat.twitch.tv:6697` plus the local OBS
  websocket, so the bot keeps answering while a game is in the foreground.
- **Nodes: Nox's hands on your other computers** (guide docs/NODES.md and
  docs/NODES.de.md, threat model and accepted limits in docs/SECURITY.md). Another PC, laptop or
  Pi in the home pairs as a `nox node` and lets Nox act there - only within what that device
  allows, enforced on the device even against a core patched to allow everything. The parts,
  each detailed below: pairing with a one-time code and a link or QR code that pins the
  installation's authority, mutual TLS on the node port 47844; `nox node` with its own gate,
  allow-list and audit trail; routing with an optional `device` and device-bound grants;
  signed core receipts, high risk confirmed in a dialog on the device, the kill switch on
  every node in under a second; files in confirmed folders and commands in the device's own
  sandbox; screen, camera, browser, windows, mouse and keyboard and music, with the game
  lock and the self-approval lock; installers, logon task and signed self-update; the
  Devices page for computers; voice, OBS and pet-overlay satellites. Installing programs
  on nodes (`package.*`) is not available yet: it waits for a decision between a
  privileged helper service and a sandbox profile.
- **Quality pass for nodes:** docs, threat model, benchmark tasks for nodes, fixes (see PR).
- **Satellites on nodes: voice, OBS and the pet overlay** (docs/NODES.md). A node with
  `voice` allowed (and switched on for it in the Devices page - two keys, stored per node,
  migration 0018) listens and speaks there: push-to-talk (`Ctrl+Alt+Space`, `nox node voice
  talk`) or the wake word, speech recognition on the device (`tiny` on a Pi), only text to the
  core (`nox/voice/heard`), the answer back as text and spoken there (Supertonic 3, Piper as
  fallback); the core's privacy gates the microphone (`nox/voice/gate`), a local mute switch
  only the device lifts, the tray shows "Nox hört zu", "Nox, Notaus" stops the node; `voice.say`
  speaks on a device on purpose. `obs.request` is routed to the PC where OBS runs (`obs`), with the
  password in that device's keyring, the core-local request rules decided again there, and the
  panic button reaching it (`nox/obs/panic`, latched until `nox node obs resume`). The pet
  overlay works on that PC through the node's loopback relay (`nox node overlay`): no credential
  in the URL, a read-only one per node rotated on every connection, an offline label, a pet that
  follows that node's speech (`?device=`). The OBS WebSocket client moved to
  `nox.stream.obs_ws` (the plugin re-exports it).
- **Screen, camera, browser, windows, mouse and keyboard, and music on nodes**
  (docs/NODES.md). `screen.capture`, `camera.snapshot`, `browser.*`, `desktop.*`, `computer.*`
  and the new `media.control` run on a paired PC through the same gate, receipts, budget and
  audit as every node tool; all off on the device by default except music, and narrowable in the
  dashboard. A picture is asked for on the device every time, announced there by a notification
  first (no notification, no picture), held in memory for the call only and stored on Nox, where
  this core's privacy decides. Mouse and keyboard are Windows only, asked for per session on the
  device, and refused by the node itself while a game or an anti-cheat service runs or a game is
  in front; the dashboard shows "Nox steuert gerade Maus und Tastatur auf <Gerät>" with a Stopp.
  `media.control` plays, pauses, skips and sets the volume (SMTC/Core Audio on Windows, MPRIS and
  PipeWire/PulseAudio on Linux).
- **Hands on nodes: files and commands** (docs/NODES.md). `file.list`, `file.read`,
  `file.write` and `shell.run` run on a paired PC after the node's gate, the device's
  confirmation and the core's receipt. Files open only inside folders confirmed on the device
  (`nox node allow files --folder`, none by default), decided on the opened handle: no links
  elsewhere, `..`, `~`, short names, UNC or device paths, never the node's folder, key stores or
  browser profiles. Writes are text only, in two tiers (plain text medium; JSON and YAML high,
  whole file, plain parse), never into a repository, a note app's workspace, a hidden or
  configuration file, and never a note with content a note app could run. `shell.run` runs only
  in the device's AppContainer or bubblewrap sandbox with strong guarantees - no sandbox, no
  command. One renderer shows the core's permission target and the device's dialog in full (over
  1000 characters is refused, never cut). `package.*` stays on the core. The five Pi benchmark
  tasks run against a simulated headless Pi node.
- **Devices page for computers.** Devices & skills › Devices › Computers and servers
  lists every node with its state (connected, offline since, update needed), what Nox may do
  there and what it is the default device for. A sheet per node: one switch per group that only
  narrows (`node.narrow`; switching a group back on needs the PIN when one is set and never goes
  past what the device allows, `enable_on_device`), the default device per tool family
  (`node.defaults.set`), "Recently done here" and removal. "Add a PC or laptop": system picker, a
  one-time code as link, command and QR code with the authority's fingerprint, and a live status
  until the node connects. German and English copy with parity, axe-checked.
- **Nodes install, start and update themselves** (docs/NODES.md). The Windows installer
  has a node mode ("Mit einem Nox im Heimnetz verbinden (nur dieses Gerät)", `/MODE=node`): no
  dashboards, a per-user logon task "Nox Node" (least privilege, never a service, never elevated),
  its own notification ID `Nox.Node`, optional pairing during setup. `install-linux.sh --node`
  sets up a desktop node as the user with a systemd user unit, `--node --headless` a hardened
  system unit for a system user `nox-node`; both idempotent with `--uninstall`.
  `scripts/install-macos.sh --node` is a LaunchAgent beta. A node updates itself only from the
  signed release (`nox-app-<tag>.zip`, new release asset): signature against the trusted keys
  (none configured: no update), no downgrade, size and SHA-256 from the signed manifest, safe
  unpacking, matching libraries, a trial start, an atomic switch and an automatic rollback of a
  version that does not start (`installer/start_node.pyw`); patches by themselves, minor and major
  only after `nox node update` on the device. The node certificate renews itself over the
  connection from day 20 (`nox/renew`, same key only, once per connection). A tray icon with
  "Not-Aus hier" and `Ctrl+Alt+Shift+K` where PySide6 and pynput are installed.
- **Nodes, part 4 (the node's gate and stopping):** every call with a side effect carries the
  core's Ed25519 receipt (bound to call, tool, arguments, risk, deadline <= 60 s; replays and
  altered calls are refused); the node keeps its own risk ceiling and budget (60 actions, 5
  high-risk per hour); high risk is confirmed in a dialog on the device itself (all details,
  60 s, default no), delegated by the core only to a node that can ask; nodes without a screen
  refuse it unless trusted locally. Stopping: the kill switch reaches every node in under a
  second (p99, 5 nodes), running calls are aborted, `nox/resume` lifts it; a dead-man rule aborts
  a side effect when the core goes silent for 3 s; `nox node stop` / `nox node resume` on the
  device. Sessions end with their certificate.
- **Nodes, part 3 (routing):** `system.info` and `notify.show` take an optional `device`
  ("core" or a device's name); without it Nox uses `devices.defaults` (`core`, `origin`, a name),
  then the only device that can, and never guesses a side effect onto a device. Offline devices
  answer honestly and are never substituted, nothing is queued. Permission targets, the audit and
  remembered grants are bound to the device. Node results are checked and bounded and taint the
  conversation. Each turn names the devices ("Geräte: ..."). `node.link` ties a node to the
  browser device on the same PC.
- **Nodes, part 2 (the node):** `nox node pair <link>` pins the core's authority from the link
  before it sends the code, generates the key on the device (encrypted with a passphrase in the
  OS keyring where there is one) and stores the 30-day certificate; `nox node run` keeps the
  connection (TLS 1.3, only the pinned authority, reconnect 1 s to 60 s, ping every second);
  `nox node status`, `nox node log` (the device's own hash-chained audit trail), `nox node allow`
  / `deny` (the only way to widen what Nox may do there; the core can only narrow). Tools
  `system.info` and `notify.show`. The node's own gate refuses hard prohibitions, disabled groups,
  unknown tools, invalid arguments and - until part 4 brought the device's own dialog - anything
  above low risk, whatever the core sent. On the
  core: `nox pair --node`, `nox unpair --node`. Guide: `docs/NODES.md`.
- **Nodes, part 1 (core side):** another PC in the home can be paired as a `nox node`. A trusted
  session creates a code and a `nox-node://pair?...` link that pins the installation's authority;
  the node redeems it at `POST /api/node/pair` for a 30-day client certificate (EKU clientAuth,
  P-256, key generated on the node). Nodes connect to a separate listener
  (`ipc.lan.node_port: 47844`, TLS 1.3, client certificate required, serial denylist, no browser
  Origin) and speak JSON-RPC (the core is an MCP client of the node over the new
  `WebSocketTransport`). Role `node` may send only a fixed method list; `node.pair.start`,
  `node.list` and `node.unpair` (closes the connection at once). Migration `0017_nodes`.
- **Signed releases** (docs/RELEASES.md). Every release gets `release-manifest.json` (version, tag,
  source commit, each file with size and SHA-256) and an Ed25519 signature made in the release
  workflow's protected `release-signing` environment from the secret `NOX_RELEASE_SIGNING_KEY`
  (`scripts/sign_release.py`: self-contained, run as `python -I -S` with only hash-pinned
  `cryptography` importable, key on stdin only; workflow actions pinned to SHAs). Once a release
  key is in the trust list (`src/nox/release/trusted_keys.py`, mirrored in
  `scripts/install-linux.sh`), the Linux installer and `nox update` refuse a release whose manifest
  is missing, badly signed, signed by an untrusted or expired key, for another tag or commit, or
  older than the newest release already accepted (`--allow-downgrade` for a deliberate step back);
  the dashboard package must match the signed manifest. `nox release verify|keys|describe-key`
  check a manifest by hand and help the owner add a key; rotation works through several trusted
  keys with expiry dates. The trust list is empty until the owner creates the key: until then
  everything says "not configured", checksums are checked as before, and the release workflow
  fails the run with "Release not signed" instead of publishing an unsigned manifest.
- **Windows: the sandbox keeps off this computer's local services and the LAN.** Where Windows
  does not enforce AppContainer loopback isolation, the installer now adds Windows Filtering
  Platform rules for Nox's sandbox containers (one optional step, ticked by default, one UAC
  prompt; uninstall removes them): loopback, private, link-local and CGNAT destinations are blocked
  except the in-container egress forwarder's own ports. The loopback probe still decides: once it
  observes the container being refused, the AppContainer counts as strong and shell commands run
  without `hands.accept_weak_sandbox`. Workloads other than shell commands now use a fixed pool of
  128 containers (`Nox.Sandbox.w000`...), assigned once per workload class, so the rules can name
  every container SID up front. `nox sandbox firewall show|install|remove`.
- **Nox discloses its AI voice on stream** (`stream.ai_voice_disclosure`, on by default): one line
  in the Twitch chat per stream session, through the permission-checked `twitch.chat.send`, and a
  small, semi-transparent "KI-Stimme" label on the OBS overlay (`system.ai_voice_label`; not on
  the desktop pet). The default chat line follows Nox's language and name.
- **Nox has its own browser, and eyes.** `browser.open/read/screenshot` and, after a
  confirmation remembered per action and site, `browser.click/type/submit` drive a headless
  Chromium with its own profile - never your browser - that reaches public pages only: every
  connection goes through Nox's authenticated egress proxy, which refuses loopback, the LAN, cloud
  metadata and Home Assistant, redirects and subresources included. `screen.capture` and
  `camera.snapshot` ask first, follow the privacy modes, zones and capture switches, and keep the
  picture on the machine; `vision.describe` uses a local vision model when one is installed and
  says plainly when an image went to Claude (never a camera picture, a screen capture only in
  FULL). Optional extras `browser` and `senses`.
- **Long-running sandboxed processes** (`Sandbox.start`) for MCP stdio servers: the same
  confinement as a one-off run, with pipes, stop/kill, kill-on-close and restart hooks.
- **Nox calls its tools natively and answers faster.** Claude Code runs as one warm process per
  core and reaches Nox's tools over MCP (`nox.mcp`, IPC role `mcp`); local models use Ollama's
  native `tools` field, with the old text protocol only as a fallback. The three-round limit is
  gone: a turn may use up to 20 tool calls in 180 seconds, enforced in Nox, not in the prompt.
  Every call still goes through the permission engine and the audit; the kill switch ends the
  Claude Code process tree in under a second. The first sentence is spoken while the rest is
  written (a long opening sentence from its first clause), and a tool loop that keeps the user
  waiting gets one short "Moment, ich schau nach." Answers are shorter, German first, and use
  tools instead of guessing; turns routed to the reasoning chain use a stronger model.
- **Nox uses other people's MCP servers.** Add one under Fähigkeiten or in `mcp.servers`; its
  tools appear as `mcp.<server>.<tool>` and ask before they run. `npx`/`uvx` servers must pin an
  exact version, the first start of each command is approved in the dashboard, secrets are only
  references into the secret store, and descriptions and results travel as untrusted data.
- **Nox teaches itself what it cannot do yet** (`skill.learn`): it builds a small plugin with
  Claude Code (file tools only, no shell), the core checks it and runs its tests in the sandbox,
  and one click under Fähigkeiten switches it on - no restart, never in Nox's own source tree. A
  skill's worker runs only inside the sandbox (no hub token, no access to Nox's data or the
  keyring, only its declared hosts); without a strong sandbox nothing is learned or switched on.
  Its own tests are shown as what they are: written by the skill, no security proof.
- **Watchers - "sag mir, wenn ...":** one read-only tool (risk read and no side effects, or
  `web.fetch` / `web.search` with the address shown when it is confirmed), a condition and an
  interval of at least five minutes; a finding is reported once, and a watcher survives restarts. Nox asks for a
  missing train, station or price instead of guessing.
- **Computer use** (off by default, needs the PIN to switch on): mouse and key combinations in a
  session confirmed once, ended by the kill switch or Ctrl+Alt+Shift+K, and refused while a game
  runs or is in front. It never touches Nox's own windows, and while it runs Nox accepts no
  "allow" and no privileged dashboard action - stop it with the hotkey, then answer.
- **`nox ai setup`**: picks a local model for this machine's RAM/VRAM, downloads it with progress
  and only keeps it if it can answer and call a tool; recommends none on a small Raspberry Pi.
- **Capability benchmark** (`evals/`, `nox eval kann-alles`): 50 everyday tasks in a simulated
  world, an answer-quality set and a latency probe, with a report per run.
- `file.move` can create a missing destination folder when asked (`create_folders`).
- **Nox controls OBS.** `obs.request` sends any obs-websocket request; the core classifies each
  call by request type and fields - reads run, changes are confirmed (a "remember" covers that one
  type), deleting, going live, recording and anything that could put a private microphone or
  screen on air is asked every time, stopping the stream and reading the stream key stay hard
  prohibitions, the privacy scene cannot be touched. Answers are redacted before the model sees
  them. Plus `obs.screenshot` (local file only).
- **A stream overlay that survives restarts**: a persistent, read-only overlay credential and
  "Set up OBS overlay" (dashboard, tray) that creates the browser source after one confirmation.
- **Nox's own OBS audio track** in one step (VB-Audio Virtual Cable), and the voice output
  devices as pick lists in Settings, switched live.
- **The stream session starts by itself** when OBS or the Twitch channel goes live, so chat is
  answered without saying "lass uns streamen" first.
- Twitch and OBS login health: an expired Twitch login starts the device-code login and shows the
  code; a rejected OBS password is reported once.
- **A more natural German voice, as an option: Supertonic 3** (`voice.tts.engine: supertonic`,
  optional extra `voice-supertonic`). Ten preset voices (`F1`–`F5`, `M1`–`M5`, default `F3`), 31
  languages, runs on the CPU (~0.4-0.6 s per short sentence with 4 threads, well below real time),
  so the GPU stays free for games and streaming. Same `TtsEngine` contract as Piper and Kokoro -
  sentence-wise streaming, prepared clips - plus `render(sentence)` for a pipeline that streams
  sentence by sentence. The model files are fetched only on request
  (`python -m nox.worker --download-supertonic` / `nox voice download-supertonic`, ~400 MB), pinned
  to one upstream revision and checked against SHA-256. Licensing: the package is MIT and pulls no
  phonemizer (no GPL), but the **weights are OpenRAIL-M with use-based restrictions** - see
  `NOTICE`. Piper stays the default.
- If the configured TTS engine (Supertonic or Kokoro) cannot load, the voice worker now speaks with
  Piper instead of failing, and reports the voice as `limited` with the reason.
- **Nox runs as a server on a Raspberry Pi or any Linux machine.** One command installs it as a
  hardened systemd service (`scripts/install-linux.sh`, `docs/RASPBERRY_PI.md`): its own system
  user, the program read-only in `/opt/nox`, everything it keeps in `/var/lib/nox`, Python 3.13
  through uv from prebuilt packages only, and the prebuilt dashboard from the release, checked
  against its SHA-256, so the Pi needs no Node.js and compiles nothing. Every version is a
  complete folder of its own (`/opt/nox/releases/<commit>`, `/opt/nox/current` the running one):
  an update builds the new one while the old keeps running, snapshots `/var/lib/nox`, switches and
  starts - and if the new version does not answer, it switches back and restores the data by
  itself. `nox rollback` does the same on request - exactly one step, so the same old data can
  never be put back twice - and `nox snapshots` / `nox restore` put data back without ever writing
  over the current folder (a corrupt snapshot is refused before anything moves; only snapshots Nox
  made itself are accepted). `nox update` runs the installer of the version it installs, taken from
  that version's git tree; an installation from a branch stays on it; only real releases count as
  "newest", one installer runs at a time, and bytecode is compiled at install time so a Pi does
  not recompile on every start. `nox doctor` ends with one line on whether a newer release exists.
  A short `nox` command acts on the service's data (`nox doctor`, `nox onboard`, `nox update`,
  `nox claude-login`). The installer is attached to
  every release with its SHA-256, and CI runs it for real on x86-64 and ARM64: install, update,
  rollback, a deliberately broken version that must roll itself back, and UI bundles with a
  symlink, a `..` path or an extra file that must be refused. Guide in English and German
  (`docs/RASPBERRY_PI.md`, `docs/RASPBERRY_PI.de.md`).
- **Nox on every device in the home.** Phones, tablets and other PCs open the dashboard over
  HTTPS once they are paired (`docs/NETWORK_ACCESS.md`, `ipc.lan.enabled`; on by default on a
  Raspberry Pi). Pairing is one QR code and a five-minute, single-use code - from the dashboard's
  new **Devices** tab or `nox pair` on a server without a screen. Nox issues its own certificate
  authority, technically limited to the home network (name constraints), so installing it once
  removes the browser warning for good and lets the dashboard go on the home screen as an app.
  Every permission question appears on every dashboard at once and the first answer counts; a
  paired device answers for that one time only, and the audit trail names the device. A paired
  device does everything day to day - talk, the day, the house, the kill switch - but not change
  how Nox is set up. Allowing something risky, approving a plan, pairing or removing another
  device takes the security PIN on a paired device, and three wrong PINs remove that device
  before the PIN itself could lock its owner out. Removing a device ends its sessions at once -
  from the dashboard, or on a server without a screen with `nox devices` and `nox unpair <name>`.
  The session token, the pet and the local HTTP API never reach the network; a network connection
  can only ever be a paired device, only private networks are answered, and the listener checks
  Host and Origin against DNS rebinding and foreign pages. A click test drives a PC, a phone and a
  tablet through pairing, confirmations and removal in a real browser and records it on video.
- **One folder per machine.** `nox_home()` is `%APPDATA%/Nox` on Windows and
  `~/.local/share/Nox` on Linux (`~/Library/Application Support/Nox` on macOS, path logic only -
  macOS is not supported yet), and `NOX_HOME` moves it (the Pi service uses `/var/lib/nox`). The
  shipped defaults follow it, and a Windows `user.yaml` with `${APPDATA}` lands in the same folder
  on Linux. `nox where` prints where the settings, data and secrets are.
- **Secrets without a desktop.** Where no OS keyring works - a Pi without a desktop session - Nox
  keeps credentials in an owner-only `secrets.json` instead of failing every save, locked across
  processes and refused when it is a link, foreign or readable by others. The choice is remembered:
  a keyring that disappears later is reported (health check `secrets`, `nox where`, `nox doctor`)
  and PIN-gated changes are refused, instead of starting over with an empty file; Windows and macOS
  never fall back to the file on their own. `security.secret_store` forces either.
- **CI on Linux, x86-64 and ARM64**, next to Windows: the core's unit and integration tests run on
  the Pi's architecture on every pull request.
- **Nox-OS image build** (`os/`, `.github/workflows/os-image.yml`): a flashable Raspberry Pi
  OS Lite (64-bit) image with Nox preinstalled, built with a pinned pi-gen on a native arm64 runner.
  Nox comes from `install-linux.sh --image` (same layout and signed-release check as a Pi install;
  enabled, not started, refused on a running system). The image is checked read-only (no password,
  key, SSH, Wi-Fi or Nox data baked in; SSH masked; host keys and machine id made at first boot)
  and boot-tested headless in QEMU until Nox answers; xz, SHA-256, a Raspberry Pi Imager entry and
  a licence/source manifest. For a release a second signed manifest, `nox-os-manifest.json`
  (`"kind": "os-image"`; every verifier now names the manifest kind it expects, `nox release verify
  --kind`), and without the release key nothing is attached at all. While `install-linux.sh` trusts
  no release key, the Nox inside the image is pinned by tag/commit and its dashboard by SHA-256, not
  by a signature. The first-boot setup without a screen follows, so the image is for testing
  until then.

- **Nox-OS hardening** (`os/pi-gen/stage-nox/03-hardening`, os/README.md): nftables with
  inbound default deny (IPv4/IPv6), Nox's dashboard and node ports generated from its own settings
  at boot and on every settings change, only while network access is on, from private networks
  only and rate-limited per address; fails closed; SSH from the device itself always dropped. SSH
  stays off and masked; **Einstellungen › System › Fernwartung (SSH)** - with the security PIN
  **and a maintenance passphrase** that only the root helper checks (scrypt, root 0600, lockout;
  set during setup, changed with the old one) - stores public keys
  (ed25519/ECDSA) with the root helper - root-owned, shown by fingerprint - and switches remote
  maintenance on for the fingerprints the owner confirmed and a time (15 min-4 h), both with the
  security PIN (always, from every client; audited): sshd with its own key-only configuration for
  `nox-admin` from private networks, sudo for that session, then everything - open sessions
  included - ends by itself (`noxos.ssh.*`, through a socket-activated
  root helper reachable only by a group `nox.service` alone carries, answering only its main
  process - checked by pidfd, cgroup and start time - with a fixed set of requests). SD-card
  wear profile: journal in RAM, `/` with `noatime,commit=60`, `/tmp` and `/var/tmp` as tmpfs,
  zram instead of a swap file, SQLite `wal_autocheckpoint` raised and `PRAGMA optimize` on close.
  Kernel/network sysctl hardening, Bluetooth/triggerhappy/ModemManager masked, a console status
  screen on tty1 (versions, addresses, dashboard URL, pairing, health, SSH; no secrets, no login).
  `check-image.sh` and the QEMU boot test check all of it, including an SSH on/off round trip.

### Fixed

- **A confirmation says what will happen.** It shows the whole command, address and arguments
  instead of a fingerprint or only a tool name, with invisible characters written out and secrets
  hidden. In doubt a question hides nothing: in a command or free text only tokens in their issuer's
  exact shape (header values and URL secrets there are shown), plus structured fields named like a
  secret; logs mask more strictly. A call with something hidden says so and cannot be remembered.
  Folded text has to be opened before it can be allowed, and a call too long to show can only be
  denied (the core refuses an "allow"). The desktop shell no longer answers a later question from
  its own memory. Stopp pressed while the call is being recorded keeps it from running. Typed text
  is hidden only for a field that really takes a password, code or card number. A browser action is
  refused when the page changed while the question waited.
- **A security PIN can be set on Windows and Linux.** `nox pin set` and `nox pin remove`; until now
  only claiming a Nox-OS box could set one.
- A failed audit write is shown in health, and actions of medium risk or higher do not run without
  a record. The log filter also hides Twitch tokens, short bearer tokens, `?token=` in addresses,
  user names in paths, IBANs and `x-api-key`/`cookie`/`private_key`/`jwt` values.
- A new security PIN needs at least 6 characters; shorter PINs set earlier keep working.
- **A slow audit-chain check no longer stops Nox.** The check every 30 seconds held the
  database lock for the whole walk, and a walk that took longer than 30 seconds counted as a
  broken chain, which engages the kill switch. The walk now reads in blocks and runs across
  health rounds. While no result is available, or the running walk is older than 30 seconds, the
  check says `limited` (not verified) instead of intact. A broken chain, a failing verifier and a
  walk that does not end within five minutes still engage the kill switch. The boot checkpoint
  covers only rows that were actually verified.
- **A boot that fails half way is cleaned up.** `stop()` did nothing until the start had
  finished, so the database, the hub's port and the session token were left behind.
- **The local model leaves graphics memory to your games.** Every health check refreshed the
  Ollama keep-alive, so the model never left VRAM. It is now preloaded once; afterwards only real
  requests keep it loaded. While a game from `sensors.game.process_names` runs, nothing is
  preloaded, requests run on the CPU and the loaded chat model is unloaded.
- **Expired text is now really deleted.** Conversation turns and Twitch chat text past their
  retention window (7 days by default) are removed when Nox starts and every hour; until now
  nothing called the cleanup. `privacy.retention.raw_transcripts_days: 0` keeps no turn and
  `null` keeps all of them (see "Data safety").
- **A late barge-in report cannot cancel the next turn.** `tts.interrupted` is matched to the turn
  by the sentence it names (the utterance id starts with the turn's request id); an interruption of
  an earlier turn's sentence, of a notice or of nothing is ignored, and a cancellation decided for
  a turn that has ended spares the one that followed (`Orchestrator.active_request_id`).
- **The kill-switch path cannot hang on the microphone.** `stop()` waits for the device lock only
  up to two seconds (a reopen stuck in the driver), then closes the input anyway, and a reopen that
  finishes after the stop leaves it closed.
- **"Ich höre dich wieder." after a mute.** A user who was told that Nox cannot hear them, then
  muted, is told again when the microphone works after unmuting (it was forgotten with the mute).
- **Stopping the OBS or Twitch connection works while it is still being opened.** `stop()` could
  only close a connection the client already held. One that finished opening afterwards was used
  all the same: the client logged in and ran on, and `stop()` (and with it the plugin's shutdown)
  waited for it - with OBS for as long as the connection lived, with Twitch until the connection
  ended or went quiet for the idle timeout. Both clients now drop such a connection unused.
- **A stream that reconnects stays the same session** (OBS plugin). OBS reports
  `outputActive: false` while it is starting, stopping, reconnecting or paused, and the plugin read
  only that flag: a stream that lost its connection for a moment was reported as ended and then as
  a new session, a broadcast was reported as ended as soon as it began to stop, and a recording
  produced a "recording stopped" for starting, stopping and pausing. A session now starts on
  STARTED (or RECONNECTED) and ends only on STOPPED, reconnecting and pausing change nothing, and
  `obs.recording_changed` is sent only when it says something new.
- **The Twitch send budget leaves room for uneven delivery.** The default (20 lines per 30 s) is
  exactly Twitch's limit for a bot without a moderator role, and Twitch counts lines when they
  arrive: a line that was slower than a later one could put 21 into one window, after which Twitch
  ignores the bot for an hour. Nox now holds the window one second longer than configured. The
  setting's description no longer calls the default a moderator limit: above 20, or with a gap
  under 1 s, the bot account needs to be a moderator, VIP or the broadcaster. The budget is kept in
  memory, so a restart of the plugin starts it afresh.
- **Twitch chat: the rules judge what is really sent, and the limits count every attempt.** The link
  and command-prefix checks now also run on the text after the mention cap and the cut, so a line
  like "@a @b foo dot @com" (the third mention loses its `@` and the words become a domain) is
  refused. Every `@` counts toward the cap of two, wherever it stands ("x@everyone", ".@a.@b.@c",
  "@a@b@c"), a run of them ("@@everyone", full-width forms) counts as one and is never sent with a
  sign left over, dropping one never builds a new name ("@a @every@one"), and the rule runs again
  after the cut to length. Disguised domains are links too ("name[.]com", "name(.)com",
  "name-dot-com", "name punkt de"; `.de` joins the endings recognised in spelled-out forms), while
  German words with "Punkt" such as "Treffpunkt" are no longer mistaken for one. The moderation gate
  sees through look-alike Cyrillic and Greek letters, small capitals, full-width forms, accents,
  combining marks, Hangul fillers and invisible characters, like the output filter does. An `@` or
  `#` typed in front of the stored bot login is ignored. With a bot account of its own, everything
  from that account is ignored like another bot's (chat lines and notices alike, a notice with no
  login never matches it), so Nox cannot answer or pay himself. When the bot account is the
  streamer's own (the login is the channel's name), the streamer is still heard: only a line with
  the words Nox sent in the last minute is taken for his. The answer limits (`stream.relevance`:
  channel cooldown, replies per minute and the new per-viewer `viewer_cooldown_s`, default 30 s)
  now count every attempt, also one the plugin refused (output filter, moderation gate, send rate
  limit) or that came back empty - before, a chatter whose answers were always refused kept the model
  busy call after call. New tests pin the one-line cap (400 characters), reply detection on its
  own, ignored notices and a connection lost in the middle of a reply (one write, no retry).
- **A used-up Claude plan limit is handled instead of failing every turn.** Claude Code reports a
  refused request in its stream (`rate_limit_event`) and in the error that ends it; Nox read the
  event and ignored it, so each request ran into the same error and the provider was only kept out
  for a minute. The limit - which window (five hours, a week) and when it resets - now keeps Claude
  out of the chain until the reset (`ai.providers` shows `limited_until`; nothing is asked of it
  meanwhile, neither a request nor a health probe; the lock lives in memory, so a restart finds the
  limit again with the first request). The CLI words a refused request as a message of its own
  (model `<synthetic>`, "You've hit your limit - resets 11pm"); that sentence is the error, never
  an answer, and its reset time is read from it when no structured status came. Nox tells you
  once per limit, in German or English, "Mein Claude-Kontingent ist bis 14:30 Uhr aufgebraucht
  ...", says what answers meanwhile (the local model, or only the fixed offline answers), shows it
  as a notification, and speaks it only where speaking is allowed (not while muted, in a privacy
  zone or a quiet privacy mode, in quiet hours, in focus mode or while a game runs). A limit that
  cuts an answer short ends it with a sentence instead of silence. New events
  `ai.provider_limited` and `ai.turn_failed`.
- **A failed turn is no longer silent.** A spoken turn that no model answered was only logged; a
  typed one ended in a bare error. Both now get a short reason and the next step ("Das Modell
  antwortet gerade nicht ...", "Kein Gehirn verfügbar: Claude ist nicht angemeldet ... und es
  läuft kein lokales Modell", the limit, a privacy mode that forbids the cloud; "Etwas ist
  schiefgegangen" when it was not the model that failed). The notice is the reply: shown in the
  chat and, for a spoken turn, said aloud every time - also in a private privacy mode, which is
  exactly when no local model leaves nothing else to say - except while muted or while a game
  runs. It is not written into the conversation history as something Nox said. A notification
  repeats the same failure at most once in five minutes. The reply to a turn whose tools never got
  anywhere says what happened and what helps instead of "Das hat nicht funktioniert."
- **Asking whether Claude is there no longer costs quota.** The health check sent a real 1-token
  request every time its result expired (every 30 seconds from the health service, every minute
  from the router). Health now comes from the answers Nox really gets plus two local checks that
  call no model (`claude --version`, `claude auth status`, run once and again after a failure).
  `ai.providers.claude_code.health_roundtrip: true` brings the old probe back.
- The local model Nox asked Ollama for by default was `llama3.2:3b` in code and `qwen3:4b-instruct`
  in the shipped configuration and the docs; the code now agrees (a test holds the three
  together), and the README names the model that is pulled.
- **The list of things Nox cannot do** still said it could not draw a chart (`view.render`) after
  `view.show` shipped, and its notes on audio, devices and settings described a state from before
  the settings page and the voice-device list. The table is corrected, a row now also counts as
  stale when a tool with a longer name (`desktop.audio.volume`) exists, and a test checks the table
  against the tools of a real core.
- **Voice: interrupting Nox now silences the whole answer.** `tts.stop` and a barge-in only
  stopped the sentence that was playing; sentences the core had already handed over waited for it
  and started right afterwards, so Nox kept talking for seconds. An interruption now ends the
  current generation: the playing sentence and every sentence waiting for its turn are dropped (each
  still ends with exactly one `tts.interrupted`), while the next turn's sentences play normally. The
  core also stops the turn that is still producing sentences as soon as the worker reports a
  barge-in, so later sentences of the interrupted answer are not spoken either. An interruption that
  lands between two sentences, or while `tts.started` is still on its way, is no longer lost, and
  the reason of an interruption is no longer overwritten by the next sentence.
- **Twitch chat: Nox answers only when he is spoken to, and what he writes is filtered.** Every
  `!word` used to count as "addressed to Nox", so another bot's `!lurk` or `!discord` got a model
  answer, and Nox's own `!rps` or `!funken` got one on top of the real answer. A command now
  belongs to its owner: only `!nox <question>` (or the bot's login), his name or `@` login as a
  whole word ("equinox" no longer counts), or a reply to one of his messages is answered by the
  model. Every line Nox sends - model answer, command reply, `!funken`, the AI-voice notice - now
  passes an output filter before the moderation gate: invisible characters are removed; links
  (schemes, `www.`, anything shaped like a domain, spaced or spelled-out dots, IP addresses,
  punycode, full-width and look-alike letters) and lines that start with `/`, `.`, `!` or a
  backslash are not sent at all; `@everyone`-style mass mentions lose their `@`, at most two
  `@` mentions stay, and a line is cut to 450 characters. The log names the rule and the length of a
  refused line, never its text. The `stream` profile's `twitch` ban and timeout rules are marked as
  reserved (no plugin has such a tool), and the Funken docs say plainly that Funken can be earned
  today and spending comes later.
- **Nodes, external review of part 4:** the node's gate never resolves or opens anything the
  core sent (a UNC path in a notice could make Windows reach out over SMB) and checks the receipt
  before any argument; path aliases (`..`, `~`, 8.3, UNC, device paths) are refused on the text,
  and every node tool with a side effect must declare its path handling. Receipts also bind the
  node, the core, the issue time, taint and who decided on the core; `trust_core_for_high` needs
  a person's yes on the core and can be set with `nox node allow trust_core_for_high`. The dialog
  refuses invalid Unicode, warns about foreign content, treats a "yes" within 1.5 s as no and
  stops typing/clicking calls while open; Linux uses zenity only. A dead-man stop lifts after
  three pings from a running core and nodes report their state; the budget survives a restart
  and is charged at the higher risk; arguments are NFC-normalised once for hash, dialog and run.
- **Nodes, external review of parts 1-3:** an `origin` default never lands on another
  device when the asking PC's node is offline or not linked; the node port bounds TLS handshakes
  (5 s), waiting connections per node and in total; a node's stop always takes effect while Nox
  runs and repeats while stopped are answered `already_engaged` and audited once; the device of a
  call is its own field in the permission request, scope and audit (a target that merely starts
  like `device:<id>` is just text); node tools can never touch the node folder, `nox node allow`
  needs an interactive terminal and a typed yes, the confirmed manifest is HMAC-signed in the
  audit trail and an edit of `node.yaml` widens nothing; `nox node deny` applies to a running
  node; the node folder is owner-only on Windows; nodes that stop answering pings are not
  offered; notices always say "Nox"; PowerShell by absolute path; a node's grants are revoked on
  unpair even with network access off; unfinished blobs expire.
- **certifi 2026.10.19** (Dependabot alert #40, critical) in `uv.lock` and
  `installer/requirements.lock`. The lock is also re-synced with the minimum versions
  `pyproject.toml` already required (ruff, mypy, playwright, pytest-playwright, typer).
- An installed copy never started: the embedded Python's `._pth` did not name the app folder and
  the code looked for its configuration one folder too high. Shortcuts now start a launcher that
  reports a failed start; `installer/README.md` explains how to repair an old installation.
- High-risk confirmations are never remembered, by the core or the shell.
- **Memory did not start on a fresh server.** The vault folder did not exist yet, the vault watcher
  failed on it, and with it the whole memory extension - Nox would have remembered nothing on a new
  Pi. A missing vault inside Nox's own folder is now created; one elsewhere (a drive that is not
  plugged in) is reported instead of invented, and memory about you works either way.
- **Preset actions and self-extension refused every Linux program path** (`/usr/bin/...`): the
  "absolute path" check only knew Windows paths.
- **The supervisor left a zombie process on Linux** when the core exited after the kill switch.
- **Workers and plugins outlived a crashed core on Linux and macOS**, where no job object exists.
  They now end with the process that spawned them.
- **A server without a screen kept restarting the pet window.** The supervisor no longer starts the
  desktop shell or global hotkeys where there is no display.
- Plugin workers on Linux started without `HOME`, a locale or `XDG_*`; they now inherit those.
- **A calendar invite could stall the server.** A FREQ=SECONDLY/MINUTELY series (anyone can drop
  one into a Google calendar) expanded into hundreds of thousands of events. Sub-hourly series now
  count once, impossible rules are dropped, every series is walked from close to today with a step
  and occurrence cap, the feed's series share a time budget, your single appointments are always
  read first, and a feed that had to be cut says so on the dashboard and to the model (at most 50
  events per answer). The credential store is no longer read on every calendar question, and an
  unavailable one is reported as such instead of "no calendar connected".
- **A reminder could be lost when the voice timed out.** It was marked fired, then the speech
  error aborted the toast as well. The toast now always goes out; a callout that fails outright is
  retried on the next poll (three tries), and a failing reminder loop shows in the health check.
- **Failed PIN attempts could break another transaction** on the shared database connection (the
  same bug class as the audit log in 0.5.0): the counter now uses the database's lock and never
  commits a transaction it did not open.
- **One prompt injection could become a permanent memory.** Facts learned from a phone message or
  from pasted text are now kept unconfirmed - listed on the dashboard, never in the prompt - until
  you confirm them there; recently learned facts are marked "new".
- **Linux installer:** uv is installed from its release archive checked against a pinned SHA-256
  instead of a script piped into a root shell; running the same version again no longer deletes the
  release `nox rollback` points to; the health wait follows the port the core actually bound.
- A bare `pytest` no longer reaches real services or builds the UIs (e2e, network, hardware and
  spike tests are opt-in with `-m`).
- **The phone companion counted every paired device against its limit.** Its device limit, its
  device list and revoking now only see Telegram devices.
- Neither web server trusted `X-Forwarded-For` on purpose, but uvicorn's default did for loopback
  peers; it is off now, so rate limits and logs always see the real client address.
- **The pet keeps out of the way of games.** `pet.fps_in_game` and `pet.default_monitor` were in
  the configuration but nothing read them. The shell now watches for a game (the watched-game list,
  anti-cheat software, or a program that owns the whole screen) and tells the pet page to draw at
  `pet.fps_in_game` instead of `pet.fps_target`; `pet.fps_target` raises the top rate too. The new
  `pet.hide_in_fullscreen` (on by default) hides the pet over any full-screen program (a game, a film, a
  presentation) and brings it back, without taking the keyboard focus, when that ends - a pet you hid by hand
  stays hidden. The window opens on `pet.default_monitor` (`left`, `right`, `primary`, or a number
  from the left; a monitor that is not plugged in falls back to the primary one) and is moved back
  onto a screen when its monitor goes away, the resolution shrinks or it is dragged out of sight.
- **Computer use and typing now recognise a game as a node does.** The core only knew a game by
  its process name, so a game without anti-cheat and without a list entry (a sandbox game, for
  example) was not caught. The core now asks the same four questions a node asks - watched game
  or anti-cheat software running, anti-cheat service or kernel driver running, a game in front
  or an unreadable foreground, a full-screen or presentation app owning the screen - and locks
  whenever one cannot be answered. A refusal names the cause, and `desktop.type_text` is refused
  by the same lock. This only ever locks more than before.
- **Rocket League callouts were silent.** They played prepared clips, none of which ships with Nox,
  and the error only showed up inside the voice worker. Every callout now carries its words in
  German and English; when its clip is not installed the voice speaks the words in the active
  voice. The docs no longer say Nox observes the game's audio - it never did; the callouts are
  Nox's own voice on the private channel.
- The default watched-game list (`RocketLeague.exe`) was written out in four places; the sensor,
  the Rocket League detection and the plugin now share one definition, and a test holds the two
  data files to it.

### Changed (Nox for anybody)
- **Speech recognition follows your language.** `voice.stt.language` now defaults to `ui`: Nox
  listens in the interface language chosen at setup (and follows it when you change it), instead
  of always German. Whisper's vocabulary hint is worded in the language being transcribed. The
  setup's first question defaults to the operating system's language. A value you set yourself
  stays. **If your interface is English but you speak German to Nox**, set *Recognition language*
  to German (Settings, Voice).
- **Only Google's calendar host is allowed out of the box.** A timetable provider that used to be
  on the `companion` and `stream` egress allow-lists and on `security.read_only_hosts` by default
  is no longer there. **If a calendar feed of yours lives on any host but Google's**, add that host
  to the new `security.calendar_feed_hosts` in your `user.yaml` (e.g.
  `[calendar.example.org]`); those two profiles may then read it, and only read it. No shipped
  profile has to be edited. `security.read_only_hosts` stays available; only the egress guard
  enforces it, on Nox's own guarded requests, not the browser tools.
- **Vault folder defaults have no sorting numbers**: `pm.epics_dir` is `Epics`, `pm.stories_dir`
  is `Stories`, `creative.vault_folder` is `Creative Projects`, and the research profile's note
  rule matches any `Research` folder. Existing vaults keep working: when the plain folder does not
  exist, a single folder of the same name behind a number (`07 - Epics`) is used.

### Added (repository privacy)
- **A privacy guard for this public repository** (`scripts/check_privacy.py`, CI job "Privacy
  guard"): home folders, drive paths, private network addresses and mail addresses in files, and
  for new commits the signature addresses, messages, added lines and the branch name. An optional
  private-term check with keyed fingerprints (`scripts/privacy_terms.py`) reports itself as not
  active until it is set up, and an optional local hook reads a block list kept outside the
  repository. See `docs/PRIVACY_GUARD.md`.


### Added (installing and removing)

- One documented command verifies the first download before it runs.
- `scripts/uninstall.ps1` and `install-linux.sh --uninstall` remove an installation.
- `setup.ps1` checks prerequisites, speaks German, logs failures and creates a shortcut.
- Nox-OS setup takes the time zone from the phone.
- A release without a signed manifest gets no files; Dependabot updates `uv.lock`.

### Added (the figure)

- Stop a running answer in the chat.
- Three figure sizes (right-click or tray).
- The first start shows what Nox heard.

### Fixed (the figure)

- Long captions stay until their last piece was shown.
- Clicks beside the 3D figure reach the program underneath.

## [0.5.0] - 2026-10-14

### Changed
- **Settings with fixed values are picked, not typed.** Active plugins are checkboxes with a line
  on what each one does, the AI backends a dropdown and an ordered list you move up and down, the
  voice a list of the Piper voices actually installed, and the push-to-talk key is recorded by
  pressing it - shown as "Strg + Alt + Leertaste" rather than spelled. Before, each of these was a
  text box that expected exact ids, one per line. A plugin that is not installed is refused when
  saved, and the AI backends only accept the three Nox has. The presets group has its German name.
- **UI build tooling**: Vite 8, `@vitejs/plugin-react` 6, TypeScript 6.0 and vitest 5.0.2 for both the
  pet window and the dashboard. TypeScript 7 and ESLint 10 are held back on purpose -
  `typescript-eslint` supports TypeScript only below 6.1, and `eslint-plugin-jsx-a11y` does not
  support ESLint 10 yet - and Dependabot is told so, with the reasons, instead of opening pull
  requests that cannot pass.
- **CI lints both UIs.** It ran their tests and builds but never `npm run lint`, so findings of the
  React hooks rules went unnoticed; a stale local install had hidden them too. All of them are
  fixed: state that follows a prop is adjusted while rendering instead of one render late from an
  effect, and no component writes a ref during render any more.

### Added
- **Nox says what it cannot do, and why.** Asked to switch off a light with no Home Assistant
  connected, Nox used to improvise a confident sentence. The tool offer in its prompt now ends with
  a "not available right now" list: every tool family that is present but unreachable or forbidden
  in the current profile, with the reason in words the user can act on ("no calendar is connected -
  paste a private iCal URL on the Settings page"), plus the known gaps (nothing installs software,
  no lock or alarm has a tool). The model is told to say so plainly and name what would make it
  work, instead of pretending or working around it.
- **Nox knows your day.** "Was steht heute an?" used to be answered from Nox's own development
  backlog, the only list it had. Now it reads your calendars - a Google Calendar and a school
  timetable, each as a private iCal address stored in the Credential Manager, never in a file -
  and answers with your appointments (`calendar.today`, `calendar.upcoming`). It also keeps
  reminders: "erinner mich morgen um 9 an den Zahnarzt" is stored in the database, survives a
  restart and is spoken when due, once. The Zuhause page opens with "Dein Tag": today's
  appointments, the reminders (spoken ones greyed), the next few after today, and a field to add
  one by hand. A calendar that cannot be fetched is named in the core's words; no calendar at all
  points to the Settings page instead of showing an empty box. The prompt now carries the weekday
  with the time, so "am Freitag" is arithmetic the model can do. New dependencies: `icalendar`
  (BSD-2) and `python-dateutil` (BSD-3/Apache-2.0) for parsing and recurrence.
- **Nox remembers you.** Asked "was weißt du über mich?" after weeks of use, Nox answered "kaum
  etwas": nothing ever wrote to its memory unless you said "merk dir". It now learns durable facts
  from conversations on its own - people, games, likes, projects, dated plans - a little after the
  conversation goes quiet, and keeps them in every prompt rather than hoping a search finds them.
  Nothing is learned while the privacy mode forbids memory writes. The dashboard shows the list
  under Einstellungen as "Was Nox über dich weiß", where any fact can be forgotten and one can be
  typed in. Retrieved vault notes are now labelled as documents - Nox's own project documentation
  was being paraphrased back to you as "what you told me".
- **"Lass uns streamen" starts the stream.** A spoken mode switch is recognised before the model
  is asked: "lass uns streamen", "wir gehen live", "starte den Stream" switch to stream mode,
  "Stream beenden" switches back. Nox then says what actually runs - "Stream-Modus ist an. Twitch
  und OBS laufen." - or which plugin did not start and why. Questions and statements about
  streaming ("Wann wollen wir streamen?", "Ich will heute nicht streamen") still go to the model.
- **A stalled event loop is reported with the code that stalls it.** When the core's loop does not
  answer for 3 s, `core.loop_stalled` names the module, function and line it is stuck in, and
  `core.loop_resumed` says how long it lasted - instead of a silent gap in the log.

### Fixed
- **Every conversation was answered by the weakest model.** The default chat chain started with the
  local 4B model "because it answers fastest": in a real test it took 4-19 s per answer, claimed it
  could not control devices it has tools for, and invented memories. Claude, set as the preferred
  backend, was never asked. Chat now uses the fallback chain like every other role - Claude first,
  the local model only when Claude is not reachable; Claude answered the same twelve questions in
  4-12 s.
- **The memory index was left half written at every start.** The audit log shares the core's
  database connection but kept a lock of its own, so it committed in the middle of the vault
  index's transaction, whose own COMMIT then failed ("cannot commit - no transaction is active").
  It now takes the database's lock; the same start indexes the vault without an error.
- **The pet's mouth did not move when it spoke.** Speaking stretched the whole muzzle by 3 % on a
  fixed beat, which nobody could see. Every creature now has a jaw below the muzzle that drops in
  an uneven syllable rhythm, scaled by how loud Nox speaks: 5-10 px at the strongest syllable in
  the 260 px window, with the nose left where it is. The photographs have closed mouths, so it is
  a chin that moves rather than lips; real lips would need open-mouth art for each creature.
- **Nox said "Ich bin bereit" while answering with its weakest brain.** With Claude Code's login
  expired, every answer came from the small local model and nothing said so. When the preferred AI
  backend is not available at start, the greeting now says which one answers instead, and how to
  fix it where the reason is known ("Die Anmeldung ist abgelaufen. Starte einmal claude in einer
  Konsole und gib slash login ein.").
- **Switching to stream could never start Twitch or OBS.** Three faults stacked up: the plugins'
  network access was checked against the profile Nox started in, which failed them for good under
  `companion`; a preset's mode switch changed the mode but not the security profile; and
  `plugins.enabled` was empty, so neither plugin was allowed to run in any mode. A plugin is now
  checked against the profile it would run under, every mode switch goes through one function that
  sets mode and profile together, and Twitch and OBS are enabled by default - they still run only
  in stream mode.
- **Nox misheard German and answered in English.** Speech recognition guessed the language for every
  sentence and flipped short German ones to English ("Hallo Nox" -> "Hello Nox"), and the answer
  followed in English; stream words came out as "Lass uns striam". It now listens for German by
  default (`voice.stt.language: de`), `auto` stays German unless the audio is clearly English, and
  a vocabulary list (`voice.stt.vocabulary`: Nox, Stream, Twitch, OBS, Szene, Minecraft, ...) tells
  Whisper which words to expect. Measured on eight German commands with the shipped `small`
  model: 4/8 correct in 1.9 s before, 8/8 in 0.86 s after. The Whisper model and the recognition
  language are now picked from a list in the dashboard instead of typed in.
- **The pet window ignored the creature chosen in the dashboard.** The shell read only the shipped
  defaults and never the user's own `user.yaml`, so it always opened the pet as the plain shape -
  and every other setting it reads, such as the push-to-talk key, was the default too. It now lays
  the user layer over the defaults with the same resolver the core and the supervisor use.
- **The PIN was hashed with PBKDF2 instead of Argon2id on every installation.** The code prefers
  Argon2id, but `argon2-cffi` was in no dependency list, so the log reported the downgrade on every
  start. It is a dependency now, and a PIN stored with the weaker scheme - or with older Argon2
  parameters - is re-hashed the next time it is entered correctly; the audit log records it.
- **`uv.lock` was behind `pyproject.toml`** (starlette, ruff and Nox's own version), and the
  third-party license list had been generated from a stale local install. Both are current again.
- **A self-extension proposal could leave a crashed session's edits in your own checkout.** The
  runner only checked that the coding tool answered, not how the session ended: a session that
  failed was reported as "changed nothing", and its half-written files were carried by
  `git checkout` back onto your branch. A session that did not end is now a failed proposal with
  the reason, and anything it wrote is committed on the proposal's branch, marked unfinished,
  before the checkout is restored.
- **Self-extension never worked against the real Claude Code.** Found by a live run, not by the
  tests, whose fake session answers instantly: every tool call had 30 s, a real session takes
  minutes, so each proposal timed out. Tools now carry their own time budget (`timeout_s` on a
  tool, and per tool in a plugin manifest); the coding session has its 30 minutes and
  `extend.propose` room for the session plus the test suite.
- **The coding plugin's `session_timeout_s` was never enforced.** It stood in the manifest and
  nothing read it, so a session could run without end. It now bounds the whole session, repair
  attempts included; past it the CLI is stopped and the session fails with the reason.
- **A coding session depended on the person's own Claude Code setup.** It loaded their personal
  hooks and permissions, which in the live run refused every edit with a question nobody was
  there to answer. Sessions now read only the workspace's own settings (`--setting-sources
  project`). An empty proposal also passes on what the session said, instead of only "changed
  nothing", and the test result is plain text without terminal colour codes.
- **Self-extension asked twice for one change.** After you confirmed `extend.propose`, the coding
  session it starts asked again. The `coding` profile now lets the core's own `extend` agent start
  that session; a model starting one directly is still asked.
- **The core restarted itself over and over on a cold start.** With the data on a spinning drive,
  single install steps of the boot stalled the core's event loop for 13-16 s while the voice worker
  and the language model were loading from the same drive. The supervisor counted that as ten missed
  heartbeats and killed the core - which started the same disk-bound boot again, so the next one
  stalled too. The heartbeat now says whether the core is still booting, and while it is, a silence
  only counts as a hang once it outlasts `supervisor.boot_grace_s`; a core that has started is
  watched as strictly as before. The Rocket League extension also no longer imports its vision and
  callout modules on the event loop.
- **The database health check stalled the core every 30 s on a busy drive.** It ran a full
  `PRAGMA integrity_check` - every page of the database - under the lock the event loop needs for
  its own queries. Warm that costs 40-150 ms; on a cold spinning drive it held the lock long enough
  for the supervisor to kill the core. The periodic check now only asks whether the database
  answers; the full integrity check still runs once, when the database is opened.
- **The audit-chain health check re-hashed the whole audit log on the event loop** every 30 s. It
  still verifies the whole chain - it is how tampering is noticed - but now in a worker thread, with
  30 s instead of 5 s before a slow drive is mistaken for a broken chain.
- **The process list showed a blank name** for protected system processes such as "Registry",
  whose name Windows does not hand out. They are now listed as "(protected system process)".

## [0.4.0] - 2026-10-01

### Added
- **Seven creatures to choose from, each one complete.** Meereswolf, Eulenfuchs, Katzendrache,
  Mottenkatze, Kaninchenkatze, Koala-Flughund and Chamster, each with a deformation rig - it
  breathes, blinks, flicks an ear, turns its head, and moves its tail or wings - and its own art for
  sleeping, lying down and eating. They come from the original creature concepts; the key poses were
  generated against each creature's own picture on a green screen and keyed out.
- **The creature is picked from a list in the dashboard**, with a picture of the one you chose under
  it, instead of a text box that expected you to know to type `sprite:koalaflughund`. It applies
  without a restart. A configuration written before the list existed still loads; an unknown value
  falls back to the plain shape and says so in the log.
- **Tools to add a creature**: `ui/pet/scripts/cut_out.py` keys a generated picture off a
  checkerboard, a flat colour, a lit studio wall or a chroma screen; `make_variant.py` turns the
  cut-out and a landmark file into a whole rigged variant; `ui/pet/scripts/README.md` walks through
  it, including how to ask an image generator for pose art it can actually use.

### Fixed
- **The pet turned into another animal when it fell asleep.** The Meereswolf's base picture was a
  wolf and its three pose pictures were a hamster, so sleeping cross-dissolved one creature into the
  other on screen. Nothing objected: every file was valid. The hamster is now its own creature, the
  Chamster, and a test reads the variants off disk and checks each one is internally consistent.
- **No creature ever lay down when bored.** The pose table looked the mood up under a key that only
  ever held the activity, so the lying-down art was unreachable. The user guide had been promising
  it all along.
- **A pet that started asleep sat up first**, for a quarter of a second, before curling up: the first
  pose was dissolved into from a frame that was never drawn.

## [0.3.0] - 2026-10-01

### Added
- **The default local model could not drive Nox's own tools, and now one that can is the default.**
  `scripts/probe_models.py` asks every model Ollama has the real question - the real offer text, the
  real parser from `nox.ai.tooluse`, four cases including one where the right answer is *not* to
  reach for a tool. `llama3.2:3b`, which was the shipped default, hit 1 of 4 at 14.6 seconds an
  answer: it writes a friendly paragraph where a tool directive belongs, so the local fallback could
  talk and do nothing. `qwen3:4b-instruct` hits 3 of 4 at 2.9. Measured on the development machine
  (reference machine, 6 GB GPU), and the probe ships so anyone can measure their own.
  [`docs/LOCAL_MODELS.md`](docs/LOCAL_MODELS.md) has the table and two findings behind it: a bigger
  model is not the win, because the larger open models reason before answering and an 8B that fits
  this card takes 32.7 seconds; and "does not fit the VRAM" is survivable while "does not fit the
  RAM" is not - a model streamed from an SSD needs every layer for every token.
- **Nox can propose a change to itself, and cannot apply one.** `extend.propose` starts a branch in
  a checkout you named, asks the `coding` plugin to write the change there, runs your test command,
  and hands back the diff and what the tests said (`src/nox/extend/`). There is deliberately no
  `extend.apply`: merging a branch and restarting Nox on the result are things a person does with
  their own git, which is what keeps "Nox can extend itself" from meaning "Nox can change what it is
  while you are not looking". `extend.workspace` ships empty, so out of the box there is no
  repository it may touch and the tool says which setting to fill in. High risk, so every profile
  asks first - and the confirmation shows the *intent*, because "add a tool for reading my calendar"
  is a question a person can answer and an identifier is not. The git surface is four verbs with the
  absences as the point: no merge, no push, no reset, no branch deletion, and the user's checkout is
  put back on *every* path out, including the ones that raised - which is tested against a real
  temporary repository rather than a mock, because a mock would have granted that for free.
- **The installer offers a desktop shortcut**, ticked by default. It made a start menu entry and an
  optional autostart, which means the first thing somebody does after installing - look for it - only
  worked if they already knew it was called Nox.

- **The creature curls up, lies down and eats.** The key-pose path shipped working and the art for
  it did not exist, so `poses` in the Meereswolf rig was an empty object and every pose request
  quietly did nothing. Three cut-outs now fill it: it curls up when it sleeps, lies down when it is
  bored, and eats when you give it a treat - shift-click it, or Shift+Enter while it has focus, so
  the second interaction is keyboard-reachable for the same reason the first one was made to be. A
  treat lifts affection and mood more than a pat does and lifts the one thing a pat cannot, energy.
  Making the art usable took two fixes that were only visible by watching the pet: a key pose is a
  *different picture*, not a deformation of the base one, so it is no longer skinned - the mesh's
  bone weights describe the base photograph, and turning the head bone loose on a curled-up body
  smears the drawing instead of animating it. And the eyes, which are separate layers placed by the
  skeleton, now fade exactly as the base drawing does; at full alpha over a curled body they were
  two eyes hanging in the air above it. `make_pose_frames.py` prepares a cut-out for the rig: it
  downscales in premultiplied alpha, because averaging raw colour across a transparent edge drags
  the colour of nothing into the silhouette and leaves a pale halo, and it shifts each pose down
  until its lowest pixel meets the base drawing's - which is what makes the dissolve read as the
  creature lying down *where it was standing* rather than sinking through the floor.
- **Nox can type into a window, and the boundary around that is narrower than the request.** The
  input-synthesis prohibition was "no file anywhere may import one of these APIs". It is now
  window-scoped, as asked: `desktop.type_text` brings one window to the front, checks it really got
  there, and types - high risk, so every profile asks first. `SendInput` lives in exactly one file
  (`src/nox/desktop/keyboard.py`) and that file refuses to send anything at all while a watched game
  process is running *anywhere on the machine*, which is stricter than refusing the game's window:
  Rocket League's boundary is not only about where input lands, and a process that observes a game
  and synthesises input is the shape an anti-cheat is right to distrust. The cost of being wrong
  there is an account, not a failed request. It types characters (`KEYEVENTF_UNICODE`), which cannot
  express Alt+F4 or Ctrl+A - the damage in synthetic input is almost never in the letters. There is
  no mouse input, and `game.input.send` stays in the immutable hard-prohibition list. The CI guard
  was narrowed rather than relaxed: process-memory calls and the automation libraries are still
  forbidden everywhere, `SendInput` must appear in that one file and nowhere else, *and* that file
  must still contain its game guard - an exemption nobody re-checks is a hole. The guard caught its
  first thing immediately: this module's own docstring, which had named the forbidden APIs in prose.
  A grep cannot tell a mention from a call, so the prose gave way. Not one test sends a keystroke;
  every one of them asserts something that did not happen.
- **Nox can draw, and it draws data rather than code.** `view.show` puts a table, a bar chart, a
  line chart, a list of facts or a plain note on a new Board page in the dashboard
  (`src/nox/views/`, `ui/dashboard/src/pages/Board.tsx`). The tempting design is to let the model
  write HTML or SVG and put that on the page, which is an injection hole with extra steps: the
  dashboard would be rendering whatever a language model was talked into producing. So the model
  never sends markup. It picks one of five shapes, fills in values, and the page owns the rendering -
  a bar is a div with a width, a table is a table, text is text, and React escapes all of it. The
  shapes are a discriminated union with `extra="forbid"`, so a table sent with a `bars` list is
  refused rather than silently stripped, a row that does not fit its columns is named, and a line
  chart with more values than labels is named too. Every list is bounded, because a view is
  something a person looks at and four hundred rows is not that. The wire input is deliberately
  flat: the tool offer in the prompt lists argument names, not nested schemas, so a single `view`
  object would have shown up as `view: object` and the five shapes would have been invisible to the
  model. The strictness lives one layer in, which is also what lets the tool say *which* field was
  wrong - the executor answers a failed input validation with a generic "invalid input" on purpose,
  since it must not put user content in a log. The `view.shown` event carries the title and the kind
  and not the view, and the page re-reads the board, the same way the Settings page re-reads its
  snapshot after `settings.changed`. The charts are plain CSS and one inline SVG: a charting library
  would be a dependency, a bundle and a theme to argue with, for five shapes that are a div and a
  polyline.
- **Nox can see what is running and tidy up after you.** `desktop.windows`,
  `desktop.processes`, `desktop.window_focus/minimize/restore/close` and `desktop.process_stop`
  (`src/nox/desktop/`). A model does not know window handles, so the window tools take a title
  fragment - and the case that matters is several matches: "close Chrome" with four Chrome windows
  open reports the candidates and changes nothing, because a guess closes the wrong window and the
  user cannot tell a guess was made. `window_close` posts `WM_CLOSE`, which is what the X button
  does: the program is *asked* and may still offer to save, and a true answer means asked, not gone.
  `process_stop` is the other half of that pair and says so in its own description, because a model
  picking the wrong one of the two costs the user work; it never escalates to a kill when a
  terminate is ignored, since a program that will not go is either busy saving or stuck and guessing
  which is not the code's job. `window_focus` reports whether the window actually ended up in front
  rather than whether the call returned - Windows refuses `SetForegroundWindow` in cases this
  process cannot influence, and saying it worked would be a lie. Three things are out of bounds
  entirely, in code rather than as a risk level: Windows' own session processes, Nox itself
  (including its workers - a tool that can kill the process holding the audit log is a kill switch
  with no record), and the game, because observation-only is not only about input. The gap rows for
  process and window control came out of the capability table, and the remaining desktop gaps were
  renamed to the names their tools will have, so the staleness check can catch the next one.
- **Nox can work with your files, in the folders you name and nowhere else.** `file.list`,
  `file.read`, `file.write`, `file.move` and `file.delete` (`src/nox/files/`), bounded by a
  `files.roots` list that ships empty: a fresh installation reaches nothing outside its own vault,
  and the tools name the setting to add a folder to instead of failing oddly. An empty list means
  nowhere, never everywhere - the other reading is how a guard meant to restrict ends up permitting.
  Paths are resolved *before* they are checked, so `..`, symlinks and Windows junctions are all
  checked against where they really lead; the junction test creates a real junction rather than a
  mock. Writing asks first in every profile that has not said otherwise, never replaces a file
  unless told to and never invents a missing folder, because a typo would otherwise build a tree
  nobody looks in. Reading refuses anything that is not text and caps the size, since a file read
  becomes part of a prompt. Deleting goes through the Windows shell with `FOF_ALLOWUNDO` - the
  Recycle Bin, where it can be got back - and there is no fallback to `os.unlink`: if the shell
  refuses, the file stays. Turning the setting off removes the delete tool rather than making it
  permanent. Each tool reports its path as the permission target, so *writing is fine under
  Downloads, ask me anywhere else* is a profile rule and not a code change. See
  [`docs/FILES.md`](docs/FILES.md).
- **Nox can say what it cannot do.** A capability catalogue (`src/nox/capabilities/`) joins three
  things that were never asked together: which tools exist, what the active profile would decide
  about each of them, and what is missing entirely. Four answers come out of that and stay apart,
  because collapsing
  them is how an assistant ends up claiming things that are not true: a tool can exist and be
  forbidden here, be allowed and unreachable for want of a token, or simply not be built. Asking
  the permission engine for all of that leaves no audit entry, via a new `preview()`; recording
  dozens of decisions for an action nobody took would bury the log it exists to explain. Boundaries
  are marked `forbidden` rather than `missing`, so a door lock does not read like a backlog item,
  and the build fails if a row outlives the capability it describes. `capabilities.check` has a
  fourth answer most assistants leave out: "I have no entry for that", which is not a no.
- **Saying it now does what clicking it does.** The orchestrator had no idea tools existed: it
  streamed text, and the tools Nox owns were reachable only from the dashboard or a preset, so
  "mach das Licht an" produced a sentence about lights and nothing else. Neither provider can be
  given tools natively - the Claude Code CLI runs with `--tools ""` on purpose, because its own
  file and shell tools would sit outside Nox's permission engine entirely - so the request travels
  as one line of text, with the guards where the risk is. A directive counts only as the whole
  answer, and prose followed by one runs nothing and is logged rather than swallowed. The stream is
  held back at the head of every tool-enabled turn so the protocol is never read aloud, including
  when the model keeps asking after the offer was withdrawn. What is offered comes from the
  capability report under the same agent the call will use, and an integration test walks every
  offered tool through the real permission engine to prove none would be refused. The dashboard's
  chat shows which tools an answer used, because "Nox changed something on your machine" does not
  belong only in a log file. Three rounds, then the offer is taken away and the model has to answer.
- **Work that outlives the conversation it started in.** A plan (`src/nox/plans/`) is a few tool
  steps with a title, written down so a person can read them before they run - no command lines, no
  conditions, no loops, no nesting. `plans.propose` writes nothing and is low risk; `plans.start`
  is high risk, so every profile falls through to a confirmation, and that confirmation shows the
  plan's *title* rather than its identifier, because "Start: Downloads sortieren" is a question a
  person can answer. Approving in the dashboard needs no dialog - the click is the dialog - and
  either way every step still meets the permission engine. Plans run on the existing task queue, so
  they survive a restart and pause while a game is running. The step being attempted is written to
  the checkpoint *before* the call: a step is a tool call with side effects, so a plan that comes
  back from a crash records that step as interrupted and stops rather than repeating it. A visible
  gap beats an invisible repeat.
- **The desktop pet is a creature, not a photograph.** A 2D deformation rig (`ui/pet/src/rig/`)
  runs a triangulated mesh over the pet's artwork, driven by a small bone hierarchy (root, body,
  chest, neck, head, muzzle, ears, gill fins, tail), so it breathes, tilts its head, flicks one ear
  and sways its tail continuously instead of cutting between a handful of near-identical stills.
  WebGL where it exists, Canvas 2D where it does not - and the downgrade is logged, not hidden. A
  variant opts in by shipping `variants/<id>/rig.json`, a hand-editable file validated at load with
  errors that name the field; a variant without one keeps its static frames, and any error loading
  a rig falls back to exactly that path.
- **The Meereswolf blinks for real.** Its eyes are now separate alpha-masked layers cut out of the
  source photograph (`ui/pet/scripts/make_pet_layers.py`), with the sockets behind them filled with
  surrounding fur, so a blink is an eyelid closing over an eyeball rather than a dip in brightness.
  Ten clips are authored against the picture - `breathe`, `sleep_breathe`, `blink`, `ear_flick`,
  `head_tilt`, `head_turn`, `tail_sway`, `perk`, `speak_idle` and a `startle` the kill switch
  triggers - blended additively, so a blink can start mid-breath without the breath skipping. The
  moods in `petState.ts` are carried as held postures: ears back when it is frightened, low and
  heavy when it is sad. `prefers-reduced-motion` leaves breathing and the mood, nothing else, and a
  hidden window stops the loop and rebases its clock rather than replaying the lost time.
- **`rig.json` can name key poses** (`sit`, `lie`, `curl`, `eat_0..n`) that the player
  cross-dissolves to while the mesh keeps running. The path ships working; the art for those poses
  does not exist yet, so they are reported as missing rather than faked.
- **`?animate=1`**, a dev-only companion to `?still=1`: the same state presets with the animation
  loop left running and a fixed ambient schedule, so `ui/pet/scripts/render_rig.py` can film a
  rig's motion and two review renders can be compared frame for frame.
- One palette for both front-ends: the dashboard's Apple-style token block now lives in
  `ui/shared/tokens.css` (same names, same values, same `prefers-color-scheme` +
  `data-theme` guards) and the pet window uses it instead of its own dark-only colours. The pet
  therefore follows the OS between light and dark — chips, notes, the status label and the
  capture indicator all do — while the window itself stays transparent, and each creature variant
  finally uses the body lightness it already shipped for the active background.
- The pet can render a **sprite variant**: `pet.variant: sprite:<id>` loads
  `variants/<id>/sprites.json`, validates it, preloads every frame and plays the frame sequences
  the existing state machine selects (idle / listening / speaking / thinking / sleeping, plus
  optional blink), with a 150 ms crossfade between expressions, idle breathing as a subtle
  scale/translate, `prefers-reduced-motion` honoured, and a logged fallback to the procedural
  variant when a manifest or a single frame fails to load. A generated placeholder set ships under
  `variants/placeholder/` so the path works end to end before the real art exists.
- `config.set pet.variant` takes effect without restarting Nox: the shell reloads the pet page with
  the new variant on `settings.changed`, and the pet page subscribes to the same event so it can
  swap the variant in place once the core exposes the value to the `pet` role.
- Kokoro (`kokoro-onnx`) as a second text-to-speech engine next to Piper, selectable with
  `voice.tts.engine: kokoro` and the new optional extra `voice-kokoro`. Same `TtsEngine`
  contract as Piper: sentence-wise streaming, synthesis off the event loop, reported sample rate
  (24 kHz), prepared clips. Model files are resolved from `<data_dir>/models/kokoro/` and are never
  downloaded automatically - a missing file is an `unavailable` health reason that names the path
  and the command, `python -m nox.worker --download-kokoro` (~354 MB, user-initiated, no core and
  no egress guard involved). The default stays `piper`.
- Wake-word gate in front of Whisper: `voice.stt.wake_word_engine: openwakeword|text`,
  `wake_word_model`, `wake_word_threshold`, `wake_window_s` and `conversation_window_s`. While
  push-to-talk is not held and no conversation window is open, a speech segment only reaches
  Whisper if the cheap always-on detector fired - background audio (a video, a game) is dropped
  before transcription instead of filling the queue with 20-40 s of latency and inventing
  languages in noise. Audio the user did not direct at Nox is now never transcribed at all.
- `voice.stt.listening_mode: continuous|ptt_only`. `ptt_only` never opens the microphone
  unless push-to-talk is held; `continuous` stays the default.
- `voice.stt.kill_phrase_watchdog` / `kill_watchdog_max_ms`: because no acoustic model for
  the kill phrase exists, short segments still reach Whisper so "Nox Notaus" keeps working. Such a
  transcript is checked for the kill phrase and then discarded - it never becomes an event and
  never reaches a language model.
- `voice.models_dir`: one root for the Piper, Kokoro and openWakeWord model files (empty =
  `<paths.data_dir>/models`).
- New read-only `security.pin.status {}` -> `{configured}` (roles `shell`/`dashboard`): presence
  only, never the PIN, its hash, its length or its algorithm. The core has required a `pin` on
  `secrets.set`/`secrets.delete` ever since a PIN is configured, but the Settings page never sent
  one, so every credential change failed with "permission denied". The page now shows an inline
  PIN field next to Speichern/Löschen when a PIN is configured, sends it with exactly that one
  request, clears it afterwards and stores it nowhere, and turns a PIN refusal into the honest
  `pin_required`/`pin_wrong` message instead of a raw error line.
- `nox.proactive.store.NotificationStore` is now backed by a `proactive_notifications`
  table (migration `0010_notifications`) when constructed with a database, so notification history
  survives a restart; `db=None` keeps the original in-memory ring buffer for tests. New
  `NotificationRepository` (`nox.data.repos`). New `proactive.notification.dismiss {id}` tool,
  persisted like everything else in the store; expired/dismissed rows are pruned by
  `NotificationRepository.purge_expired` (module-level `DEFAULT_NOTIFICATIONS_RETENTION_DAYS = 30`
  default; adding a matching `proactive.notifications_retention_days` to `ProactiveConfig` is
  tracked as follow-up work).
- Settings are writable, not just readable. New `nox.settings` package with
  `config.get`/`config.set` over an explicit allow-list of configuration paths whose types,
  options and bounds are derived from the pydantic models in `nox.core.config`; values are
  validated before anything is written, written to the User layer (`user.yaml`) by the same
  writer `nox onboard` uses, live-applied where that is genuinely possible and honestly reported
  as `restart_required` otherwise. New `settings.changed` event (paths only, never values).
- `secrets.status`/`secrets.set`/`secrets.delete`: manage the six known credential names without
  ever showing a value. Rate-limited, PIN-gated when a PIN is configured, audited by name.
  There is deliberately no `secrets.get`.
- Twitch login by OAuth 2.0 Device Code Grant (`twitch.auth.start`/`status`/`disconnect`, event
  `twitch.auth.changed`) instead of pasting an `oauth:` token: a public client, `chat:read
  chat:edit` only, tokens straight into the keyring, every call through the egress guard, with a
  background refresh so a long stream does not die of an expired token. `id.twitch.tv:443` is
  allow-listed in the defaults and in the `companion`/`stream` profiles, and documented in
  `docs/PRIVACY.md`.
- The personality moved out of the source tree: the repository ships a neutral default and each
  installation keeps its own `<data_dir>/personality.md`, created on first start, re-read on
  every change, and editable through `personality.get`/`personality.set`. The operating rules
  stay in code.
- `stream.twitch.channel` in the configuration, so the Twitch channel is an editable setting; the
  plugin still prefers an explicit `channel` in its own manifest.
- License decided: Apache-2.0. `LICENSE` (full text) and `NOTICE` added,
  `LICENSE-PENDING.md` removed; `pyproject.toml` and both `ui/*/package.json` declare
  `Apache-2.0`. The optional `voice` extra pulls in GPL-3.0 components, so a bundled build
  (e.g. the installer) ships under GPL-3.0 terms as a combined work - stated in `NOTICE` and
  accepted as a documented exception in `docs/license_policy.yaml`.
- Governance and community files for a public repository: `CONTRIBUTING.md`,
  `CODE_OF_CONDUCT.md`, root `SECURITY.md`, `.github/CODEOWNERS`, `.github/dependabot.yml`,
  pull-request and issue templates, `docs/PUBLISHING.md`, `scripts/github_branch_protection.ps1`
  and `scripts/check_links.py`.

### Changed
- The core's composition root is a composition root again. `src/nox/app.py` went from 1238 lines
  with a 296-line `start()` to an ordered list of named boot steps; the steps themselves live in
  `nox.core.boot` (`persistence`, `ai`, `workers`, `extensions`), the IPC payload models and
  handlers in `nox.ipc.handlers.core`, and the process entry points in `nox.entrypoints`. Every
  component is declared up front, so shutdown can tell "was never built" from "would not stop" and
  names the component in the log either way.
- The configuration is a package (`nox.core.config`) split by area - installation, security,
  assistant, features, loader - instead of one 1019-line module. Every public name is re-exported,
  so no import site changed.
- Paths below `paths.data_dir` are derived from it. Setting `data_dir` now really does move the
  vault, index, database, cache, backups, runtime directory and logs with it; each can still be
  pinned individually. The `<derived>` placeholder, which contained characters Windows does not
  allow in a path, is gone.
- `security.*` and `ipc.*` settings reach the services that use them as typed models rather than
  as dictionaries, so a renamed key is a type error instead of a silently missing feature.
- Environment references in paths (`${VAR}`, `%VAR%`, `~`) are expanded once, during validation,
  and an unresolvable one is an error naming the variable - never a directory called `${APPDATA}`.
- Configuration layers are validated once each while loading, instead of up to five times.
- `nox onboard` runs in one language. The interface language is the first question and everything
  after it - prompts, hints and the closing summary - follows it. The summary now also says what to
  do next: the start command, where the dashboard is, and that the first vault index takes about a
  minute.
- `nox onboard` recommends connecting Twitch in the dashboard, where the login is a code in the
  browser, and offers typing a token by hand only as the explicit alternative. Both paths store the
  same credential names the Settings page manages.
- `nox doctor` probes the model providers through the egress guard, like the core does, instead of
  opening an unguarded client. Its report goes through one writer, so a caller can capture it.
- `nox --help` and the shipped configuration are written for the person reading them: the internal
  ticket and specification identifiers are gone from `config/defaults.yaml`, `config/profiles/*`
  and the command help, replaced by the constraint each one stood for.

- Every extension (`sensors`, `memory`, `health`, `proactive`, `pm`, `rl`, `clips`, `creative`,
  `remote`) now follows one convention: `install(core)` returns a runtime object with `stop()`,
  which the core holds in its extension registry. Extensions no longer graft attributes onto the
  core object, and the runtimes carry the health checks for what they own.
- `nvidia-smi` is probed in a worker thread with a timeout instead of blocking the event loop for
  up to three seconds on every resource poll, and it is looked up on each call, so a driver
  installed while Nox runs is noticed without a restart.
- Wake-word detection runs in a worker thread over batched frames, and transcription runs one
  utterance at a time, so neither competes with the event loop that carries IPC and heartbeats.
- Output devices are resolved once and cached instead of enumerating PortAudio before every
  utterance; the vault's initial directory walk and the WAV decoding in `stt.transcribe` moved off
  the event loop as well.
- Vector search fetches its mapping rows in one query instead of one per hit, off the loop.
- Shared helpers replace duplicated code: `nox.util.aio` (awaiting a maybe-coroutine, closing an
  async iterator, waiting on a stop event, one poll loop), `nox.util.proc` (process creation flags,
  binary lookup), `nox.worker.heartbeat` (one heartbeat loop for both worker kinds) and
  `nox.plugins.reconnect` (one reconnect backoff with logging for all three transports).
- A worker process exits non-zero after an abnormal end, so the supervisor can tell a requested
  shutdown from a crash, and a worker that cannot measure its own CPU load omits the field instead
  of reporting a perfectly idle process.
- `ProviderInfo` carries a `display_name_de` next to its English `display_name`, so the German
  user interface can show "Regeln (Offline-Notfall)" instead of "Rules (offline fallback)". An
  empty value means the name is the same in both languages (product names are not translated).
- Internal story, spike, requirement and specification identifiers were removed from comments,
  docstrings, manifests and user-visible strings across the voice, worker, plugin, AI, memory,
  sensor, clip, creative, project-management, remote, stream, health and shell packages. Comments
  now state the constraint rather than pointing at a document the reader does not have.
- Voice model and clip directories are derived from the data directory instead of being hard-coded
  absolute paths in the engine modules. **Action required for existing installations whose
  models are not below `paths.data_dir`:** set `voice.models_dir` in `user.yaml` (or move the
  `piper/`, `faster-whisper/` folders), otherwise the engines look under
  `%APPDATA%\Nox\models` and report their models as missing.
- `voice.tts.engine` is validated against `piper|kokoro` instead of being a free-form string.
- `openwakeword` was added to the `voice` extra; clip handling shared by both TTS engines moved to
  `nox.voice.tts.clips`.
- `NOTICE` and `docs/license_policy.yaml` record the honest license status of the Kokoro route:
  Kokoro's own code, ONNX Runtime and the model files are permissive, but `kokoro-onnx`
  still depends on `phonemizer` and espeak-ng (GPL-3.0-or-later), so switching to Kokoro moves the
  GPL obligation on bundled builds rather than removing it. Reaching an Apache-2.0-only installer
  needs a permissively licensed grapheme-to-phoneme front end and remains an open decision.
- `stream.twitch` gained `bot_names`, `relevance_cooldown_s`, `rate_limit_max_messages`,
  `rate_limit_window_s`, `rate_limit_min_gap_s`, `min_backoff_s` and `max_backoff_s` — typed,
  validated, with the manifest's own values as defaults — and all of them are editable on the
  Settings page with de/en labels. The plugin reads them from the configuration
  (`nox_plugin_twitch.settings.resolve_settings`); a manifest that still carries one of the moved
  keys keeps working for one release and logs `twitch.manifest_config_deprecated`.
- Repository prepared for publication: `README.md` rewritten for readers who do not know
  the project, and all personal data (names, e-mail addresses, employer references,
  machine-specific paths) replaced with placeholders across config, plugins, tests, spikes
  and docs.
- Dashboard redesigned for clarity: design system in `styles.css` with light and dark palettes
  (system preference plus System/Hell/Dunkel toggle, `nox.theme`), sidebar navigation, cards,
  status pills, chat bubbles, macOS-Settings-style grouping. ARIA structure, i18n keys and the
  e2e selectors are unchanged.
- Rocket League coach, Stage 1 — observation-only detection, replay pipeline; config scaffolding
  (`rl:` section) landed, feature work ongoing.
- v1.0 public release readiness: license audit, secrets scan, onboarding wizard CLI,
  documentation set, external security review readiness — this changeset.

_No git tags exist yet for the pre-publication history; they will be created at the first tagged
release (`docs/PUBLISHING.md`) - until then the compare links below point at tags that don't exist
yet either._

### Fixed
- **CI has been failing since 2026-09-28, and not for any of the reasons the open dependency PRs
  were blamed for.** Every one of #45-#62 died the same way: `Windows fatal exception: access
  violation` in `security/audit.py`, from the queued audit writer's thread. The writer shares the
  core's SQLite connection under its own lock, and both `NoxCore.stop()` and a unit fixture closed
  that connection while the thread was inside a statement - which `sqlite3` does not raise on, it
  faults. Both are fixed; the suite now runs to completion in CI (1982 passed) instead of dying at
  78%.
- **A supervisor test asserted on a process record the instant the process disappeared**, which are
  two different moments. It passed locally and failed in CI - the same shape as the restart test
  beside it, and fixed the same way.
- **The Meereswolf no longer has a black outline on a light desktop.** Its cut-out had been stored
  with premultiplied colour under a straight-alpha flag, which left every soft fur edge too dark by
  its own alpha - mean border luminance 0.102 against fur at 0.352. The matte is now repaired
  reproducibly (measure the background off the transparent pixels, erode two pixels, divide the
  colour back out, re-feather, lift what a second background grey left behind) and the border sits
  at 0.378, matching the fur it belongs to. The creature also carries a contact shadow in light
  mode, because a white wolf on a white desktop is only 2.7:1 whatever the edge does - that part
  needs a new source image, and `ui/pet/scripts/README.md` states what one has to provide.
- **Eleven of the Meereswolf's twelve frames were the same photograph.** `speaking-0` was
  byte-identical to `idle`, `thinking-0` to `thinking-2`, and `blink` was the idle frame dimmed by
  3 %, so the pet's "blink" read as a monitor flicker and its "sleeping" had both eyes wide open.
  They are gone, and the manifest now advertises only the one drawing that exists; every state it
  used to claim is produced by the rig instead.
- `security.pin_required_for_security_changes` does something. It was declared in the configuration
  and read by no code at all. With a PIN configured, a change that *relaxes* protection now has to
  carry it: leaving a stricter privacy mode, switching a capture device back on, or editing a
  `security.*` / `privacy.*` setting from the dashboard. Making Nox stricter never asks, so a
  forgotten PIN can never trap it in an open state.
- A broken audit chain no longer boots into normal operation. Verification is checked properly - the
  result used to be read with a default of "fine" - and a failure engages the kill switch, so Nox
  starts in safe mode, denies every action with a side effect, says so on screen, and needs the PIN
  to leave. Boot verifies forward from the last verified position instead of rescanning years of
  entries.
- A plugin can no longer take over the voice service. `worker.register` and `worker.ready` are
  restricted to spawned workers, and a worker may only claim the service its one-time token was
  issued for. Plugins also no longer receive raw transcripts, model responses, memory events or
  chat text over the event stream - the event boundary now matches the state boundary that was
  already in place.
- Only the process the supervisor actually spawned can claim the `core` role or send heartbeats.
  The control token is shared with the shell, so any holder of it could previously become the core
  connection, intercept the kill switch and keep the watchdog quiet with forged heartbeats. An
  unauthenticated connection now also has an authentication timeout and a frame budget.
- Permission checks and outbound requests no longer write to the database on the event loop. Audit
  entries are handed to one writer thread that preserves their order; nothing is dropped, and a
  full queue makes the caller write its own entry rather than losing it.
- The dashboard's stream page could never load. `stream.session.status` and `stream.funken.top`
  were registered for the UI roles but missing from a second, parallel allow-list that had to agree
  - so every call was refused before the handler ran. A handler's own roles are the authority now.
- A profile rule scoped to a directory is no longer bypassed by `..` in the target, and a temporary
  grant for project `a` no longer covers every name starting with `a`.
- A PIN lockout survives a restart. The counter lived in memory only, so restarting the core - which
  the supervisor does on request - reset it after five attempts.
- When Argon2 is unavailable, Nox says so at startup and in the PIN error instead of reporting
  "wrong PIN" for a PIN that may well be right.
- `[::1]` and other IPv6 entries in an allow-list are parsed correctly instead of being read as host
  `::` port `1` and silently matching nothing. An unparsable entry is now rejected when the
  configuration is read.
- Nested values in an audit entry are redacted at every level; a secret one level down used to be
  stored verbatim.
- `GET /health` no longer discloses the vault path to unauthenticated local processes, and reports
  whether the session token file could be restricted to the current account.
- The kill switch is audited before its stop hooks run, so a failing hook cannot cost the record
  that the kill happened; the report says when it is incomplete.
- `nox voice` says why it is unavailable instead of vanishing from the command list, and a failing
  Twitch token refresh is logged and reported as limited instead of retrying silently forever.
- `nox rl calibrate` stores its calibration with the rest of Nox's data instead of in a fifth,
  hard-coded location under the home directory.
- The supervisor no longer blocks its own event loop for up to two seconds while terminating a
  process tree, and no longer raises when a process exits while it is being killed.
- A client can no longer grow the hub's inbound event queue without limit, a request that fails
  inside the hub is always answered instead of leaving the caller to time out, and the hub keeps a
  reference to its own background tasks.

- Screenshot capture in creative apps no longer proceeds when the active security profile cannot
  be read: an unreadable security engine is refused, with the reason, instead of being treated as
  "the Work profile is not active". The same rule now applies to the creative-app mode switch.
- Memory embeddings are only requested through the egress guard. Without a guard, the embedding
  provider is not built at all and the `memory.embeddings` health check reports `unavailable` with
  the reason; note text never leaves the process unguarded, and search falls back to full-text.
- A `/privacy` command from a paired phone now reports what actually happened: a privacy switch
  that failed answers "Privatsphäre-Modus nicht geändert" instead of a mode the system never
  entered.
- A failed security-profile switch on entering or leaving Rocket League mode is logged and named
  in the `system.mode_changed` reason ("security profile unchanged") instead of being swallowed
  while the mode change claims the game profile is in force.
- `rl.callout` is published only for a callout the user actually heard. A missing or failing
  speaker is logged; it no longer produces a transparency entry with a measured latency for audio
  nobody played.
- `listening_mode: ptt_only` now keeps the capture device closed until push-to-talk is held, and
  closes it again on release, instead of holding an open microphone stream (and the operating
  system's microphone indicator) for the whole session and discarding the frames.
- A failing microphone capture loop is reported: the voice pipeline's new capture health check
  says `unavailable` with the reason instead of leaving the pipeline permanently deaf while it
  still reports itself as running.
- Every `tts.speak` ends in exactly one terminal event. A playback error outside the expected set,
  and a say-task that dies in the worker, now emit `tts.finished {ok: false, reason}` instead of
  leaving the caller waiting forever.
- Barge-in is no longer lost in the moment between `tts.started` and playback, and a `tts.stop`
  that arrives while an utterance is still queued now cancels that utterance instead of being
  cleared when it finally starts.
- A plugin secret is refused when the access cannot be written to the audit chain, instead of
  being handed out with no trace.
- A plugin worker no longer inherits the core's entire environment; it gets a minimal, explicit
  set (interpreter, home and temp directories, and the two `NOX_*` variables).
- A plugin's own `src` directory is appended to `sys.path` instead of prepended, so a plugin
  shipping `src/asyncio.py` or `src/nox/` can no longer shadow the standard library or the core.
- The Rocket League plugin's kill-switch handler closes the capture gate and requires an explicit
  resume; cancelling the capture loops alone let the next `game.detected` restart capture without
  any new consent.
- A failed coding-session run keeps its captured stderr instead of cancelling the reader, and a
  CLI process that survives `kill()` is logged with its pid rather than leaked silently.
- The OBS, Twitch and Telegram clients log connection failures (the first of a streak and every
  attempt at the backoff ceiling). A wrong password no longer retries forever in complete silence.
- The Telegram client no longer chains the original httpx exception, whose message carries the bot
  token in the request URL, into the error it raises.
- The AI router's fallback event names the providers left *after* the failed one, instead of
  offering the provider that just failed as its own fallback.
- The degraded-mode service ignores its own `system.level` announcement instead of relying on a
  constructor argument not to list it.
- A note written while the first vault scan is still running is no longer deleted from the index
  again: the scan's pruning pass now only removes entries the index already held when it started.
- A sensor whose poll raises keeps polling and reports itself as `limited` through the new
  `sensors` health check, instead of ending its task in silence while the status tool serves a
  frozen sample as if it were live.
- `nox.settings.layers.write_user_config` — the one writer behind `config.set` and `nox onboard` —
  round-trips the User layer through `ruamel.yaml` instead of `yaml.safe_dump`: comments, key
  order and quoting style survive a settings change, and only the keys in the patch change. What
  is written stays plain YAML; every reader still parses it with `yaml.safe_load`. A `user.yaml`
  that does not parse now raises `UserConfigError` and is left untouched instead of being quietly
  replaced by a fresh document. New core dependency `ruamel.yaml` (MIT).
- The Stage 1 HUD `_recognize_loop` (`plugins/rl/src/nox_plugin_rl/plugin.py`) captured the
  screen on a timer regardless of privacy state, unlike Stage 2's `_vision_loop`, which already
  stops while a privacy zone is active or `privacy.capture.screen` is off. New
  `nox.rl.capture_gate.CaptureGate`: a `privacy.capture_changed`-driven gate (reusing
  `PrivacyService.effective_capture()`'s `screen` boolean - already accounts for
  zone/mode/capture-flag/panic/safe-mode) meant to back both loops so neither hand-rolls its own
  privacy check; logs `rl.capture_paused reason=...` / `rl.capture_resumed` exactly once per
  transition and guarantees a paused loop grabs no frame at all via `maybe_capture()`.
- `ProactiveService.__init__` used `store or NotificationStore(...)`; since `NotificationStore`
  defines `__len__`, a caller-supplied store that was still empty (0 records) was falsy and got
  replaced with a fresh, unrelated in-memory store - notably `nox.proactive.install.install`'s
  now-db-backed store right after boot. Fixed to an explicit `is not None` check.
- Supervisor counted missed heartbeats from the moment it spawned the core, so a cold boot
  (20-40 s of imports and index work) looked like a hang: it asked for a graceful restart before
  the core had even connected. Accounting now starts with the core's first heartbeat and never
  before a boot grace of 90 s has passed (`SupervisorSettings.boot_grace_s`, read from
  `supervisor.boot_grace_s` when the config schema carries it); inside the grace only the hard
  liveness check applies (process exited -> restart).
- `sup.kill mode=restart` (the watchdog's graceful restart request) engaged the kill switch: Nox
  ended up in safe mode with the voice worker terminated and nothing restarted. A restart request
  is now a clean shutdown (exit 0) that the supervisor answers by respawning the core; kill switch,
  panic and `mode=safe_mode` are unchanged.
- Boot blocked the event loop for ~10 s (extension modules imported synchronously - `rl` pulls in
  OpenCV - and the `pm` extension indexed the whole vault inline), so no heartbeat could go out.
  Extension modules are imported in a worker thread, the pm index runs as a background task
  (`pm` health reports `limited` until it finishes), the database is opened off the loop, and the
  supervisor client now starts before any of it.
- First vault scan embedded one chunk per Ollama request; chunks are now batched per note (at most
  32 per request) and the sqlite-vec upserts run off the loop.
- `ai.providers` could exceed the UI's 10 s request timeout because it probes every provider live
  (`claude_code` alone may take 15 s), leaving the dashboard's provider card empty while health
  showed the same providers: the probe now has a 3 s budget and falls back to the health service's
  last observation instead of returning nothing.
- Core froze after `core.started`: the memory vault scan blocked the event loop — one fresh SSL
  context (~250 ms of CA-bundle loading) per embedding request, and no yield at all on already
  indexed notes. Heartbeats stopped, the supervisor restart-looped the core into safe mode.
  Now: one shared SSL context per process (`nox.security.egress.shared_ssl_context`), the
  memory extension's Ollama client goes through the egress guard like the chat provider,
  and the indexer yields after every chunk and note.
- Voice worker died on a single 5 s handshake timeout while the core was still booting; it now
  retries with backoff for up to 60 s.
- Shell stayed offline for the whole session once the first bridge connect failed, and could
  not follow a supervisor-restarted core (stale session token). It now re-reads the runtime
  files, retries every 3 s, drops a bridge after two failed pings, and reloads the pet page.
- `pm` extension refused to start because `Epics/Epics Overview.md` (a map note) was
  parsed as a work item; only files matching the project's own work-item naming pattern are
  parsed as work items now.
- `nox doctor` warns when the venv runs on Microsoft-Store Python (virtualized `%APPDATA%`,
  the cause of `token_acl_failed`).
- First voice turn deadlocked the worker connection (hub delivered the worker's event inline,
  the orchestrator awaited LLM + TTS inside the handler, TTS waited for `tts.finished` from the
  blocked socket): voice turns run as a task, the hub pumps inbound events per client off the
  receive loop, the worker reconnects and re-registers, the core forgets a dropped worker, the
  shell reloads the pet page when the session token changed.

## [0.2.0] - 2026-09-14

Stream companion: Twitch chat, OBS scene control, and the Funken viewer-loyalty system, on top of
the v0.1 walking skeleton.

### Added
- Plugin runtime: manifest-validated worker processes, tool registry/executor, per-plugin scoped
  egress guard (ADR-012/ADR-013).
- OBS Studio plugin (obs-websocket v5 over loopback): read-only status/scene inventory, one
  confirmed scene switch, a privacy-scene safety action, a read-only preflight check — no
  scene/source-delete or stream-stop tool exists at all.
- Twitch plugin (IRC over TLS): chat responder, moderation gate, rate limiting.
- Stream data model, event types, and the Funken ledger (viewer currency/loyalty).
- Stream session service, Funken booking, dashboard Stream page.

### Fixed
- IPC client fix (stream bot core changeset).

## [0.1.0] - 2026-09-11

v0.1 walking skeleton: the first end-to-end run of Nox's core process, security layer, IPC hub,
AI router, voice worker, supervisor, and desktop shell/dashboard UIs.

### Added
- Core process lifecycle, config layering (Defaults → User → Profile → Runtime Override,
  ADR-010), event bus, state manager, health checks.
- Security layer: permission engine, privacy modes/zones, kill switch, audit log
  (hash-chained), secrets store (`keyring`-backed), profiles.
- Local IPC hub (WebSocket, versioned, per-client tokens, role-based).
- AI provider abstraction and router (Claude Code, Ollama, a deterministic rules fallback) with a
  degradation chain.
- Voice worker: local speech-to-text (faster-whisper) and text-to-speech (Piper), push-to-talk and
  wake-word support.
- Supervisor: watchdog, kill-switch hotkey path independent of the core process.
- PySide6 desktop shell (pet window, tray, hotkeys) and the initial React/TypeScript pet renderer
  and dashboard.
- `nox` CLI (`core`, `shell`, `supervisor`, `dev`, `doctor`, `secrets set/delete/check`).

### Security
- Graceful supervisor shutdown, speech gate (no unsolicited speech in private modes), typed chat
  stream, pet variant scaffolding.

## [0.0.0] - 2026-09-09

Repository foundation: package layout, `config/defaults.yaml`, and the interface contracts other
modules build against (`events.py`, `state.py`, `model.py`, `protocol.py`, `base.py`). No running
product yet.

No tags exist yet: the links below used to point at commit hashes from the pre-publication
history, which 404 on the public repository (#29) - they now use the tag-based form
`docs/PUBLISHING.md`'s squashed-snapshot publish is expected to create tags for
(item 16 of `docs/RELEASE_CHECKLIST.md`), even though those tags do not exist yet either; both
`v0.1.0` and `v0.2.0` get an actual release tag at first publish, `v0.0.0` ("Repository
foundation") predates the tagging process and never gets one, hence the single-tag link shape
below instead of a compare for it and for `v0.1.0` (nothing tagged to compare either against).

[Unreleased]: https://github.com/Crackxsy/nox/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/Crackxsy/nox/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Crackxsy/nox/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Crackxsy/nox/releases/tag/v0.3.0
[0.2.0]: https://github.com/Crackxsy/nox/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Crackxsy/nox/releases/tag/v0.1.0
[0.0.0]: https://github.com/Crackxsy/nox/releases/tag/v0.0.0
