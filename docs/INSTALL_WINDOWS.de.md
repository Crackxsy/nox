# Nox 0.6.0 unter Windows installieren

> **Maßgeblich ist die englische Fassung:** [`INSTALL_WINDOWS.md`](INSTALL_WINDOWS.md). Diese
> Übersetzung wird im selben Pull Request mitgepflegt; weichen beide einmal voneinander ab, gilt die
> englische.

Diese Seite ist für Menschen geschrieben, die nicht programmieren. Sie gehört zum Release
**v0.6.0**. Den Download gibt es erst, wenn dieses Release veröffentlicht ist: Fehlt die
Release-Seite unten oder dort die Datei `Nox-Setup-0.6.0.exe`, gibt es noch nichts zu
installieren.

**Vorher wissen:** Nox ist noch nicht bei Version 1.0. Der Installer ist **nicht signiert**, und es
ist nicht dokumentiert, dass ihn jemand von Hand auf einem frischen Windows-PC ausprobiert hat. Ein
automatischer Test baut ihn, installiert ihn, installiert ihn darüber noch einmal und deinstalliert
ihn auf einem gemieteten Testrechner.

## Was du brauchst

- Windows 11 (64 Bit) und ein paar Gigabyte freien Speicherplatz.
- Internet für den Download und die Sprachdateien.
- Etwas, womit Nox denken kann, sonst gibt es nur feste Antworten: entweder ein Claude-Konto mit
  dem angemeldeten Programm [Claude Code](https://claude.com/claude-code) oder
  [Ollama](https://ollama.com) mit einem Modell auf deinem PC ([`LOCAL_MODELS.md`](LOCAL_MODELS.md)).
- Ein Mikrofon, wenn du mit Nox sprechen willst.

Python, Git oder Node.js brauchst du **nicht**.

## 1. Herunterladen

1. Öffne <https://github.com/Crackxsy/nox/releases/tag/v0.6.0>.
2. Lade unter **Assets** die Dateien `Nox-Setup-0.6.0.exe` und `Nox-Setup-0.6.0.exe.sha256`
   herunter.

Lade sie nur von dieser Seite.

## 2. Datei prüfen

Drücke die Windows-Taste, tippe `PowerShell`, drücke Enter, füge diese Zeile ein und drücke Enter:

```powershell
Get-FileHash "$env:USERPROFILE\Downloads\Nox-Setup-0.6.0.exe" -Algorithm SHA256
```

Öffne die `.sha256`-Datei mit dem Editor. Die lange Reihe aus Buchstaben und Ziffern dort muss
dieselbe sein wie unter **Hash** (Groß- und Kleinschreibung ist egal). Ist sie anders, lösche die
Datei und starte sie nicht.

Damit ist geprüft, dass die Datei vollständig angekommen ist. Wer sie gemacht hat, ist damit nicht
bewiesen: Wer die Datei auf der Release-Seite austauschen kann, kann auch die Prüfsumme tauschen.

## 3. Installieren

1. Doppelklicke `Nox-Setup-0.6.0.exe`.
2. Windows meldet vielleicht **„Der Computer wurde durch Windows geschützt“**, weil die Datei nicht
   signiert ist. Ist es die oben geprüfte Datei, wähle **Weitere Informationen** und dann
   **Trotzdem ausführen**. Ist die *Intelligente App-Steuerung* eingeschaltet, kann Windows die
   Datei ohne Ausweg blockieren; dann geht dieser Installer auf dem PC nicht. Schalte den Schutz
   dafür nicht ab, wenn du nicht weißt, was das bedeutet.
3. Lies die Lizenzseite und gehe weiter.
4. Wähle **Nox auf diesem PC starten**. (Die andere Wahl ist für einen zweiten Computer, der sich
   mit einem vorhandenen Nox verbindet, siehe [`NODES.de.md`](NODES.de.md).)
5. Lass die vorgeschlagenen Häkchen stehen. Windows fragt **einmal** nach Administratorrechten:
   Damit werden Firewall-Regeln angelegt, die von Nox ausgeführte Befehle vom Heimnetz fernhalten.
   Du darfst ablehnen; Nox wird trotzdem installiert.
6. Fertigstellen.

## 4. Erster Start

Starte **Nox** über das Startmenü. Auf dem Desktop erscheint eine Figur, neben der Uhr ein Symbol,
und beim ersten Start öffnet sich das Dashboard im Browser. Es fragt nach einem Namen, wie privat
Nox sein soll, womit es denken kann und ob die Stimme (etwa 400 MB) und die Spracherkennung geladen
werden sollen. Jeder Schritt lässt sich überspringen und später ändern.

Später öffnest du das Dashboard mit einem Klick auf das Nox-Symbol neben der Uhr. Ein Lesezeichen
funktioniert nicht.

**Alles sofort anhalten:** `Strg+Alt+Umschalt+K`.

## Wenn etwas nicht klappt

| Was du siehst | Was du tust |
| --- | --- |
| Nach dem Start passiert nichts | Sieh in `%LOCALAPPDATA%\Nox\startup-error.log` nach (den Pfad in die Adresszeile des Explorers einfügen). |
| Der Virenschutz hat eine Datei entfernt | *Windows-Sicherheit → Viren- & Bedrohungsschutz → Schutzverlauf.* |
| Nox sagt nur Hallo und die Uhrzeit | Kein Modell erreichbar: bei Claude Code anmelden oder Ollama starten. |
| Nox hört dich nicht | *Einstellungen → Datenschutz und Sicherheit → Mikrofon*: **Desktop-Apps den Zugriff auf das Mikrofon erlauben** einschalten. |
| Du hattest Nox 0.5.0 oder älter aus einem selbst gebauten Installer | Erst deinstallieren. Diese Version startet nicht. |

## Aktualisieren und entfernen

Unter Windows gibt es kein automatisches Update: den neueren Installer über den alten ausführen.

Nox entfernen: *Einstellungen → Apps → Installierte Apps → Nox → Deinstallieren*. Dabei wirst du
gefragt, ob auch die Daten von Nox (standardmäßig in `%APPDATA%\Nox`) gelöscht werden sollen;
voreingestellt ist Behalten, und deine Notizen werden nie gelöscht. Löschst du den Ordner selbst,
sieh vorher hinein, denn der voreingestellte Notizordner liegt darin
([`PRIVACY.md`](PRIVACY.md)).

## Für Menschen, die programmieren

Um genau diese Version aus dem Quelltext zu starten, klone den Tag statt des Entwicklungszweigs und
folge dann [`GETTING_STARTED.md`](GETTING_STARTED.md) ab dem Setup-Skript in Schritt 1:

```powershell
git clone --branch v0.6.0 https://github.com/Crackxsy/nox.git
```
