# Privacy statement

This document describes, in plain language, what Nox captures, what it stores, what ever leaves
your device, and how you control all of that. It is derived from and must stay consistent with the
project's threat model and privacy rules in [`SECURITY.md`](SECURITY.md) - if the two ever
disagree, one of them has a bug; please open an issue.

**No telemetry.** Nox sends nothing to its developer or anyone else automatically. The only
outbound network connections Nox ever makes are to providers and integrations *you* configured
(your AI provider, your Twitch/OBS/Telegram, your local Ollama) — every one of them is visible in
the dashboard.

## What is captured

Depending on what you enabled at onboarding (`nox onboard`) or later:

- **Microphone audio** — with push-to-talk (the default) the microphone is only listened to while
  you hold the key. With hands-free listening switched on it listens all the time: there is no
  trained model for the word "Nox" yet, so every stretch of speech is turned into text on this
  computer and only then checked for "Nox". Raw audio is never stored (see "What is stored"
  below). A new installation keeps the microphone off until you say yes - in the first start, in
  Settings or in `nox onboard`; an installation that has run before keeps what it had.
- **Microphone on a Nox node (voice satellite)** — only after you switch it on twice: on that
  device and for it in the dashboard. Its `mode` is `auto` by default: with a screen that is
  push-to-talk; without a screen (a headless Pi has no key to hold) the microphone stays open and
  listens for the word "Nox" all the time. Speech is turned into text on that device, audio never
  leaves it, and only what was said to Nox by name is sent to your Nox.
- **Screen / HUD** — only for features that need it (e.g. Rocket League observation), and never
  while a privacy zone is active (see below).
- **Camera** — off by default; only if you explicitly enable it.
- **Game state (Rocket League)** — screen/HUD capture, your replay files, and whether the game
  process is running. There is no game-audio capture and no recording of your keyboard or mouse for
  this feature. Nox never sends input to the game. This is a hard, code-level boundary, not a
  setting: no file in the codebase may import an input-synthesis or process-memory API for a game
  window, and CI fails the build if one ever appears.
- **Twitch chat / stream events** — only if you connected Twitch at onboarding.
- **What is playing** (Windows) — only when you ask for it (or the model does, to answer you):
  status, title, artist, album and app name of the current media session, as the player or web page
  reports them. The answer is part of the conversation like any other: stored with it, and a later
  turn can send it to the cloud model if the privacy mode allows one. Nox treats these texts as
  untrusted. In panic and safe mode no title is read out. Privacy zones do not apply to this query:
  it asks the system's media controls, not a window.

A **capture indicator** in the desktop shell always shows the true mic/screen/camera state. It
cannot be hidden or disabled by configuration.

## What is stored, and for how long

- **Transcripts** (from voice) — kept locally, subject to a retention window (7 days by default,
  configurable) — never uploaded anywhere except as part of a request to whichever AI provider you
  chose, under the rules below.
- **Logs** — local, JSON-structured, filtered for personally-identifying content and secrets
  before being written, rotated (14 days by default). Masked are secrets, e-mail addresses, IBANs,
  phone numbers, IP addresses, street addresses and your account name in paths; times, dates,
  version numbers and this computer's own loopback address stay. The filter works by patterns, so
  it does not catch everything, a person's name in a sentence for example.
  Errors are written a second time into `*.errors.log` (at most two files of 128 KB each per
  process). These do not expire by date: newer errors push older ones out. The dashboard
  (Settings, System, "Recent errors") shows only their time, module, event name and kind of error.
- **Rocket League data** — match events are kept 180 days and matches 365 days
  (`rl.retention.events_days`, `rl.retention.matches_days`), on-screen detections 6 hours
  (`rl.vision.detections_retain_hours`). What has expired is deleted at the start and every hour.
- **Protocol of the phone bridge** — one line per message and what became of it, kept 30 days and
  at most 5,000 lines. Of senders that are not paired, 20 messages an hour are written down (at
  most 500 lines); the rest are only counted.
- **Facts about you** — short sentences Nox picks up from conversations, kept until you delete
  them (Settings › About you). The learning switch beside them (`memory.capture_enabled`) takes
  effect at once; off, nothing new is noted on its own, while "remember this" still works.
- **Memory / vault notes** — local files in your chosen vault folder, meant to be yours: readable,
  portable, and never written to while a privacy zone is active for the thing being discussed.
- **The database** (`nox.db`, SQLite, in the `database` folder of the data folder) — conversation
  turns, the facts Nox has learned about you, reminders, the audit log, paired devices and the
  data of the integrations you use (Twitch viewers and chat events, Rocket League matches, clips).
  The raw text of conversation turns is kept 7 days by default (`privacy.retention.raw_transcripts_days`),
  Twitch chat text likewise (`stream.chat.retain_raw_text_days`). `0` keeps none: the text of a turn
  is not written at all, and Nox follows the conversation in memory until it stops. `null`
  ("forever" in the dashboard) keeps it without a time limit. Switching to `0` removes nothing that
  was stored before - neither turns without an expiry (under `null`, or under `0` in earlier
  versions, when it still meant "no expiry") nor turns whose days run out: while `0` is set and you
  have not decided, the hourly cleanup leaves all of them alone. Nox says once that they are there,
  the health page counts them, and only `nox transcripts forget-older` (it asks first) removes them -
  all stored turns; it refuses while `0` is only the fallback for a broken settings file;
  after that the cleanup works as before.
- **Raw audio is never persisted**, in any mode, at any privacy level. Only the transcript (if
  transcription is enabled) is kept, under the retention window above.
- **Secrets** (API keys, OAuth tokens, passwords for Twitch/OBS/Telegram, calendar addresses) — the
  Windows Credential Manager (the macOS Keychain or a desktop Linux keyring on those systems).
  Never a config file you edit, never a log line, never included in a prompt sent to an AI
  provider. The one exception is a Linux server without a desktop session, which has no keyring:
  there Nox keeps them in `secrets.json` in its data folder, readable by the `nox` user only (see
  [`RASPBERRY_PI.md`](RASPBERRY_PI.md#secrets-without-a-desktop)); `nox where` says which store a
  machine uses.
- **Audit log** — a local, tamper-evident (hash-chained) record of security-relevant events
  (mode/privacy changes, kill switch, permission decisions, config changes, tool executions with
  side effects, memory deletions, plugin lifecycle). The audit log itself never contains secrets
  or raw private content.

### Backups

Nox copies its database into the `backups` folder of the data folder (`paths.backups_dir`): once a
day and before an update changes the database format. A backup holds what the database holds -
conversations, learned facts, reminders, the audit log, pairings, integration data - and is just as
unencrypted. A zip next to it holds the vault, `user.yaml` and your own profiles
(`backup.include_files: false` leaves them out); it is rotated and purged together with the
database copy. Two exceptions for the last complete zip: rotation by number does not delete it,
and it outlives its 14 days while no newer zip holds the vault at all (the vault's drive is
missing, or no newer zip could be written); `nox backup status` then names it. When newer zips
hold the vault and only leave single files out (a link, too large, unreadable), the 14 days apply.
Hidden folders, clips and secrets are not in it. A folder you unpack it into with
`nox backup files` is yours to delete. Each copy is readable by
your account only: on Windows its access list names only your account (inheritance removed), on
Linux and macOS its file mode is 0600; a backup folder Nox creates gets the same treatment (0700).
If that cannot be set - a `paths.backups_dir` on a drive without permissions, such as a FAT32 or
exFAT USB stick - no backup is made and the health page says why; set `backup.enabled: false` to
update without one there. A folder you created yourself keeps its own permissions; only the copies
in it are restricted. Damaged databases Nox sets aside are restricted the same way where the drive
allows it (otherwise they keep the database folder's protection, which they had before). While a
copy is made nothing of the database is written outside the backup folder - not even to the
system's temporary folder.

- **What you delete leaves the backups after a while, not at once.** A backup made after a
  deletion does not contain the deleted rows (its search indexes are rebuilt and the file is
  compacted). Backups made before are deleted by rotation: at most 7 are kept
  (`backup.keep_count`) and none older than 14 days (`backup.max_age_days`). With automatic backups
  on, the newest copy and the three newest ones Nox made by itself (never more than `keep_count`)
  stay past that age until newer ones take their place, so a long pause does not leave a single
  state to go back to; something you delete is therefore gone from the backups after about 14 days
  of Nox running. With `backup.enabled: false` no newer copy follows, so every copy Nox made
  expires after 14 days, the newest too. It can stay longer in the last complete zip while no newer
  one holds the vault (see above), in the newest backup you made yourself and in the two cases
  below.
- **The newest backup you made yourself** (`nox backup create`) is never deleted by rotation,
  with automatic backups on or off. It still holds what you delete later, until you make a newer
  one or delete it: the dashboard (Settings, privacy, with your PIN) and `nox backup purge` delete
  the copies at any time.
- **A recovery notice Nox cannot read** (`database/recovery.json`) pauses backups and rotation: it
  may say that the current database is only a stand-in. `nox backup acknowledge` keeps the file
  aside and resumes them. The copy before an update is still made.
- **Safe mode:** while Nox runs in safe mode on an empty stand-in database (the real one was lost
  or damaged beyond repair), it makes and deletes no backups, so that nothing displaces the last
  good copy. This ends when you restore or leave safe mode.
- **Forgetting everything** includes the backups: `nox backup purge --damaged` deletes all of them
  and the set-aside databases at once; so does "delete backups" in the dashboard.
- **A damaged database is never deleted.** It is moved to `database/damaged/` and stays there until
  you delete it (`nox backup purge --damaged`, or by hand). It may hold anything the database held.
- **Restoring does not bring back what you deleted.** Nox notes each deletion - which table, which
  row and when, never the content (for a Twitch viewer, and for what was noted about one, their
  numeric user ID is part of it) - in the database, in every later backup and in
  `database/deletions.json`, and applies the notes to the copy before it takes the database's place.
  This covers conversations, learned facts, tasks, stream chat and viewers, cancelled reminders,
  withdrawn watchers and a deleted history. What Nox removes by itself - text and viewers past their
  expiry date, old fired reminders and notifications - is not noted, so a wrong computer clock
  cannot delete from your good backups; an older backup can bring such rows back, and the next
  cleanup removes what has expired again. A `deletions.json` that cannot be read is kept aside,
  never written over. So restoring is no way to get back something deleted by mistake. It does not
  cover deletions made before the first backup of a Nox version that keeps these notes, a change to
  a row (an edited fact comes back as it was), or files (the vault and your settings are not
  restored). Device pairings, node certificates, open pairing codes, recording consents and
  remembered permissions in the restored copy are revoked, so access you withdrew does not come
  back.
- **`user.yaml` copies:** before Nox changes your settings file it keeps up to ten earlier versions
  in `config-backups/` beside it.

### What is *not* protected at rest

Nox does **not** encrypt what it stores. The database (conversations, learned facts, reminders,
audit log), the logs, the clips, `personality.md` and your vault are ordinary files, and anyone who
can read the data folder can read them - including a copy of that folder in a backup, in cloud
sync or on a disk that was not erased. What protects them today is the operating system:

- **Windows:** the data folder lives in your user profile, whose default permissions keep other
  non-administrator accounts out. An administrator, someone using your unlocked session and a
  backup of your profile are not kept out. Turn on **BitLocker / device encryption** if the PC can
  be lost or stolen.
- **Linux server / Raspberry Pi:** the data folder (`/var/lib/nox`) belongs to the `nox` user with
  mode 0700, and the update snapshots in `/var/backups/nox` are readable by root only. A removed SD
  card or disk is readable on any other machine; use full-disk encryption (LUKS) if that matters.
- **The home network's keys** - the private keys of Nox's own certificate authority and of its
  HTTPS server (`ca.key`, `server.key`, in the `tls` folder; used when other devices open the dashboard) - are
  PEM files without a passphrase, readable by the owner only. Whoever can read the data folder
  can impersonate `.local` names and private addresses to the devices that installed the
  authority; treat a copy of it accordingly.
- **Secrets** are the exception where an OS keyring exists: the Credential Manager, Keychain or
  keyring encrypts them for your account. The audit log is tamper-*evident* (hash-chained), not
  confidential.

Encrypting the database itself is not built. Keep the vault out of a cloud folder you do not trust,
and treat the data folder like your documents.

## What ever leaves your device, and under what conditions

- **Nothing, unless you chose a cloud AI provider** (e.g. Claude Code). In that case, the portion
  of a conversation/request relevant to answering it is sent to that provider under its own terms
  — Nox does not add a second destination. A local model is asked first; the cloud gets the hard
  turns, what you ask it for by name, and what no local model answers.
- **Every cloud call is recorded** in the audit log: time, reason, model, size and kind of cost.
  No prompt, no answer, no picture. It is kept like other network records.
- **Cloud vision** (if/when a vision feature is enabled) only sends a screenshot to a cloud
  provider in **FULL** privacy mode, and never while a privacy zone is active for that window.
- **Local-only providers** (Ollama) never leave the machine, in any privacy mode.
- **Stream integrations** (Twitch IRC, OBS websocket) talk only to the endpoints you configured,
  over the connections you set up — never proxied through a third party Nox controls.
- In **PRIVATE** and **OFFLINE** modes, only an explicit allow-list of loopback (same-machine)
  services can be reached at all (Ollama by default, plus e.g. the OBS websocket in the stream
  profile) — everything else, including other loopback ports, is denied and logged in the audit
  trail.

### Voice: what reaches the speech recogniser

Nox defaults to `voice.stt.listening_mode: ptt_only`: the microphone is opened only while
push-to-talk is held, so nothing is captured unless you ask for it. With `continuous`,
microphone audio passes a local wake-word gate. A trained acoustic model for "Nox" would sort
speech out before it is transcribed; none exists yet, so every segment is transcribed on this
computer and its text checked for "Nox". What does not pass is dropped without becoming an event.
Short segments are also checked by the voice kill-phrase watchdog, and those transcripts are
discarded the same way.

Speech without the wake word or the key reaches a language model - a cloud one in the privacy
modes that allow it - only as a follow-up: the one sentence that starts within
`voice.stt.conversation_window_s` (default 8 s) after Nox has answered what you said, five in a
row at most. Nox does not recognise who is speaking, so this can be somebody else in the room.
Such a sentence is therefore treated as outside content, not as yours: it runs no spoken command
(only presets marked `from_satellites`), tools may only read on this computer, the conversation
counts as untrusted content for that turn and no facts are learned from it. Claude Code is started
without its own web search for such a sentence, in a session of its own (so the answer takes
longer), and later requests with the name do not get the sentence back as history. `conversation_window_s: 0` switches the window off.

## Captions under the desktop pet

The pet page never receives the words Nox says: its mouth follows a loudness number. The one
exception is the setting *Captions under the figure* (`pet.subtitles`), **off by default**. Switched
on, the core sends the pet page the sentence Nox is saying, as one event only the pet page may
receive. It is only Nox's own sentences, only those routed to both outputs, with secret values,
e-mail addresses and user names in paths masked. Speech meant for your headphones alone is
captioned only if you also switch on *Captions for headphone answers too*
(`pet.subtitles_private`, off by default): the figure is visible in screen shares and recordings,
and Nox cannot tell whether one is running unless it is its own stream. Nothing
is shown, and a caption already up is taken down at once, in private mode, in the PRIVATE privacy
mode, while Nox is muted or stopped, in stream mode or while a stream is live, while any game runs
or a program owns the screen. The stream overlay never receives it. Nothing is stored.

## Stream guard

While others may be watching - OBS or your Twitch channel reports a stream, or the mode is
`stream`; when Nox cannot tell, it assumes so - everything Nox is about to say, the chat lines it
is about to send, and the text a model wants to put into an OBS source, caption or event are
checked on your machine first. No model and no network are involved. While no stream is live, only
real secrets (passwords, keys, tokens) are held back from chat; links, names and numbers pass.

It looks for passwords, keys and tokens (also "the password is ..." when a value follows), e-mail
addresses (also spelled "at ... dot"), IBANs, phone numbers (also in number words or digit by digit,
when they begin like one or a word such as "number" announces them), IP and street addresses, user
names in file paths, your computer's account name inside a path, text spelled out letter by letter
behind a word such as "code" or "name", and full names: your display name if it has two words or
more, names Nox has noted about you after words such as "sister" or "is called", and the ones you
list:

```yaml
stream:
  guard:
    private_names: ["Erika Mustermann", "Beispielmann"]
```

Speech and chat are also read without their markup, because the voice drops it and viewers read
past it.

A link is not a secret because it is long. Held are a link with a secret parameter (`token=`,
`key=`, ...), a password, a known key format (Discord webhooks, Streamlabs and StreamElements
widget addresses, Twitch stream keys), a mail address, phone number, address, IP address or name.

In an OBS request every setting, setting name and number is read, addresses also percent-decoded
and CSS escapes resolved. Not read are absolute paths in OBS's own file settings and the ids of
cameras, microphones and monitors. On air a call is refused when it holds a `data:` or
`javascript:` address, an `@import` from anywhere but Google Fonts, an address with tabs or line
breaks, or a number of nine digits or more that is neither a colour nor a time.

A place that can be pointed at is replaced by "hidden" in speech; otherwise the sentence is not
said. A chat line or an OBS call is not sent at all. A silent note on your screen says which kind of
thing was held back, never the thing itself. Calendar and reminder lists, like notes, memory and
files, are closed to the model on air.

**What it cannot do.** It is a net, not a promise. It does not recognise: a name it was never told,
a first name or nickname alone, private things in ordinary words ("I am at the doctor on Friday"), a
spelling alphabet, something spelled out with nothing announcing it, a number with neither a leading
zero nor a word announcing it, one dictated two digits at a time, numbers run together into one
word, number words of other languages than German and English, a secret with neither a typical shape
nor a word announcing it, a password that reads like a remark about one ("wrong", "secret"), a key
inside the path of a link to a service it does not know. When a value is split over two sentences,
the first half has been said by the time the second is held back. It does not decode HTML entities
or base64, does not see what a script or style builds on a page, and does not read files or web
pages a source loads. It does not look at pictures or sound: what your screen, camera and microphone
send to OBS is not touched, and a text you put into OBS yourself, or one set before the stream
began, stays as it is. Steps of a preset you wrote are run as they are, and what Nox types on your
computer or in its browser is not checked. The Twitch plugin's own second check knows only the
names in your configuration. A reminder or notice of Nox's own is said on air unless it holds one
of the things above.

**How Nox knows that you are live.** The Twitch plugin asks the core for every chat line and takes
no answer for yes. After a start the Twitch channel counts as live until Twitch has answered, for
about twenty seconds at most; if Twitch cannot be asked by then, only OBS and the stream mode
count until it answers. A stream that OBS starts while Nox is not running is known once the OBS
plugin is connected. A stream that ends while Nox is not running can leave its session open: Nox
then counts as live until the next stream ends.

## Privacy modes

| Mode | What changes |
|---|---|
| **FULL** | Cloud AI and cloud vision allowed (screenshots to cloud only outside privacy zones). |
| **BALANCED** (default) | Cloud AI allowed for conversation; more capture/egress constrained than FULL. |
| **PRIVATE** | Cloud providers denied; only allow-listed loopback services reachable. |
| **OFFLINE** | No network egress at all, including loopback services not on the allow-list. |

Switching to a *more* private mode (e.g. FULL → PRIVATE) is always immediate, no confirmation.
Switching back toward FULL always asks you to confirm first — Nox never silently becomes less
private.

**Your choice survives a restart.** The mode you picked, a capture device you switched off and
private mode are kept in `privacy.json` in the data folder. At the next start the stricter of that
file and your configuration applies, so the file can never open anything the configuration closes.
A file that cannot be read counts as the strictest state (offline, private mode, nothing captured)
until you choose again. The dashboard says so, with the way out, until a new choice of yours is saved; Nox also
speaks it at the start when voice is ready. A choice that cannot
be written still applies, you are told, and the next start takes the strictest state. Panic switches
to offline; that too stays, also after Resume and a restart, until you choose another level.

## Work mode

The mode **Work** (dashboard, or said to this computer: "Arbeitsmodus" / "work mode") puts the
`work` profile in force. While it is, the cloud is closed for the conversation as well as for
tools: only the local model answers, and neither the conversation nor facts from it are stored.
Because nothing is stored, a follow-up question does not know the answer before it. The mode and
its profile survive a restart. Leaving it ("Arbeitsmodus aus" said on its own, or another mode in the dashboard)
opens both again; what was said in work mode is not there to be sent anywhere. The `offline`
profile closes the cloud for the conversation in the same way. Without a local model Nox can only
answer its built-in commands in work mode.

A cloud answer under way when `work` or `offline` takes over is interrupted, as in private mode.
Only you lift the two: by voice, in the dashboard or with your own preset's phrase or button. A
starting game or stream, a scheduled preset or a model running a preset changes nothing about them.
The same goes for words that may not be yours, such as chat while Nox controls a paired PC. While a
game runs, the local model stays off the graphics card, in work mode too.

## Chat mood

With `stream.twitch.chat_mood` (off unless you turn it on) the Twitch plugin checks whether several
viewers are cheering. For that it holds, in memory and for half a minute, who wrote and whether it
was cheering. What it passes on is the word "hype": no name, no text, nothing is stored.

## Private mode

Private mode is a switch you turn on for one conversation. While it is on, Nox uses **local
providers only** and **saves nothing**. It is one meaning, not a second `private`: while the switch
is on, Nox runs as in the privacy mode PRIVATE (called "local only" in the tray), and on top of
that it keeps the conversation out of the history, the audit log and the log. When you switch it
off, the mode you chose before applies again. In OFFLINE it changes nothing about the network, and
it grants Nox nothing in any mode: permissions, confirmations, kill and panic work as always.

**Switching.** Only you can, in two ways: say it to this computer's microphone (the whole sentence,
for example "Nox, privat" / "Nox, privat aus", or "Nox, private mode" / "Nox, private mode off"),
or use the privacy menu of the dashboard on this computer. Typed chat, a paired device, the phone
bridge, stream chat, a room satellite, the model and tools cannot switch it. It stays on across a
restart until you end it (the conversation itself is forgotten). Choosing the level BALANCED or FULL in the dashboard, or with the hotkey, while it is on
ends it. A sentence that only mentions it ("what is private mode?") switches nothing; Nox says how
to switch it and does not ask a model.

**Ending it needs no PIN.** Anyone at this computer's microphone can say "Nox, privat aus", even
when a PIN protects relaxing the privacy mode. That is deliberate: private mode never gives Nox
more rights, it only withholds the cloud and saving. The end is audited.

**While it is on, Nox does not save:**

- what you say and what it answers (no conversation history on disk). The running conversation is
  kept in memory and forgotten when you switch the mode off or Nox stops;
- facts learned from the conversation, new memories (also ones typed on the dashboard), or notes
  in the vault inbox;
- through its own tools that keep words: reminders, project stories, learned skills, plans,
  watchers, self-extension proposals, clip tags and file writes are refused;
- free text in the audit log: that an action ran, which one and how it was decided is still
  recorded; the target and other free text show as `<private>`;
- free text in the log of the Nox core: event names and numbers stay, other values show as
  `<private>`.

**Not covered:**

- **No cloud, and no silent way back to it.** A cloud model, a web search or fetch and any other
  request that would carry the conversation off this computer is refused while the mode is on.
  Local providers (Ollama, local speech models) stay allowed. If none answers, Nox says so and
  does not ask a cloud model instead; start Ollama or switch the mode off. Speech recognition and
  speech output run locally in every setting.
- Programs outside the Nox core keep what they keep: a local model server (Ollama), MCP servers
  on this computer, plugins and their tools. The Claude command line is not used while the mode
  is on.
- The logs of Nox's worker and plugin processes are not filtered.
- A tool that acts with your words, such as typing into a window, still does; that program may
  save them.
- Stream chat from viewers is stored as usual.
- Whatever was said or saved before you switched the mode on stays; so do backups of it.
- The operating system (swap file, crash dumps).

## Privacy zones

You can mark apps/windows (by process name or title pattern) as zones Nox should never look at —
banking, password managers, email, private chats, personal documents, and Discord are zoned by
default. While a zone is the foreground window: no capture, no screenshot, no clipboard read, and
no memory write referencing it. Zone detection happens locally (it only looks at the foreground
window's title/process name) and that detection itself never leaves the machine.

You can add your own programs and words from window titles under Settings › Privacy and security,
or as entries in `privacy.zones`. Adding needs no PIN; taking a zone away needs it when a PIN is
set.

## Screenshots and camera pictures

Both are off until you turn them on (`privacy.capture.screen`, `privacy.capture.camera`). What
happens to a picture depends on who takes it.

- **This computer** (`screen.capture`, `camera.snapshot`, browser screenshots): on Windows,
  `screen.capture` blanks every visible window that belongs to a zone, not only the foreground one.
  On Linux the other windows are not detected yet, so close them before you allow a screenshot.
  The pictures are kept in a folder that Nox restricts to your account before each picture; if
  that does not work (a drive without permissions, for example), the picture is not taken or not
  kept, and the request fails. While Nox runs, pictures older than one hour are deleted, also with
  these tools switched off; what was left when Nox stopped goes at the next start. With the tools
  on, you can ask Nox to show or delete them (`captures.list`, `captures.delete`). Nox only removes
  files it named itself, and it does not use a captures folder that is a symlink or junction.
- **A paired device** (a screen or camera picture taken on another computer): **zones are not
  blanked.** The core checks its privacy mode and capture switches, the device shows a notice, and
  the whole screen is sent to the core, where it is kept and deleted like a local capture.
- **Creative apps** (screenshots the creative extension asks for): **zones are not blanked**; only
  the creative app's own window is checked against the zones. The picture shows the whole main
  screen. It is saved under `runtime/creative/screenshots/`, is **not** deleted after an hour, and
  `captures.list` and `captures.delete` do not cover it. Delete those files yourself.

## Window titles

Nox looks at the title of the window in front to recognise privacy zones. The database keeps the
last 200 snapshots of Nox's state, and a snapshot holds that title and the program's name. The
title is left empty while a zone is in front. In PRIVATE and OFFLINE (private mode and panic
included) no title is kept: switching to them empties the current one and removes the titles from
all older snapshots, overwriting them on disk (while another program is reading the database, the
overwriting is tried again with a later write). A stop (kill switch) empties the current title
within about a second; older snapshots keep theirs unless the mode is PRIVATE or OFFLINE.

Changing the privacy zones does the same to the current title and the older snapshots, because a
title taken before may belong to a new zone.

This covers what Nox records on its own. A title that became part of a conversation or of a tool's
record is stored as described under "What is stored". Backups made before the switch keep the
titles until they are rotated out (see [Backups](#backups)).

## How to inspect or delete your data

- **Where everything is:** `nox where` prints the data folder and how secrets are stored on this
  machine. By default the data folder is `%APPDATA%\Nox` on Windows and `/var/lib/nox` on the Linux
  server (`~/.local/share/Nox` for a plain Linux user); `paths.data_dir` moves it.
- **Vault**: it is a folder of plain files you already own — open it in any editor, or delete
  individual notes yourself. Nox never deletes vault content silently. **Careful:** unless you
  chose another place at onboarding, the vault is the `vault` folder *inside* the data folder, and
  deleting the data folder deletes it too. Check `nox where`, and copy the vault out first.
- **What Nox learned about you**: Settings → *Was Nox über dich weiß* lists every fact and lets you
  forget each one; nothing is learned while the privacy mode forbids memory writes. A forgotten fact
  is not learned again from later conversations: Nox keeps a digest of it, not its text. Entering it
  yourself, confirming it or asking Nox to remember it brings it back.
- **Transcripts, logs, cache, database, clips, models**: all under the data folder - the
  `database`, `index`, `logs`, `cache`, `backups`, `data` (clips) and `models` subfolders, with
  `personality.md` and your `user.yaml` next to them. Logs and raw transcripts expire on their own
  (14 and 7 days by default). To delete everything Nox keeps, stop Nox and delete the data folder
  (vault moved out first, see above): that also removes your settings, the audit log, the pairings
  and the downloaded voice models (about 400 MB to fetch again), and Nox starts as new.
- **Uninstalling (Windows)** asks whether to keep or remove the data; keeping is the default, and a
  silent uninstall keeps it. Removing deletes what Nox made - settings, memory, backups, logs,
  models and its entries in the Credential Manager - and never the vault, the clips or files Nox
  does not know. Folders you moved outside the data folder lose only the database and backup files.
- **Nox's own browser** (the `browser.*` tools) keeps cookies, cache and site storage in
  `browser/profile` under Nox's home. Ask Nox how much that is (`browserdata.size`) or to delete it
  (`browserdata.delete`, confirmed every time). Your own browser is never touched.
- **Removed self-built skills** are moved to `skills/.trash` in the data folder, which keeps the
  last 20. Delete that folder to be rid of them.
- **Database backups:** see [Backups](#backups) above. Deleting the data folder removes them,
  unless you moved `paths.backups_dir` elsewhere - then run `nox backup purge --damaged` first.
- **Update snapshots** (Linux server): `/var/backups/nox` holds a compressed copy of the data folder from
  before each update (the last five) - without the voice models, runtime files, caches and Nox's
  own database backups, but with the database and the secrets. They expire only by number, so
  delete them as well (`sudo rm -r /var/backups/nox`) if you wipe the data or want something gone.
- **Paired devices** see everything the dashboard shows; remove one with `nox unpair <name>` or in
  the dashboard's Devices tab ([`NETWORK_ACCESS.md`](NETWORK_ACCESS.md)).
- **Secrets**: `nox secrets delete <name>`, or remove them directly from Windows Credential
  Manager (entries of the service `nox`). Deleting the data folder does **not** remove secrets
  that live in the Credential Manager.
- **Audit log (history)**: inspectable from the dashboard. Deleting it there requires your PIN (it
  is a security control, not a convenience feature). What remains is the entry saying that it was
  deleted, the state of the kill switch and hashes that keep the chain checkable - no content.
  Existing backups still hold the old entries until they expire, unless you delete them in the same
  step; restoring one removes them again.

## Your home

Smart-home control talks to **one** address: the Home Assistant instance you configured
(`home.host` / `home.port`). There is no vendor cloud, no manufacturer account and no bridge
service anywhere in this feature, and no third-party smart-home library in the codebase: the
plugin speaks Home Assistant's documented WebSocket API directly, and the "Verbindung testen"
button is one REST request from the core through the same egress guard as everything else.

**What is read.** States are read on demand: when you open the Zuhause page, when you give a
command, and when Nox answers a question that needs them. On top of that the plugin subscribes to
exactly one Home Assistant event type, `state_changed`, so the page can show a light that someone
switched by hand. Only an allow-list of attributes ever leaves Home Assistant (brightness, target
temperature, volume level, device class and similar); a media player's `media_title` — what someone
is watching — is not on it.

**What is never read.** Home Assistant's `person` and `device_tracker` domains, which say who is
home and where a phone is, are filtered out entirely. So are `lock`, `alarm_control_panel` and
`valve`, and any `cover` that reports itself as a garage, gate or door — those are a safety
boundary as well as a privacy one (see below).

**What is stored.** Nothing. No state of your home is written into the vault, into the memory
index, into the audit log's details, or into a prompt sent to an AI provider — unless you asked a
question that needs it, in which case the entities involved are part of that one request and are
not kept afterwards. The live event stream is ephemeral: it reaches the open dashboard page and is
never persisted.

**Privacy modes cut the connection.** PRIVATE and OFFLINE mean "nothing leaves this machine except
allow-listed local services", and smart-home control is not an exception to that. The plugin
refuses to connect in those modes — in code, before any socket is opened — and reports itself
`unavailable` with that reason. This holds even for a Home Assistant on loopback, which the egress
guard alone would let through.

**The hard boundary.** Nox has no tool for a door lock, an alarm panel, a water or gas valve, or a
garage door. Those entities never appear in a listing and naming one explicitly is refused with a
logged reason. A cover that reports no device class, and every switch, is judged by its id, all its
names and its room: one containing a word part for a door, gate, garage, lock, valve or alarm is
not listed either. This is deliberately too strict ("Store" contains "tor"). Without a readable
registry or without any name, such a device is not listed at all. It is enforced in `src/nox/home/boundary.py` and in the plugin that uses it, not by
an instruction in a prompt: a control a text field can talk its way past is not a control.

**Short commands.** A sentence that is matched without a model (`home.command`, and what you say
or type to Nox yourself - never a satellite, a follow-up without the name or a turn Nox treats as
untrusted) moves lights, media
players and thermostats, a switch only if it reports the device class `outlet`, and a cover only if
it reports `awning`, `blind`, `curtain`, `shade` or `shutter` and its name says so too ("Rollo",
"Markise"). Every other switch, cover or scene is left to the normal way through the chat, where the
permission rules apply; "alle" leaves it out and says how many. To release one for short commands,
add its entity id to `home.quick_targets`. A release never covers a door, gate, garage or lock. A
light whose name or id reads like a gate relay is left out too ("Garagenlicht" is a lamp). For a
cover that is clearly a blind, "Terrassentür" and "Balkontür" only say where it hangs.

Such a sentence is only acted on when all of it is understood: names word for word (a number
included), no word left over ("nicht", "vielleicht", "gleich", a time), and a number only as a
plain target ("auf 21 Grad", not "um 5 Grad"). Anything else goes to the model.

**Which rooms.** `home.areas_allowed` limits Nox to the rooms you name (empty = every room):
what is in another room, or in none, is not listed, read or switched. `home.roomless_allowed`
releases single entries without a room, such as scenes. It is checked in the plugin worker before
a service call is built, so it is a real restriction rather than a hint to the model.

**Devices you mark.** A device on `home.never_bulk` (a freezer, a router) is only switched when it
is named alone, and no scene or group takes it along. A light or switch on `home.relays` is wired
to something unknown: no short command, scene or group moves it, and a light among them is switched
with `home.switch`, which asks. A cover without a device class is not moved until you name it in
`home.blind_covers`; stopping it always works.

**Sensors that warn.** A smoke, gas, carbon monoxide or water sensor that goes off becomes a
notice on screen and, unless Nox is muted, is said aloud, also in quiet hours, with the room's name,
and again every 30 minutes while it stays on.
This works only while Nox is connected (not in private or offline mode) and only for rooms
`home.areas_allowed` lets Nox see. It never replaces the detector's own alarm.

**The connection.** Towards another computer Nox uses TLS, also when `home.tls` is off. The access
token and every command cross your network unencrypted only when you enter that computer's address
as `home.cleartext_host`; a changed `home.host` needs a new entry. Nox then says so in the
connection test. While clear text is not allowed and no connection comes up, the connection test
and the status Nox gives when asked name that setting. A Home Assistant on this computer needs
neither.

## Questions this document does not answer on its own

For *why* each of these controls exists and how it is technically enforced (not just described),
see `SECURITY.md`. If anything in this statement seems to conflict
with Nox's actual behavior, please open a GitHub issue — see the support policy in `README.md`.

## The one host Nox is allowed to reach out of the box

The shipped network allow-list (`security.egress_allowlist` in `config/defaults.yaml`) contains a
single entry: `id.twitch.tv:443`, Twitch's OAuth endpoint. It is there so that connecting your
Twitch account is a button ("log in with Twitch") instead of a copy-pasted token, and it is only
ever contacted when *you* start or renew that login — Nox never talks to it on its own. It is
blocked in privacy mode PRIVATE and OFFLINE like every other non-local host, and the "offline",
"work" and "rocket_league" profiles do not include it at all. If you never connect Twitch, nothing
is ever sent there. Everything else Nox may reach comes from the profile you are in (e.g. the
Twitch chat server in the "stream" and "rocket_league" profiles, the Telegram bot only once you enable the Mobile
Companion), and each of those is listed in that profile's file.

## Your personality file

Nox's character is a plain Markdown file in your data folder, `personality.md`, created from a
neutral default on first start. It is yours: edit it in the dashboard or in any editor, or delete
it to get the default back. It is part of every system prompt, so treat it the way you would treat
anything else you tell Nox — do not put passwords or data about other people in it.
