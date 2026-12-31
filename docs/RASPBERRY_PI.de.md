# Nox auf einem Raspberry Pi (oder einem anderen Linux-Server)

Der Kern von Nox kann als Server laufen: immer an, leise, in einer Ecke der Wohnung, auf einem
Raspberry Pi oder einem anderen 64-Bit-Linux-Rechner. PC, Laptop, Handy und Tablet teilen sich dann
ein Nox – mit demselben Gedächtnis, denselben Erinnerungen und demselben Kalender –, statt dass jedes
Gerät sein eigenes hat.

> **Maßgeblich ist die englische Fassung:** [`RASPBERRY_PI.md`](RASPBERRY_PI.md). Diese Übersetzung wird im selben
> Pull Request mitgepflegt; weichen beide einmal voneinander ab, gilt die englische.

## Was du brauchst

| | |
| --- | --- |
| Hardware | **Raspberry Pi 4 oder 5 mit mindestens 2 GB RAM** (4 GB empfohlen) oder ein beliebiger 64-Bit-Linux-Rechner (ARM64 oder x86-64). Ein Pi 3, 400 oder Zero 2 W startet ihn auch, mit 1 GB oder weniger ist es aber knapp und nicht getestet. Besser eine SSD oder eine besonders haltbare SD-Karte: Nox schreibt oft in seine Datenbank. |
| System | **Raspberry Pi OS 64-bit** (Bookworm oder neuer), Debian 12+, Ubuntu 22.04+. Ein 32-Bit-System lehnt der Installer mit Begründung ab. |
| Netzwerk | Der Pi im selben Heimnetz wie deine anderen Geräte. |

Python, die Abhängigkeiten und – bei einem Release – das Dashboard bringt der Installer mit. Kein
Node.js, kein Compiler.
Dazu installiert er `bubblewrap` und `python3` aus den Systempaketen: Befehle, Skills und
MCP-Server führt Nox nur in dieser Sandbox aus (siehe „Die Befehls-Sandbox“ unten).

## Installieren

Auf dem Pi in einem Terminal (oder per SSH):

```bash
curl -fsSL https://github.com/Crackxsy/nox/releases/latest/download/install-linux.sh | sudo bash
```

> **Noch nicht verfügbar:** Kein veröffentlichtes Release enthält `install-linux.sh` (das neueste,
> 0.5.0, hat keine Dateien), der Befehl funktioniert also erst, wenn ein Release damit erstellt
> wird. Bis dahin aus einer Kopie dieses Repositorys, der du vertraust:
> `sudo env NOX_SOURCE="$PWD" bash scripts/install-linux.sh` (so installiert es die CI; der Kopf
> des Skripts erklärt die Optionen). **Aus einer Kopie gibt es kein Dashboard:** der Kern läuft, aber
> das fertige Dashboard-Paket gibt es nur für ein Release, das Dashboard zeigt deshalb eine
> Hinweisseite. Der Installer hat keine Option, es auf dem Pi zu bauen; einen einfacheren Weg als
> ein Release gibt es nicht.

### Geprüft installieren (empfohlen)

Der kurze Befehl oben führt aus, was auch immer er herunterlädt. Dieser hier prüft zuerst, ob der
Download wirklich mit dem Release-Schlüssel des Projekts signiert ist, und startet den Installer
nur dann. Als Ganzes einfügen:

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

Er zeigt `Signature Verified Successfully` und startet danach den Installer. Bricht er vorher ab,
wurde nichts installiert: die heruntergeladene Datei dann nicht ausführen. Der Schlüssel im Befehl
ist der Release-Schlüssel `306d7c114db7e216`. Er steht hier und in
[`trusted_keys.py`](../src/nox/release/trusted_keys.py) und stammt nicht aus dem Release, deshalb
reicht es nicht, nur die Release-Dateien auszutauschen. Gegen jemanden, der Repository und Release
zugleich ändern kann, hilft das nicht; im Zweifel den Schlüssel mit einer älteren Kopie dieser
Seite vergleichen. Wer das Skript vorher lesen will, ersetzt die letzte Zeile durch
`less "$PWD/install-linux.sh"`.

Die Datei `install-linux.sh.sha256` neben dem Skript erkennt nur einen beschädigten Download. Nach
der Installation prüfen Installer und `nox update` das signierte `release-manifest.json` selbst und
lehnen ein verändertes oder nicht signiertes Release ab, ebenso ein älteres, das als Update
angeboten wird ([Signierte Releases](RELEASES.md), englisch).

Das Skript zeigt jeden Schritt an und endet mit **„Nox läuft“**, sobald der Dienst antwortet. Ab
dann startet Nox nach jedem Neustart von selbst. Installiert wird die neueste Version, die unter
Linux läuft (ab v0.6.0); später wählt `nox update <version>` eine andere. Installer und
`nox`-Befehl sprechen Deutsch, wenn die Systemsprache Deutsch ist (`LANG`, `LC_ALL` oder
`LC_MESSAGES` beginnt mit `de`), sonst Englisch; `NOX_LANG=de|en` legt die Sprache fest – hinter
`sudo` angegeben, weil sudo `LANG` und `LC_*` weitergibt, `NOX_LANG` aber nicht:
`curl ... | sudo NOX_LANG=de bash`.

Was es tut, und sonst nichts:

- legt einen Systembenutzer `nox` ohne Anmelde-Shell an;
- legt das Programm nach `/opt/nox` (für diesen Benutzer nur lesbar) und seine Daten nach
  `/var/lib/nox`;
- installiert Python 3.13 und die Abhängigkeiten über [uv](https://docs.astral.sh/uv/), nur aus
  fertigen Paketen und nur in `/opt/nox` – das System-Python bleibt unberührt, nichts wird
  kompiliert;
- lädt das fertige Dashboard der Version herunter und lehnt es ab, wenn seine SHA-256-Prüfsumme
  nicht stimmt oder es mehr als die beiden Dashboard-Ordner enthält;
- richtet den systemd-Dienst `nox` ein (`installer/linux/nox.service`), der nur in `/var/lib/nox`
  schreiben und ins Netzwerk darf, und den Kurzbefehl `nox`.

## Erste Schritte

```bash
nox claude-login   # die KI hinter Nox (empfohlen) – siehe unten
nox onboard        # dein Name, eine PIN und die Dienste, die du verbinden willst
nox doctor         # ein ehrlicher Bericht, was geht und was nicht
```

`nox` arbeitet auf dem Pi immer mit den Daten des Dienstes, von jedem Konto aus, das `sudo` darf.
`nox onboard` startet den Dienst am Ende neu, damit deine Antworten sofort gelten.

### Die KI dahinter

Nox antwortet mit der besten KI, die er erreicht: Claude Code, dann ein lokales Modell über
Ollama, dann einfache eingebaute Regeln. Auf einem Pi ist **Claude Code** die richtige Wahl – der Pi
leitet nur weiter, gedacht wird bei Anthropic. `nox claude-login` installiert es für den Dienst und
startet die Anmeldung: `/login` eintippen, den angezeigten Link auf dem Handy oder PC öffnen, den
Code zurück ins Terminal kopieren, dann `/exit` und `sudo systemctl restart nox`.

`nox claude-login` führt den offiziellen Installer von Anthropic aus (`claude.ai/install.sh`, über
HTTPS), und zwar als Benutzer `nox` – Claude Code liegt dann neben den Daten von Nox und nirgends
sonst.

Ein lokales Modell über Ollama läuft auf einem Pi 5 mit 8 GB, braucht für eine Antwort aber viele
Sekunden. Es ist optional, der Installer richtet es nicht ein. Wenn du es willst:

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull qwen3:4b-instruct   # das Modell, das Nox von sich aus anfragt (etwa 2,5 GB)
```

Nox findet ein lokales Ollama von selbst (`127.0.0.1:11434`) und nutzt es, wenn Claude Code nicht
erreichbar ist – ohne weitere Einstellung. Das Modell wurde durch Messung ausgewählt: Es bedient die
Werkzeuge von Nox in 3 von 4 Versuchen, kleinere antworten eher mit Text, statt zu handeln
([`LOCAL_MODELS.md`](LOCAL_MODELS.md)). Ein kleineres wie `qwen3:1.7b` ist auf dem Pi schneller,
handelt aber unzuverlässiger; wer es trotzdem will, setzt `ai.providers.ollama.model: "qwen3:1.7b"`
in `user.yaml`. `nox doctor` sagt, ob das gewünschte Modell da ist.

## Im Alltag

| | |
| --- | --- |
| Läuft er? | `systemctl status nox` |
| Was tut er? | `journalctl -u nox -f` |
| Gesundheitsbericht | `nox doctor` |
| Wo liegen seine Dateien? | `nox where` |
| Einstellungen | `sudo nano /var/lib/nox/user.yaml`, danach `sudo systemctl restart nox` |
| Gibt es eine neue Version? | `nox doctor` (letzte Zeile) |
| Handy, Tablet oder PC koppeln | `nox pair` |
| Nach Stopp oder Panik wieder starten | `nox resume` |
| Update | `nox update` |

**Ein Stopp bleibt, bis du ihn aufhebst**, auch über einen Neustart. Auf dem Pi gibt es kein
Tray: `nox resume` in einem Terminal oder über SSH ausführen (bei einem Einzeiler `ssh -t`). Nach
einer Panik oder einem Sicherheits-Stopp fragt es nach der PIN. Ein Handy oder Tablet kann Nox
stoppen, aber nie wieder starten. PIN vergessen? `sudo systemctl stop nox`, dann
`nox pin reset`, dann `sudo systemctl start nox`.
Wird die PIN entfernt oder zurückgesetzt, geht auch der Netzwerkzugriff aus: Das Dashboard ist dann
auf deinen anderen Geräten weg. Wieder öffnen: `nox pin set`, dann `ipc: / lan: / enabled: true` in
`/var/lib/nox/user.yaml` eintragen und `sudo systemctl restart nox`.

**Updates lassen sich zurücknehmen.** Jede Version ist ein vollständiger eigener Ordner unter
`/opt/nox/releases`, und `/opt/nox/current` zeigt auf die, die läuft. `nox update` baut die neue
Version dort, während die alte weiterläuft; erst dann hält es Nox kurz an, sichert `/var/lib/nox`
als Schnappschuss nach `/var/backups/nox` (die letzten fünf bleiben, Programm-Zwischenspeicher
bleiben draußen), schaltet auf die neue Version um und startet sie. Antwortet die neue Version
nicht, schaltet der Installer von selbst zurück und holt die Daten aus diesem Schnappschuss. Der
Schnappschuss enthält auch deine Zugangsdaten und ist nur für root lesbar.

### Ein Update zurücknehmen

| | |
| --- | --- |
| Version **und** Daten zurück auf den Stand vor dem letzten Update | `nox rollback` |
| Welche Schnappschüsse es gibt | `nox snapshots` |
| Nur die Daten eines Schnappschusses zurück | `nox restore <dateiname>` |

Beim Wiederherstellen wird nie über die aktuellen Daten geschrieben: Sie werden vorher nach
`/var/lib/nox.vor-wiederherstellung-<zeit>` verschoben – was nach dem Update dazukam, ist also noch
da –, und der Befehl sagt dir das. Lösche den Ordner, sobald alles läuft; `nox update` zeigt an,
welche noch liegen. `nox rollback` geht genau einen Schritt zurück; danach gibt es keinen weiteren,
damit nie zweimal dieselben alten Daten zurückgespielt werden. Aus demselben Grund gibt es nach
einem `nox restore` kein `nox rollback` mehr. `nox restore` nimmt nur Schnappschüsse an, die Nox
selbst in `/var/backups/nox` angelegt hat, und lehnt jede andere Datei ab.

`nox update` benutzt den Installer der Version, die es installiert – aus deren Git-Stand, also aus
genau dem Code, der gleich installiert wird –, damit eine Korrektur am Installer schon bei dem
Update greift, das sie mitbringt. Ist der Release-Schlüssel eingerichtet, prüft die laufende Version
vorher mit ihrem eigenen `nox release verify` das signierte Manifest des neuen Release – nur wenn
das stimmt, läuft dessen Installer –, und eine Version, die älter ist als die neueste schon
installierte, braucht `nox update <version> --allow-downgrade`. Wer von einem Branch installiert hat (`nox update develop`),
bleibt mit `nox update` auf diesem Branch, statt auf das ältere letzte Release zurückzufallen.

**Zeitzone.** Erinnerungen und Kalender richten sich nach der Uhr des Pi. Raspberry Pi OS Lite
startet oft in UTC; der Installer weist darauf hin. In Deutschland:
`sudo timedatectl set-timezone Europe/Berlin`.

## Von deinen anderen Geräten aus

Der Installer schaltet den Netzwerkzugriff ein: Handy, Tablet und PC im Heimnetz öffnen das
Dashboard, sobald sie gekoppelt sind – und erst dann.

```bash
nox pair            # zeigt einen QR-Code und einen Link; mit der Kamera des neuen Geräts scannen
```

Der Browser warnt beim ersten Mal, weil Nox ein eigenes Zertifikat hat. Das ist erwartet; wer
sichergehen will, lässt sich im Browser das Zertifikat anzeigen und vergleicht die ersten Zeichen
des SHA-256-Fingerabdrucks mit dem, den `nox pair` zeigt, dann fortfahren. Wer die
Zertifizierungsstelle von Nox auf dem Gerät installiert, sieht keine Warnung mehr und kann Nox auf
den Startbildschirm legen; der Reiter **Geräte** im Dashboard zeigt, wie. Ein gekoppeltes Gerät darf
alles im Alltag, nur nicht ändern, wie Nox eingerichtet ist; andere Geräte koppeln oder entfernen
und bei hohem Risiko etwas erlauben geht dort nur mit der Sicherheits-PIN – richte also eine ein
(`nox onboard` fragt danach), wenn Geräte das können sollen.

Jedes gekoppelte Gerät sieht alles, was das Dashboard zeigt – den Chat, das Protokoll, die Clips.
In einem Haushalt mit Kindern koppelst du vorerst nur die Geräte der Erwachsenen.

```bash
nox devices                 # die gekoppelten Geräte
nox unpair Tablet          # eins entfernen (per Name oder ID) – etwa ein verlorenes Handy
```

Gib dem Pi im Router eine feste Adresse (eine DHCP-Reservierung): Mit einer neuen Adresse finden ihn
gekoppelte Geräte nicht mehr. Mehr, auch wenn es nicht klappt:
[`NETWORK_ACCESS.de.md`](NETWORK_ACCESS.de.md).

Firewall: Ist `ufw` aktiv, `sudo ufw allow 47843/tcp`.

## Zugangsdaten ohne Desktop

Unter Windows landen Tokens und Passwörter in der Windows-Anmeldeinformationsverwaltung. Ein Pi
ohne Desktop hat keinen solchen Schlüsselbund. Nox hält sie dort in `/var/lib/nox/secrets.json`,
lesbar nur für den Benutzer `nox` – derselbe Schutz, den ein SSH-Schlüssel auf diesem Rechner hat.
`nox where` und `nox doctor` sagen, was in Gebrauch ist. Hat eine Installation einmal gewählt,
bleibt sie dabei: Fehlt ein Schlüsselbund, den sie benutzt hat, eines Tages, meldet Nox das und
lehnt PIN-geschützte Änderungen ab, statt still mit einer leeren Datei neu anzufangen.
`security.secret_store: keyring | file` in `user.yaml` erzwingt eines von beiden. Ein Wechsel
verschiebt nichts: Bereits gespeicherte Zugangsdaten bleiben, wo sie sind, eine vorher gesetzte PIN
wirkt danach ungesetzt, und `nox where` warnt genau davor.

Plugins laufen als derselbe Benutzer `nox` und können deshalb dieselben Dateien lesen – die
Plugin-Grenze von Nox ist eine Rechteprüfung bei jedem Aufruf, keine Sandbox des Betriebssystems.
Installiere nur Plugins, denen du vertraust.

## Die Befehls-Sandbox

Befehle, die Nox für dich ausführt (und Skills, MCP-Server), laufen in bubblewrap: System nur
lesbar, ein einziger beschreibbarer Arbeitsordner, kein Zugriff auf `/var/lib/nox`. Sie haben
**kein Netz**, außer sie melden es an – und dann erreichen sie nur Nox' Egress-Proxy, der sie nie
in dein Heimnetz, auf den Pi selbst oder zu Home Assistant lässt. Speicher- und Prozessgrenzen
kommen aus der eigenen cgroup des Dienstes. `journalctl -u nox | grep sandbox.linux_ready` zeigt,
was dieser Rechner durchsetzt (`ceiling=cgroup egress=True` ist alles).

Meldet Nox die Sandbox als nicht verfügbar, erlaubt der Kernel keine unprivilegierten
User-Namespaces (`sysctl kernel.unprivileged_userns_clone` muss, wo es existiert, 1 sein), oder –
ab Ubuntu 23.10 – AppArmor schränkt sie ein. Dort lässt der Installer das `bwrap` des Systems so
eingeschränkt, wie es ist, und legt eine Kopie `/usr/lib/nox/bwrap` an, die nur der Benutzer `nox`
ausführen darf, mit einem AppArmor-Profil (`/etc/apparmor.d/nox-bwrap`) nur für diesen Pfad; was in
der Sandbox läuft, bekommt keine Capabilities und keine weiteren User-Namespaces (`--disable-userns` von bwrap). Ein apt-Hook hält
die Kopie gleich mit dem Paket `bubblewrap`; weicht sie je ab, führt Nox keine Befehle aus, bis der
Installer erneut gelaufen ist. Raspberry Pi OS und Debian brauchen nichts davon.

## Was läuft wo

Der Pi ist das gemeinsame Gehirn; Gerätespezifisches bleibt auf dem Gerät, zu dem es gehört.

| | Auf dem Pi | Auf deinem Windows-PC |
| --- | --- | --- |
| Gespräch, Gedächtnis, Erinnerungen, Kalender, Smart Home, Pläne | ✓ | ✓ |
| Dashboard von jedem Gerät im Netzwerk | ✓ (gekoppelte Geräte, oben) | ✓ (gekoppelte Geräte; anfangs aus) |
| Das Pet-Fenster und globale Tastenkürzel | – (kein Bildschirm) | ✓ |
| Fenster, Programme, Tippen in ein Fenster | – | ✓ |
| Sprechen und Zuhören | geplant (USB-Mikrofon und -Lautsprecher) | ✓ |
| Twitch, OBS, Rocket-League-Coach | – (gehören auf den Stream-PC) | ✓ |

## Deinstallieren

Ein Befehl; die Daten bleiben:

```bash
sudo bash /opt/nox/current/scripts/install-linux.sh --uninstall
```

Er entfernt den Dienst, das Programm in `/opt/nox` und den Befehl `nox`; eine neue Installation
findet deine Daten wieder. Sollen auch die Daten weg (Gedächtnis, Vault, Zugangsdaten,
Update-Schnappschüsse und der Dienstbenutzer), `--delete-data` anhängen:

```bash
sudo bash /opt/nox/current/scripts/install-linux.sh --uninstall --delete-data
```

Schon ohne entfernt? Das Skript in `/opt/nox` ist dann weg, dafür bleibt eine Kopie liegen:

```bash
sudo bash /var/backups/nox/uninstall.sh --uninstall --delete-data
```

Eine Version, deren Skript `--uninstall` noch nicht kennt, wird von Hand entfernt:

```bash
sudo systemctl disable --now nox
sudo rm /etc/systemd/system/nox.service /usr/local/bin/nox
sudo rm -r /opt/nox            # das Programm
sudo rm -r /var/lib/nox        # deine Daten: Gedächtnis, Einstellungen, Zugangsdaten – nur wenn du es wirklich willst
sudo rm -r /var/backups/nox    # die Update-Schnappschüsse
sudo userdel nox
sudo apparmor_parser -R /etc/apparmor.d/nox-bwrap 2>/dev/null   # nur unter Ubuntu, falls der Installer es angelegt hat
sudo rm -rf /etc/apparmor.d/nox-bwrap /etc/apt/apt.conf.d/99nox-bwrap /usr/lib/nox
```

Nur die beiden als Daten markierten Zeilen löschen etwas von dir. Sie stehen absichtlich einzeln da.
