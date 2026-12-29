# Übergabe: So machst du weiter

> Maintainer handover notes, in German: setup, current state, work queue and what only the owner
> does. The English guides in `docs/` and `CONTRIBUTING.md` stay authoritative for the rules.

Diese Seite ist der Einstieg für jede frische Sitzung (Mensch oder Agent), auf jedem Rechner. Alles,
was zum Weitermachen nötig ist, steht im Repo: diese Seite, [WORKFLOW.md](WORKFLOW.md) (wie
gearbeitet wird) und [IDEAS.md](IDEAS.md) (Ideen für später). Der Stand unten ist eine Momentaufnahme;
die Wahrheit ist immer `gh pr list` und `git log origin/develop`.

## So machst du weiter

1. `git clone https://github.com/Crackxsy/nox.git && cd nox && git switch develop` (ist der Klon
   schon da: `git fetch origin`, dann auf `develop` `git pull --ff-only`).
2. Voraussetzungen: Python 3.13 (unter Windows von python.org, nicht aus dem Store), Node.js 20+, Git, `gh` (angemeldet).
3. `python -m pip install uv` und `python -m uv sync --extra dev` (unter Windows zusätzlich `--extra shell`; bei Bedarf `--extra voice`).
4. UI-Abhängigkeiten: `cd ui/pet && npm ci`, danach `cd ui/dashboard && npm ci`.
5. [WORKFLOW.md](WORKFLOW.md) lesen: Worktree je Aufgabe, Entwurfs-PR, Review vor Merge, nur fiktive Daten.
6. `gh pr list` ansehen: offene PRs zuerst fertig machen (siehe „Offene PRs“ unten).
7. Danach das oberste Paket der „Warteschlange“ nehmen, Worktree anlegen, bauen, Entwurfs-PR öffnen.
   Für die Überarbeitung vorher den Besitzer nach den Ergebnissen fragen (sie liegen nicht im Repo).
8. Vor jedem Push: `python scripts/check_privacy.py --range origin/develop..HEAD`.
9. Was der Besitzer selbst entscheidet, steht unten unter „Nur der Besitzer“: nicht anfassen, nachfragen.
10. Am Ende: diese Seite aktualisieren (Stand, offene PRs, Warteschlange), wenn sich etwas Wesentliches geändert hat.

### Prüfbefehle

Unter Windows mit `.venv\Scripts\python.exe`, unter Linux und macOS mit `.venv/bin/python`. Die
vollständige Liste dessen, was die CI ausführt, steht in [CONTRIBUTING.md](../../CONTRIBUTING.md).

| Was | Befehl |
|---|---|
| Lint | `python -m ruff check src tests` und `python -m ruff format --check src tests` |
| Typprüfung | `python -m mypy src/nox` und `lint-imports` |
| Unit-Tests | `python -m pytest tests/unit -m "not hardware and not network and not spike" -p no:cacheprovider` |
| Integration | `python -m pytest tests/integration -p no:cacheprovider` |
| Gezielt | `python -m pytest tests/unit/<bereich>/test_<verhalten>.py -q` |
| TS-Typen aktuell | `python scripts/gen_ts_types.py --check` (nach Vertragsänderung ohne `--check` neu erzeugen) |
| Keine Planungs-IDs | `python scripts/check_planning_ids.py` |
| Datenschutz | `python scripts/check_privacy.py --range origin/develop..HEAD` |
| Doku-Links | `python scripts/check_links.py` |
| Dashboard-Tests | `cd ui/dashboard && npm test` (Typen und Build: `npm run build`) |
| Pet-Tests | `cd ui/pet && npm test` |
| Bundle-Budget | nach `npm run build`: `cd ui/dashboard && npm run size`, `cd ui/pet && npm run check:bundle` |

### Was lokal nicht immer läuft

- **PySide6** (Desktop-Shell, Extra `shell`) gibt es nur unter Windows. Ohne PySide6 werden die
  Shell-Tests übersprungen.
- **cryptography** ist eine Kernabhängigkeit (Release-Signatur, Geräte-Kopplung). In manchen
  Umgebungen lässt es sich nicht installieren; dann scheitern genau diese Tests lokal.
- **cv2** (opencv, Extras `senses` und `rl`) ist optional; ohne es fehlen die Bild-Tests.
- In solchen Fällen nur den betroffenen Bereich lokal auslassen, auf die CI verlassen und im PR
  ehrlich schreiben, was lokal nicht lief.

## Stand

Momentaufnahme vom 29.12.2026, `develop` auf `7fb11c97`.

- **Version:** Der letzte Tag ist `v0.5.0` (ein Release ohne Dateien). `develop` trägt
  `0.6.0.dev0`. Der Weg zu 0.6.0 ist „Welle 0 + Welle 1, danach Feature-Stopp“: nach dem Merge von
  Welle 1 nur noch Fehler, Doku und Release-Arbeit, dann rc1 mit Handtest und 0.6.0.
- **Was Nox heute kann:** siehe README. Kurz: lokale Figur „Funzel“ (3D, Mund folgt der Stimme),
  Sprechen per Taste oder freihändig, lokale Spracherkennung und -ausgabe, Privatmodus, lesbare
  Rückfragen mit PIN, Gedächtnis mit Löschfristen, Presets und Pläne, Dateien und Fenster, Board,
  Twitch/OBS, Spiel-Coach nur beobachtend, Home Assistant, Telegram, Kalender, Nodes,
  Windows-Installer (unsigniert) sowie Linux-Installer und Pi-Image (nur in CI geprüft).

### In dieser Phase gemergt (Dezember 2026)

- **Zuletzt (28./29.12.):** Datenbank-Backups vor der Migration, kein stiller Leerstart, sicherere
  Konfigurations- und Geheimnisdateien samt Upgrade-Test von 0.5.0 #250; korrekter Aufnahme- und
  Datenschutzzustand nach der Anmeldung von Workern und Erweiterungen #299 und #303; Events und
  Zustandsdetails für andere Rollen nur über eine Positivliste #298; keine Pfade und Benutzernamen
  in Sprach-Details #301; Dateien werden nie endgültig gelöscht, wenn der Papierkorb sie nicht
  aufnimmt #304; Rechtefenster der Figur #309; `develop` wieder grün #306; diese Übergabe #302.
- **Sprache:** fließende Sprachausgabe mit echtem Ins-Wort-Fallen #232, Sprachdetektor und
  Echoschutz #234, lernende Pausen, Wartezeichen, leise Quittung und eigene Töne #270,
  Sprachmodell-Dateien per Größe und SHA-256 festgelegt #288 und die Prüfung außerhalb der
  Ereignisschleife #295, Sprach-Worker startet taub, bis der Kern das Mikrofon erlaubt #294.
- **Figur:** Funzel als 3D-Figur #263, Untertitel unter der Figur, ab Werk aus #290, Schlafen und
  Aufwachen #291, Körpersprache bei Unsicherheit und Rückfrage, immer mit Text dazu #292.
- **Erster Start:** Nox spricht nach der Einrichtung oder sagt, warum nicht #262, bietet Stimme und
  Hörmodell mit Zustimmung an #266.
- **Sicherheit und Datenschutz:** lesbare Rückfragen und PIN #267, Privatmodus #260, Löschfristen
  für Gesprächs- und Chattext #256, feste Codes statt Ausnahmetexte in `/health` #269 und #293,
  Privacy-Wächter #249 (mit Korrektur für Merge-Commits #265), fiktive Beispieldaten #261.
- **Betrieb:** Release-Train (Versionsstufen, Trockenlauf) #244, Stabilität bei Audit, Fehlstart und
  Spielen #264, zeitunabhängige Tests #271, Stream-Testwerkstatt #233, Twitch-Antwortregeln #228
  und #231, Planlimit hörbar #226.
- **Abhängigkeiten:** av 18.1.1 statt der zurückgezogenen 18.1.0 #289, filelock #268,
  cross-spawn #255, Untergrenzen #252, mehrere Dependabot-Updates.

### Offene PRs (Stand 29.12.2026)

Momentaufnahme; vor der Arbeit mit `gh pr list` und `gh pr view <nr>` neu prüfen.

| PR | Zweck | Status | Was fehlt |
|---|---|---|---|
| #305 | Not-Aus | Entwurf, CI grün | develop hineinziehen, unabhängiges Review, Merge |
| #307 | Lichtbefehle | Entwurf, CI grün | develop hineinziehen, Review, Merge |
| #308 | Nachfragen im Gespräch | Entwurf, Konflikt mit `develop` | Konflikt lösen, CI, Review, Merge |
| #310 | Hinweis am Bildschirm, während Nox Maus und Tastatur steuert | Entwurf, Konflikt mit `develop` | Konflikt lösen, CI, Review, Merge |
| #142 | Release-Vorbereitung 0.6.0 vom Oktober | Entwurf, veraltet | nicht mergen; schließen und nach Welle 0 und 1 neu schneiden (Besitzer gibt frei) |
| #257, #258, #275, #282, #283, #284, #285 | Dev-Werkzeuge und minimatch in den UIs | Dependabot, CI grün | mergen; zusammengehörige Paare (pet/dashboard) gemeinsam |
| #274, #296, #297 | Dev-Werkzeuge der UIs | Dependabot, CI rot (#274: Node-Installer unter Linux; #296, #297: macOS-Job abgebrochen) | Job neu anstoßen oder Ursache klären, dann mergen |
| #277, #278, #279, #280, #281 | Python-Untergrenzen (piper-tts, numpy, starlette, icalendar, pyside6) | Dependabot | Dependabot hebt nur `pyproject.toml`: `uv.lock` und `installer/requirements.lock` müssen mitgezogen werden (wie in #252, #268, #289), sonst ersetzen |

## Aktuelles Programm: Überarbeitung aller Funktionen

Neben dem Weg zu 0.6.0 läuft eine Komplett-Überarbeitung. **Ziel:** jede Funktion überarbeiten.
Die Prüfung aller acht Bereiche ist fertig, mit rund 1170 Befunden. Als Nächstes werden die
Ergebnisse bereichsweise abgearbeitet:

| Bereich | Umfang (grob) |
|---|---|
| Kern & Plattform | Konfiguration, Ereignisse, Zustand, Lebenszyklus, Daten, IPC, Nodes, Linux/Pi |
| Sicherheit & Datenschutz | Rechte, Rückfragen, PIN, Audit, Not-Aus, Privatmodus, Egress, Geheimnisse |
| Sprache & Gespräch | Spracherkennung, Sprachausgabe, Sprachdetektor, Ins-Wort-Fallen, Modelle, Gesprächsführung |
| Gedächtnis & Tag | Gedächtnis, Notizen, Löschfristen, Kalender, Erinnerungen, Pläne |
| Figur & Oberflächen | Funzel, Pet-Fenster, Tray, Dashboard, Board, Overlay |
| Welt & Smarthome | Home Assistant, Twitch/OBS, Spiel-Coach (nur beobachtend), Telegram |
| Werkzeuge & Erweiterung | Dateien, Fenster, Presets, Plugins, Skills, Selbsterweiterung |
| Erste Erfahrung, Installation & Qualität | erster Start, Installer, Updates, Doku, Tests, CI |

**Reihenfolge:** 1. Gespräch, 2. Figur, 3. Einfachheit beim ersten Start, 4. Werkzeuge, danach die
übrigen Bereiche.

**Wo die Ergebnisse liegen:** nur lokal beim Besitzer, **nicht im Repo**, und dieses öffentliche Repo
ist nicht der Ort dafür. Auf einem anderen Rechner zuerst den Besitzer um die Dateien bitten und sie
außerhalb des Klons ablegen. Ohne sie nur die offenen PRs und die Warteschlange bearbeiten oder den
Bereich neu prüfen; auch diese Ergebnisse bleiben außerhalb des Repos. Befunde nicht in Doku, Issues
oder PR-Texte kopieren.

**Vorgehen** je Bereich:

1. **Bündelung:** Zusammengehörige Befunde werden zu PR-Paketen gebündelt (ein Paket, ein PR oder
   eine kurze PR-Kette; Überschneidungen in zentralen Dateien nacheinander). Vor dem Bau jeden
   Befund am aktuellen Code nachprüfen, manches ist inzwischen erledigt.
2. **Bau mit Tests:** Jedes Paket nach [WORKFLOW.md](WORKFLOW.md), jede Verbesserung mit einem
   Test, der ohne sie fehlschlägt.
3. **Unabhängiges Review** vor dem Merge, bei Sicherheit und Datenschutz ohne Ausnahme.

Die Pakete reihen sich hinter die Blocker für 0.6.0 ein (Warteschlange unten); nach dem
Feature-Stopp nur Fehlerbehebungen daraus.

### Neuer Bereich: Musik

Nox soll mit **jeder Musikplattform** arbeiten. Reihenfolge:

1. **Systemebene zuerst:** Steuern über die Medienschnittstellen des Betriebssystems (Windows: SMTC
   und Core Audio; Linux: MPRIS und PipeWire/PulseAudio). Das erreicht jeden Abspieler, der sich
   dort meldet, ohne Konto und ohne Netz.
2. **Danach je Plattform,** nur wo die Systemebene nicht reicht (etwa Suche und Wiedergabelisten):
   eigene Anbindung mit Zustimmung, ausgehend nur über den Egress-Wächter; Zugangsdaten nie ins
   Repo, ins Log oder ans Modell.

Ausgangspunkt: `media.control` (Abspielen, Pause, Weiter, Lautstärke) für gekoppelte Nodes
(`src/nox/node/device/world/media.py`). Das erste Paket (`src/nox/media`) bringt auf dem
Windows-Kern `media.control`, `media.now_playing` und Sprach-/Chatbefehle auf Deutsch und Englisch.
Offen von Schritt 1: Linux-Kern (MPRIS), Titelabfrage auf Nodes, Lautstärke je Programm,
Ausgabegerät. Verwandte Ideen in [IDEAS.md](IDEAS.md): 81, 190, 224.

### Arbeitsregeln im Programm

- **Vor jedem Merge** `develop` in den Zweig ziehen und die CI auf diesem Stand abwarten.
- **Höchstens ein schwerer Testlauf gleichzeitig** (volle Suite, UI-Builds, Browser-Tests); die
  Sperre dafür steht in [WORKFLOW.md](WORKFLOW.md), Abschnitt 4.
- **Keine Claude-Fußzeilen** oder sonstige Zuschreibung in Commits, PRs und Issues.
- **Unteragenten mit dem Modell `sonnet`** starten (spart Tokens).

## Warteschlange

Reihenfolge von oben nach unten. Vor jedem Paket `gh pr list` prüfen, ob es schon jemand macht.

### Jetzt

1. Die offenen Entwurfs-PRs #305, #307, #308 und #310 fertigstellen, unabhängig prüfen und
   mergen.
2. Ergebnisse der Komplett-Überarbeitung abarbeiten: Gespräch, Figur, Einfachheit beim ersten Start,
   Werkzeuge (siehe oben). Was davon 0.6.0 blockiert, geht vor.
3. Rest von Welle 0 (siehe unten).

### Rest von Welle 0 (Blocker für 0.6.0)

1. CI ergänzen: `pip-audit` und `npm audit`.
2. PIN auf jedem Weg anlegen, ändern und zurücksetzen.
3. Ehrliche Statuspunkte: Grün nur bei frisch geprüften Daten, sonst „unbekannt“ mit Grund.
4. Installer als Release-Datei mit SHA-256 und Trockenlauf; Linux-Update und Rückfall prüfen;
   **Installer nach den Merges neu bauen** (CI-Job `installer-windows.yml`).
5. Doku: Reifestufen (unterstützt, Beta, experimentell) sichtbar, eine Seite Release-Notes,
   Installationsanleitung klont den Tag statt `develop`.
6. Dependabot-PRs abarbeiten (siehe Tabelle).
7. Freie Zweitstimme statt Piper im Installer, sobald der Besitzer die Lizenzfrage entschieden hat.

### Danach: Rest von Welle 1, dann Release

- „Stil pro Satz“ (ruhig bei Warnungen, leise nachts) bauen. Wird es knapp, reichen Untertitel,
  Schlafen und Körpersprache (alle gemergt) für 0.6.0; der Rest folgt in 0.6.1.
- Feature-Stopp, rc1 vorbereiten (neuer Release-PR statt #142), Handtest durch den Besitzer,
  Fehlerrunde, 0.6.0. Ablauf: [RELEASES.md](../RELEASES.md) und [RELEASE_CHECKLIST.md](../RELEASE_CHECKLIST.md).

### Wellen im Überblick

Nach 0.6.0 im Zwei-Wochen-Takt des Release-Trains ausliefern, was fertig ist. Einzelne Ideen je
Welle stehen in [IDEAS.md](IDEAS.md). Ab Welle 10 werden Bündel nach Wahl gebaut, nicht alles.

| Welle | Thema | Wichtigste Punkte | Braucht |
|---|---|---|---|
| 0 | Blocker und Auslieferung | Sicherheit, Backups (gemergt), ehrliche Zustände, Installer als Release-Datei, rc1 | – |
| 1 | Figur-Feinschliff | Untertitel (gemergt), Schlafen/Aufwachen (gemergt), Körpersprache (gemergt), Stil pro Satz | Funzel |
| 2 | Vertrauen und Modellwahl | Rechte an einer Stelle, „die Leine“ (vier Bereiche: Geld, Nachrichten nach außen, private Daten, Eingriffe in die reale Welt; ab Werk „fragen“ oder „nie“), Eigeninitiative-Stufen, Plausibilitätsprüfer, Quittung und Rückweg, Aufgaben-Dirigent (lokal zuerst), Token-Sparbuch, Modell nachladen, Sofort-Antworten, Update mit Selbstprobe | Welle 0, Eval-Harness |
| 3 | Figur und Gespräch | Figur hält Dinge und läuft zum Fenster, ein gemeinsames Aussehen, fließender Satz, Gesprächs-Prüfstand, Nachfragen statt raten, Gesprächsfaden, „die Fläche“, Zeigen, Erststart als Szene | Welle 1; Prüfstand vor fließendem Satz; Fläche vor Zeigen |
| 4 | Gedächtnis, Personen, Privatsphäre | Gedächtnis als Karten, „vergiss das“ in allen Speichern, Verschlüsselung auf der Platte, Geheimniskanal, Datenfluss-Fenster, Profile in Sätzen, Partner, Gäste, Kinder, getrennte Köpfe | Rechte-Schicht aus Welle 2, Backups |
| 5 | Ereignisse und Alltag | Ereignisbus („Wächter für alles“), Erinnern im richtigen Moment, Timer, Wetter mit Folgen, Kalender schreiben, Musik, Listen, Bedienen ohne Sprechen; Kern in kleinen Scheiben schneiden | Rückweg aus Welle 2 |
| 6 | Hände am PC | Bedienelemente statt Pixel, Generalprobe, Sandbox für Erweiterungen, Ordnung und Suche, Programme per Satz, Selbsterweiterung nur mit Rückfrage vor jedem PR, lernende Abläufe | Ereignisbus, Rückweg |
| 7 | Sehen und hören | Kamera liest vor (nur mit Zustimmung, Bilder nie gespeichert), Bildschirm-Gedächtnis auf Wunsch, Fotosuche, echte Echounterdrückung, eigenes Weckwort, Geräusche | Modell nachladen, Verschlüsselung |
| 8 | Spiele und Stream | Sprechfenster im Spiel (nur Lobby/Ladebildschirm), Spielbegleiter, Leistungsbudgets, Schutzschild für Privates im Stream, stille Regie, Clips | Spiel-Erkennung, Sehen |
| 9 | Zuhause | eigenes Hausmodell, direkte Adapter, Regeln in Sätzen, „wie vorhin“, Raumplan, Strom und Melder, Schutzfunktionen | Ereignisbus, Fläche, Rückweg |
| 10 | Werkstatt | Bündel nach Wahl: Post und Chats, Belege und Fristen, Schutz vor Betrug, Spielen und Erzählen, Lernen, Musik, Kreativ-Medien, Bauen aus einem Satz | Geheimniskanal, Sehen, Sandbox |
| 12 | Eigenleben | Weltmodell, eigene Fragen, Lösungswege selbst finden, eigene Projekte im eigenen Arbeitsordner mit Budget, Nachtwerk mit Morgenpremiere, Frühwarner; alles einsehbar, pausierbar, löschbar | „die Leine“ (Welle 2), Ereignisbus, Hausmodell, Sandbox |
| 11 | Mondfahrten und Hardware | befristete Versuche (höchstens eine Agenten-Woche je Idee) mit Abbruchkriterium | meist Sehen, Figur-Ausdruck oder Hausmodell |

Welle 12 kommt in der Reihenfolge vor Welle 11. Vorschlag für Meilensteine: 0.7 Welle 2 und 3,
0.8 Welle 4 und 5, 0.9 Welle 6 und 7, danach nach Wahl.

## Nur der Besitzer

Diese Dinge führt ausschließlich der Besitzer aus oder gibt sie ausdrücklich frei. Ein Agent bereitet
höchstens vor und fragt nach.

- **Release-Signatur und Schlüssel:** Signieren, Schlüssel-Backups an zwei Orten, Rotation
  ([RELEASES.md](../RELEASES.md), Abschnitt zum Release-Schlüssel).
- **`PII_GUARD_KEY`:** das Repository-Secret für die private Begriffsliste anlegen und pflegen
  ([PRIVACY_GUARD.md](../PRIVACY_GUARD.md)).
- **Alte Historie:** Umschreiben alter Historie, alte Tags und Releases entfernen, verwaiste Zweige
  löschen.
- **`main`, Tags, Releases:** Push oder PR nach `main`, Tags, GitHub-Releases, Veröffentlichungen
  und Ankündigungen. Agenten arbeiten nur gegen `develop`.
- **Repository-Einstellungen:** Branch- und Tag-Schutz, Pflicht-Checks, Secrets.
- **Geld, Konten, Käufe:** alles mit Kosten, Konten oder Anschaffungen.
- **Produktentscheidungen:** Release-Form, Piper/GPL im Installer, Funzel als Standard, Standardstufen
  der Leine, Cloud-Grenze, Profile für andere Personen, Kamera und Mikrofone, Bewertung der Ideen
  im „Ideenbord“.
- **Handtests auf echter Hardware:** Vollinstallation in einem sauberen Windows-Konto, Sicht- und
  Hörprobe (auch für die Körpersprache aus #292).
