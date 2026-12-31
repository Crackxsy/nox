# Getting started

Nox on your machine in four steps. If something does not work, `nox doctor` is the first thing to
run - it checks the machine rather than guessing.

## 1. Install

**Not a programmer?** From release 0.6.0 on there is a Windows installer to download:
[`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md). It is unsigned and nobody has tried it by hand on a
clean machine. Until that release is published, and to work on Nox, install from source as below.
The Linux server (Raspberry Pi) and the nodes have their own guides:
[`docs/RASPBERRY_PI.md`](RASPBERRY_PI.md) and [`docs/NODES.md`](NODES.md).

This page is for the **Windows desktop companion**. You need:

- **Windows 11.** The desktop companion (pet window, hotkeys, window and program control) is
  Windows-only. The core alone can also run on Linux as a server, and other computers can join as
  nodes - the README's [Requirements](../README.md#requirements) list what runs where.
- **Python 3.13 from python.org** - *not* the Microsoft Store build, which sandboxes paths.
- **Node.js 20+**, to build the two web UIs the core serves.
- **A way for Nox to think**, or it can only give canned answers: the **Claude Code CLI** (needs a
  Claude account you sign in with) for cloud-grade reasoning, **Ollama** for a local model, or both.
  Without either, Nox falls back to a fixed rule set that greets you, tells the time and date,
  says who it is and reports its status - it says so, and it cannot hold a conversation or use
  tools. With Ollama, pull the model Nox expects: `ollama pull qwen3:4b-instruct`. Which model you
  use decides whether Nox can *act* or only talk - see [`docs/LOCAL_MODELS.md`](LOCAL_MODELS.md).

This gets the release **v0.6.0**. As long as that release is not published, its tag does not exist
and the command stops with `Remote branch v0.6.0 not found`; leave out `--branch v0.6.0` then, which
gets the development branch.

```powershell
git clone --branch v0.6.0 https://github.com/Crackxsy/nox.git
cd nox
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

It first checks that Python, Node.js 22 and npm are there and names what is missing before it
downloads anything. Then it installs the dependencies, builds both web UIs, runs the machine check
and puts a Nox shortcut on your desktop. It stops at the first failure, says which step failed and
where its log is, and speaks German on a German Windows. At the end it asks whether to start Nox -
only when somebody is at the console; `-NoStart`, `-NoShortcut` and `-NoVoice` leave those out.

By hand, if you would rather see each step:

```powershell
python -m pip install uv
uv sync --extra dev --extra shell --extra voice --extra voice-supertonic
cd ui\pet ; npm ci ; npm run build ; cd ..\..
cd ui\dashboard ; npm ci ; npm run build ; cd ..\..
```

The UIs have to be built: the core serves the built files, not a dev server. Forgetting this is the
usual reason for a pet window that renders nothing.

## 2. Check the machine

```powershell
.venv\Scripts\nox doctor
```

It reports Python, your configuration, the folders it will use, which AI backends are actually
reachable, and whether the speech extras are installed. Every line is a real check, not a guess: a
backend that is not there says so.

## 3. Set it up

```powershell
.venv\Scripts\nox onboard
```

The wizard asks for a name, a language, where your data and vault folders go, microphone and camera
consent (separately, and never silently), and which AI backend to use - probing both before you
choose. Every step is skippable and every answer can be changed by running it again.

It writes only to `%APPDATA%\Nox\user.yaml`. Secrets never go in there; they go to the Windows
Credential Manager (an owner-only `secrets.json` on a Linux server without a keyring), via
`nox secrets set <name>`.

## 4. Start it

```powershell
.venv\Scripts\nox supervisor
```

That is the real thing: the supervisor starts the core and the desktop shell, restarts the core if
it dies, and owns the kill switch. The pet appears. On the very first start the dashboard opens in
your browser by itself; later, right-click the Nox icon next to the clock and choose
**Open dashboard** (the address carries a session token, so a typed or bookmarked address does not
work). If the voice is not working, a notification and that icon's tooltip say so.

For development, `nox dev` runs the core and shell in one console without the supervisor - easier to
read, no restart-on-crash.

## A shortcut on your desktop

The installer offers one (ticked by default), and `scripts\setup.ps1` creates one for a source
checkout. After a setup by hand, make it yourself:

1. Right-click the desktop → **New** → **Shortcut**.
2. Target - adjust the path to your checkout:
   ```
   C:\Users\<you>\nox\.venv\Scripts\pythonw.exe -m nox.supervisor
   ```
   `pythonw.exe` rather than `python.exe`: no console window.
3. **Start in**: your checkout folder, e.g. `C:\Users\<you>\nox`.
4. Name it Nox.

To start it with Windows, put that same shortcut in
`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup` (press Win+R and type `shell:startup`).

## Removing a source checkout again

Quit Nox, then:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\uninstall.ps1
```

It removes the sandbox access rights, the desktop and autostart shortcuts that point into the
checkout, the Python environment and the built UIs. Your data in `%APPDATA%\Nox` stays; add
`-DeleteData` to delete it after a confirmation (the vault is never deleted, and an installed Nox
uses the same folder). The sandbox network rules of an installed Nox are removed by its own
uninstaller.

An installed copy from an installer built from any version up to and including 0.5.0 does not
start at all - see
"Repairing an installation that does not start" in `installer/README.md`.

## What to try first

- Say or type **"was kannst du gerade?"** - Nox answers from a catalogue, not from a guess, and it
  will tell you what it *cannot* do.
- Ask it for something it can see: **"welche fenster sind offen?"**
- Tell it something about yourself in passing - who your best friend is, what you are building -
  and ask a few minutes later: **"was weißt du über mich?"** Nox learns durable facts from
  conversation on its own; the list is under *Einstellungen → Was Nox über dich weiß*, where any
  fact can be forgotten.
- **"Erinner mich in zehn Minuten an den Tee."** It will say so when the time comes, and the
  reminder is on the Zuhause page under *Dein Tag* until then. Connect a calendar there
  (*Einstellungen → Integrationen → Kalender*) and **"was steht heute an?"** answers with your
  appointments.
- Give it a folder (`files.roots` in the settings) and ask **"was liegt in meinen Downloads?"**
- Ask for a picture of something: **"zeig mir den Speicherverbrauch als Balkendiagramm"** - it
  appears on the Board page.
- Shift-click the creature to give it a treat.

Nothing dangerous is on by default. There are no folders in `files.roots`, no presets, no
self-extension workspace - a fresh Nox can look at very little until you say otherwise, and it says
which setting to change when you ask for something it cannot reach.

## When something is wrong

| Symptom | First thing to check |
| --- | --- |
| It will not start | `nox doctor`. It names the missing piece. |
| The pet window is blank | The UIs were not built - step 1's `npm run build`, both of them. |
| No voice | The voice extras and their models: `python -m uv sync --extra dev --extra shell --extra voice --extra voice-supertonic` (name every extra you want to keep - `uv sync` removes the others), then `nox voice setup` and `nox doctor`. |
| Nox does not hear you | Windows has its own microphone switch, apart from Nox's consent: *Settings → Privacy & security → Microphone*, and **Let desktop apps access your microphone** must be on. `python -m nox.worker --service voice --selftest` tests devices and a short recording. |
| Nox only answers "hello", the time and its status | No model is reachable: neither the Claude Code CLI (signed in) nor Ollama (running, model pulled). `nox doctor` says which. |
| Windows or the antivirus blocks `python.exe` | The embedded or `.venv` Python is an unfamiliar, unsigned program started by another program, and security software can quarantine it. Look at *Windows Security → Virus & threat protection → Protection history*, restore it, or exclude the Nox folder if you trust your copy. The installer is unsigned too, so SmartScreen may ask: *More info → Run anyway* - but only for an installer you built yourself. |
| "no folder is configured" | That is the file boundary doing its job. Add one to `files.roots`. |
| "the coding plugin is not running" | Self-extension needs the coding profile. Switch to it. |

Logs are under your data folder (`%APPDATA%\Nox\logs` by default). They never contain secrets.
