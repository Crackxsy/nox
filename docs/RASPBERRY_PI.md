# Nox on a Raspberry Pi (or any Linux server)

Nox's core can run as a server: always on, quiet, in a corner of the flat, on a Raspberry Pi or any
64-bit Linux machine. Your PC, laptop, phone and tablet then share one Nox - the same memory,
reminders and calendar - instead of each having its own.

> **Deutsch:** [`RASPBERRY_PI.de.md`](RASPBERRY_PI.de.md) ist dieselbe Anleitung auf Deutsch.

## What you need

| | |
| --- | --- |
| Hardware | **Raspberry Pi 4 or 5 with 2 GB RAM or more** (4 GB recommended), or any 64-bit Linux machine (ARM64 or x86-64). A Pi 3, 400 or Zero 2 W boots it too, but with 1 GB or less it is tight and untested. Prefer an SSD or a high-endurance SD card: Nox writes its database often. |
| System | **Raspberry Pi OS 64-bit** (Bookworm or newer), Debian 12+, Ubuntu 22.04+. A 32-bit system is refused with that reason. |
| Network | The Pi in the same home network as your other devices. |

Python, the dependencies and - for a release - the dashboard come with the installer. No Node.js,
no compiler.
The installer also adds `bubblewrap` and `python3` from the system's packages: Nox runs commands,
skills and MCP servers only inside that sandbox (see "The command sandbox" below).

## Install

On the Pi, in a terminal (or over SSH):

```bash
curl -fsSL https://github.com/Crackxsy/nox/releases/latest/download/install-linux.sh | sudo bash
```

> **Not available yet:** no published release carries `install-linux.sh` (the latest, 0.5.0, has no
> assets), so this command works only once a release is cut with it. Until then, from a checkout of
> this repository that you trust: `sudo env NOX_SOURCE="$PWD" bash scripts/install-linux.sh` (how CI
> installs it; the header of the script explains the options). **From a checkout there is no
> dashboard:** the core runs, but the prebuilt dashboard package exists only for a release, so the
> dashboard shows a notice page. The installer has no option to build it on the Pi; there is no
> simpler way than a release.

### Checked install (recommended)

The short command above runs whatever it downloads. This one first checks that the download is
what the project's release key signed, and starts the installer only then. Paste it as a whole:

<!-- checked-install -->
```bash
(
  set -eu
  cd "$(mktemp -d)"
  base=https://github.com/Crackxsy/nox/releases/latest/download
  curl -fsSLO "$base/install-linux.sh" -O "$base/release-manifest.json" -O "$base/release-manifest.json.sig"
  printf -- '-----BEGIN PUBLIC KEY-----\n%s\n-----END PUBLIC KEY-----\n' 'MCowBQYDK2VwAyEAU+qRJ6vGP2JUXp8PFHXGKDjtD1yDmPAZj1Y7n7xth+o=' > nox.pub
  python3 -I -c 'import base64,json; open("sig.bin","wb").write(base64.b64decode(json.load(open("release-manifest.json.sig"))["signature"]))'
  openssl pkeyutl -verify -pubin -inkey nox.pub -rawin -in release-manifest.json -sigfile sig.bin
  python3 -I -c 'import hashlib,json; a={x["name"]:x["sha256"] for x in json.load(open("release-manifest.json"))["assets"]}; a.get("install-linux.sh")==hashlib.sha256(open("install-linux.sh","rb").read()).hexdigest() or exit("STOP: install-linux.sh is not the file the release key signed")'
  sudo bash install-linux.sh
)
```

It prints `Signature Verified Successfully` and then the installer starts. If it stops earlier,
nothing was installed: do not run the downloaded file. The key in the command is the release
signing key `306d7c114db7e216`. It is printed here and in
[`trusted_keys.py`](../src/nox/release/trusted_keys.py), not taken from the release, so changed
release files alone cannot pass. It does not protect against somebody who can change both the
repository and the release; if in doubt, compare the key with an older copy of this page. To read
the script before it runs, replace the last line with `less "$PWD/install-linux.sh"`.

The `install-linux.sh.sha256` file next to the script only catches a damaged download. Once
installed, the installer and `nox update` check the signed `release-manifest.json` by themselves
and refuse a release that was altered or not signed, and an older release offered as an update
([Signed releases](RELEASES.md)).

The script prints each step and ends with **"Nox is running"** once the service answers. From
then on it starts by itself after every reboot. It installs the newest release that runs on Linux
(v0.6.0 or later); once installed, `nox update <version>` picks another one. The installer and the
`nox` command speak German when the system language is German (`LANG`, `LC_ALL` or `LC_MESSAGES`
starting with `de`) and English otherwise; `NOX_LANG=de|en` overrides that, given after `sudo`,
which passes on `LANG` and `LC_*` but not `NOX_LANG`: `curl ... | sudo NOX_LANG=en bash`.

What it does, and nothing else:

- creates a system user `nox` without a login shell;
- puts the program in `/opt/nox` (read-only to that user) and its data in `/var/lib/nox`;
- installs Python 3.13 and the dependencies through [uv](https://docs.astral.sh/uv/) from prebuilt
  packages only, inside `/opt/nox` - the system Python is left alone and nothing is compiled;
- downloads the prebuilt dashboard for that release and refuses it unless its SHA-256 matches and it
  contains nothing but the two dashboard folders;
- installs the systemd service `nox` (`installer/linux/nox.service`), which may only write to
  `/var/lib/nox` and use the network, and the short command `nox`.

## First steps

```bash
nox claude-login   # the AI behind Nox (recommended) - see below
nox onboard        # your name, a PIN, and the services you want to connect
nox doctor         # an honest report of what works and what does not
```

`nox` on the Pi always acts on the service's data, from any account that may use `sudo`.
`nox onboard` restarts the service at the end, so your answers apply at once.

### The AI behind it

Nox answers with the best backend it can reach: Claude Code, then a local Ollama model, then
simple built-in rules. On a Pi, **Claude Code** is the one to use - the Pi only forwards, the
thinking happens at Anthropic. `nox claude-login` installs it for the service user and starts the
login: type `/login`, open the link it shows on your phone or PC, paste the code back, then `/exit`
and `sudo systemctl restart nox`.

`nox claude-login` runs Anthropic's official installer (`claude.ai/install.sh`, over HTTPS) as
the `nox` user, so Claude Code lives next to Nox's data and nowhere else.

A local model through Ollama runs on a Pi 5 with 8 GB, but answers take many seconds. It is
optional and not set up by the installer. If you want it:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:4b-instruct   # the model Nox asks for by default (about 2.5 GB)
```

Nox finds a local Ollama by itself (`127.0.0.1:11434`) and uses it when Claude Code is not
available - no setting needed. That model was chosen by measurement: it drives Nox's tools in 3 of
4 tries, where smaller ones tend to answer in prose instead of acting
([`LOCAL_MODELS.md`](LOCAL_MODELS.md)). A smaller model such as `qwen3:1.7b` is faster on a Pi but
acts less reliably; to use it anyway, set `ai.providers.ollama.model: "qwen3:1.7b"` in `user.yaml`.
`nox doctor` says whether the model Nox wants is there.

## Day to day

| | |
| --- | --- |
| Is it running? | `systemctl status nox` |
| What is it doing? | `journalctl -u nox -f` |
| Health check | `nox doctor` |
| Where are its files? | `nox where` |
| Settings | `sudo nano /var/lib/nox/user.yaml`, then `sudo systemctl restart nox` |
| Is there a new version? | `nox doctor` (last line) |
| Pair a phone, tablet or PC | `nox pair` |
| Start again after a stop or panic | `nox resume` |
| Update | `nox update` |

**A stop stays until you lift it**, also across a restart. On the Pi there is no tray: run
`nox resume` in a terminal or over SSH (`ssh -t` for a one-line command). After a panic or a
security stop it asks for the PIN. A phone or tablet can stop Nox, never start it again. Forgot
the PIN? `sudo systemctl stop nox`, then `nox pin reset`, then `sudo systemctl start nox`.
Removing or resetting the PIN also switches off network access, so the dashboard is gone from your
other devices. To open it again: `nox pin set`, then set `ipc: / lan: / enabled: true` in
`/var/lib/nox/user.yaml` and run `sudo systemctl restart nox`.

**Updates can be undone.** Every version is a complete folder of its own under
`/opt/nox/releases`, and `/opt/nox/current` points at the one that runs. `nox update` builds the new
version there while the old one keeps running; only then does it stop Nox briefly, save
`/var/lib/nox` as a snapshot in `/var/backups/nox` (the last five are kept; program caches and
Nox's own database backups are left out), switch to the new version and start it. If the new version does not answer, the installer
switches back and restores the data from that snapshot by itself. The snapshot holds your secrets
too and is readable by root only.

### Undoing an update

| | |
| --- | --- |
| Version **and** data back to before the last update | `nox rollback` |
| Which snapshots exist | `nox snapshots` |
| Only the data of one snapshot back | `nox restore <file name>` |

Restoring never writes over the current data: they are moved aside to
`/var/lib/nox.vor-wiederherstellung-<time>` first - so whatever came after the update is still
there - and the command tells you so. Delete that folder once everything works; `nox update` lists
any that are left. `nox rollback` goes back exactly one step; after that there is no further step
back, so it can never put the same old data back twice. For the same reason there is no
`nox rollback` after a `nox restore`. `nox restore` accepts only snapshots Nox itself made in
`/var/backups/nox` and refuses any other file.

`nox update` runs the installer of the version it installs - taken from that version's git tree,
the very code about to be installed - so a fix to the installer itself applies to the very update
that brings it. Once the release key is set up, the running version first checks the new
release's signed manifest with its own `nox release verify` - the new installer runs only if that
passes - and a release older than the newest one already installed needs
`nox update <version> --allow-downgrade` ([Signed releases](RELEASES.md)). An installation from a
branch (`nox update develop`) stays on that branch with a plain `nox update` instead of falling
back to the older last release.

**Time zone.** Reminders and the calendar follow the Pi's clock. Raspberry Pi OS Lite often starts
in UTC; the installer warns about it. In Germany: `sudo timedatectl set-timezone Europe/Berlin`.

## Reaching it from your other devices

The installer turns network access on: phones, tablets and PCs in your home network open the
dashboard once they are paired, and only then.

```bash
nox pair            # prints a QR code and a link; scan it with the new device's camera
```

The browser warns once, because Nox has a certificate of its own. That is expected; to be sure,
show the certificate in the browser and compare the first characters of its SHA-256 fingerprint
with the one `nox pair` prints, then continue. Installing Nox's certificate authority on a device
removes the warning for good and lets you add Nox to the home screen; the dashboard's **Devices**
tab shows how. A paired device may do everything day to day but change how Nox is set up; pairing
or removing other devices, and allowing anything at high risk, needs the security PIN there - so
set one (`nox onboard` asks for it) if devices should do that.

Every paired device sees everything the dashboard shows - the chat, the audit trail, clips. In a
household with children, pair the adults' devices only for now.

```bash
nox devices                 # the paired devices
nox unpair Tablet          # remove one (by name or id) - a lost phone, say
```

Give the Pi a fixed address in the router (a DHCP reservation): with a new address, paired devices
no longer find it. Details and troubleshooting: [`NETWORK_ACCESS.md`](NETWORK_ACCESS.md).

Firewall: with `ufw` active, `sudo ufw allow 47843/tcp`.

## Secrets without a desktop

On Windows, tokens and passwords go into the Windows Credential Manager. A Pi without a desktop has
no such keyring, so Nox keeps them in `/var/lib/nox/secrets.json`, readable by the `nox` user only -
the same protection an SSH key has on that machine. `nox where` and `nox doctor` say which one is
in use. Once an installation has chosen, it stays with that choice: if a keyring it used is missing
one day, Nox reports it and refuses PIN-protected changes instead of quietly starting over with an
empty file. `security.secret_store: keyring | file` in `user.yaml` forces either. Switching moves nothing:
secrets already stored stay where they are, a PIN set before looks unset afterwards, and
`nox where` warns about exactly that.

Plugins run as the same `nox` user and can therefore read the same files - Nox's plugin boundary is
a permission check on every call, not an operating-system sandbox. Install plugins you trust.

## The command sandbox

Commands Nox runs for you (and skills, MCP servers) are confined with bubblewrap: read-only
system, one writable work folder, no access to `/var/lib/nox`. They have **no network** unless
they declare it - and then they reach only Nox's egress proxy, which never lets them into your
home network, to the Pi itself or to Home Assistant. Memory and process ceilings come from the
service's own cgroup. `journalctl -u nox | grep sandbox.linux_ready` shows what this machine
enforces (`ceiling=cgroup egress=True` is the full set).

If Nox reports the sandbox as unavailable, the kernel does not allow unprivileged user
namespaces (`sysctl kernel.unprivileged_userns_clone` must be 1 where it exists), or - on Ubuntu
23.10 and newer - AppArmor restricts them. There the installer leaves the system's `bwrap` as
restricted as it was and installs a copy, `/usr/lib/nox/bwrap`, that only the `nox` user can run,
with an AppArmor profile (`/etc/apparmor.d/nox-bwrap`) for that path alone; whatever runs inside
the sandbox gets no capabilities and no further user namespaces (bwrap's own `--disable-userns`). An apt hook keeps the copy
identical to the `bubblewrap` package; if it ever differs, Nox refuses to run commands until the
installer is run again. Raspberry Pi OS and Debian need none of this.

## What runs where

The Pi is the shared brain; device-specific things stay on the device they belong to.

| | On the Pi | On your Windows PC |
| --- | --- | --- |
| Conversation, memory, reminders, calendar, smart home, plans | ✓ | ✓ |
| Dashboard from every device in the network | ✓ (paired devices, above) | ✓ (paired devices; off by default) |
| The pet window and global hotkeys | – (no screen) | ✓ |
| Windows, programs, typing into a window | – | ✓ |
| Speaking and listening | planned (a USB microphone and speaker) | ✓ |
| Twitch, OBS, Rocket League coach | – (they belong on the streaming PC) | ✓ |

## Uninstall

One command; the data stays:

```bash
sudo bash /opt/nox/current/scripts/install-linux.sh --uninstall
```

It removes the service, the program in `/opt/nox` and the `nox` command; installing again finds
your data. To delete your data too (memory, vault, secrets, update snapshots and the service
user), add `--delete-data`:

```bash
sudo bash /opt/nox/current/scripts/install-linux.sh --uninstall --delete-data
```

Already removed without it? The script in `/opt/nox` is gone then, but a copy stays for this:

```bash
sudo bash /var/backups/nox/uninstall.sh --uninstall --delete-data
```

A version whose script does not know `--uninstall` yet is removed by hand:

```bash
sudo systemctl disable --now nox
sudo rm /etc/systemd/system/nox.service /usr/local/bin/nox
sudo rm -r /opt/nox            # the program
sudo rm -r /var/lib/nox        # your data: memory, settings, secrets - only if you mean it
sudo rm -r /var/backups/nox    # the update snapshots
sudo userdel nox
sudo apparmor_parser -R /etc/apparmor.d/nox-bwrap 2>/dev/null   # only on Ubuntu, if the installer added it
sudo rm -rf /etc/apparmor.d/nox-bwrap /etc/apt/apt.conf.d/99nox-bwrap /usr/lib/nox
```

Only the two lines marked as data delete anything of yours. They are listed separately on purpose.
