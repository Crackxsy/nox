# Installing Nox 0.6.0 on Windows

*Deutsch: [`INSTALL_WINDOWS.de.md`](INSTALL_WINDOWS.de.md)*

This page is written for people who do not program. It is for the release **v0.6.0**. The download
exists only once that release has been published: if the release page below is not there, or has
no `Nox-Setup-0.6.0.exe`, there is nothing to install yet.

**Please know before you start:** Nox is pre-1.0. The installer is **not code-signed**, and the
project has no record of it being tried by hand on a fresh Windows PC. It is built, installed,
installed over itself and uninstalled by an automatic test on a rented test machine.

## What you need

- Windows 11 (64-bit) and a few gigabytes of free disk space.
- An internet connection for the download and for the voice files.
- Something for Nox to think with, otherwise it only gives fixed answers: either a Claude account
  with the [Claude Code](https://claude.com/claude-code) program signed in, or
  [Ollama](https://ollama.com) with a model on your own PC ([`LOCAL_MODELS.md`](LOCAL_MODELS.md)).
- A microphone if you want to talk to it.

You do **not** need Python, Git or Node.js.

## 1. Download

1. Open <https://github.com/Crackxsy/nox/releases/tag/v0.6.0>.
2. Under **Assets**, download `Nox-Setup-0.6.0.exe` and `Nox-Setup-0.6.0.exe.sha256`.

Download it from this page only.

## 2. Check the file

Press the Windows key, type `PowerShell`, press Enter, paste this line and press Enter:

```powershell
Get-FileHash "$env:USERPROFILE\Downloads\Nox-Setup-0.6.0.exe" -Algorithm SHA256
```

Open the `.sha256` file with Notepad. The long row of letters and digits there must be the same as
the one under **Hash** (upper or lower case does not matter). If it differs, delete the file and do
not run it.

This shows that the file arrived complete. It does not prove who made it: whoever could replace
the file on the release page could replace the checksum too.

## 3. Install

1. Double-click `Nox-Setup-0.6.0.exe`.
2. Windows may say **"Windows protected your PC"**, because the file is not signed. If it is the
   file you checked above, choose **More info**, then **Run anyway**. On a PC with *Smart App
   Control* switched on, Windows can block it without offering a way through; this installer then
   cannot be used on that PC. Do not switch protection off for it unless you know what that means.
3. Read the license page and continue.
4. Choose **Run Nox on this PC**. (The other choice is for a second computer that joins a Nox you
   already have, see [`NODES.md`](NODES.md).)
5. Keep the suggested boxes. Windows asks **once** for administrator rights: that adds firewall
   rules which keep commands run by Nox away from your home network. You may say no; Nox still
   installs.
6. Finish.

## 4. First start

Start **Nox** from the Start menu. A figure appears on the desktop, an icon next to the clock, and
on the first start the dashboard opens in your browser. It asks for a name, how private Nox should
be, what it can think with, and whether to download the voice (about 400 MB) and speech
recognition. Every step can be skipped and changed later.

Later, open the dashboard with a click on the Nox icon next to the clock. A bookmark does not work.

**Stop everything at once:** press `Ctrl+Alt+Shift+K`.

## If something goes wrong

| What you see | What to do |
| --- | --- |
| Nothing happens after starting | Look at `%LOCALAPPDATA%\Nox\startup-error.log` (paste that into the Explorer address bar). |
| Your antivirus removed a file | *Windows Security → Virus & threat protection → Protection history.* |
| Nox only says hello and the time | No model is reachable: sign in to Claude Code, or start Ollama. |
| Nox does not hear you | *Settings → Privacy & security → Microphone*: switch on **Let desktop apps access your microphone**. |
| You had Nox 0.5.0 or older installed from a self-built installer | Uninstall it first. That version does not start. |

## Updating and removing

There is no automatic update on Windows: run the newer installer over the old one.

To remove Nox: *Settings → Apps → Installed apps → Nox → Uninstall*. It asks whether to remove
Nox's data (by default in `%APPDATA%\Nox`) too; keeping it is the default, and your notes are never
removed. If you delete the folder yourself, look inside first, because the default notes folder lies
in there ([`PRIVACY.md`](PRIVACY.md)).

## For people who program

To run exactly this version from source, clone the tag instead of the development branch, then
follow [`GETTING_STARTED.md`](GETTING_STARTED.md) from step 1's setup script on:

```powershell
git clone --branch v0.6.0 https://github.com/Crackxsy/nox.git
```
