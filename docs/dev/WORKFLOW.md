# Arbeitsweise

> Maintainer workflow notes, in German, for humans and agents. The binding rules live in
> `CONTRIBUTING.md` and `docs/ENGINEERING.md`; this page adds how the work is actually run.

Diese Anleitung beschreibt die erprobte Arbeitsweise in diesem Repo. Sie gilt für Menschen und
Agenten gleich. Regeln, die schon in [CONTRIBUTING.md](../../CONTRIBUTING.md),
[ENGINEERING.md](../ENGINEERING.md), [CODE_STANDARDS.md](../CODE_STANDARDS.md) und
[PRIVACY.md](../PRIVACY.md) stehen, werden hier nicht wiederholt, sondern gelten zusätzlich.

## 1. Eine Aufgabe, ein Worktree, ein Entwurfs-PR

- Den Hauptklon nie umschalten oder darin arbeiten. Jede Aufgabe bekommt einen eigenen Worktree
  neben dem Klon unter `../wt/<name>`:

  ```bash
  git fetch origin
  git worktree add ../wt/<name> -b <typ>/<kurzes-thema> origin/develop
  ```

- Zweignamen: `feat/`, `fix/`, `docs/`, `chore/`, `test/`, `ci/` plus kurzes Thema auf Englisch.
- Früh einen **Entwurfs-PR** gegen `develop` öffnen (`gh pr create --draft --base develop`), damit
  die CI läuft und andere sehen, dass das Thema belegt ist. Vorher `gh pr list` prüfen, ob es
  schon jemand macht.
- Titel im Stil von Conventional Commits auf Englisch (`fix(voice): ...`, `docs: ...`).
- Ist `develop` weitergelaufen: `develop` in den Zweig **mergen** (`git merge origin/develop`),
  nicht rebasen. **Keine Force-Pushes**, auch nicht auf eigene Zweige: Reviewer und andere Agenten
  arbeiten mit dem Stand, den sie gesehen haben.
- `app.py` und andere zentrale Dateien, in denen sich PRs oft überschneiden, nacheinander ändern,
  nie in mehreren parallelen PRs.

## 2. Review vor jedem Merge

Jeder PR bekommt vor dem Merge ein **unabhängiges Review durch einen zweiten Agenten** (oder einen
Menschen), der den Code liest, nicht nur die Beschreibung. Bei Sicherheit und Datenschutz ist das
Pflicht ohne Ausnahme. Prüfliste:

- **Fail closed:** Fehlt eine Angabe, ist ein Zustand unbekannt oder schlägt etwas fehl, ist die
  Antwort „nicht erlaubt“, nie „erlaubt“. Startzustände sind geschlossen.
- **Rollen im Kern erzwungen:** Rechte und Rollen werden im Kern geprüft, nicht in der Oberfläche
  oder im Prompt.
- **Nichts Persönliches nach außen:** keine Pfade, Benutzernamen oder Ausnahmetexte in `/health`,
  in Events, Kachel-Details oder Logs auf INFO; nur feste Codes, Details ins lokale Log.
- **Tests beißen:** Jeder neue Schutz hat einen Test, der fehlschlägt, wenn man die Änderung
  zurücknimmt (Mutante nennen, siehe CONTRIBUTING).
- **Fiktive Testdaten:** nur erfundene Namen, Orte, Adressen und Pfade.

Befunde des Reviews werden im selben PR behoben oder als eigener Folge-PR mit Verweis angelegt.
Das Repo ist öffentlich: Offene Sicherheitslücken werden nicht in Doku, Issues oder PR-Texten
beschrieben (keine Befundlisten, Dateistellen oder Angriffswege), siehe [SECURITY.md](../SECURITY.md).

## 3. Merge

- Vor jedem Merge `develop` in den Zweig mergen, pushen und die CI auf genau diesem Stand abwarten.
- Merge nur, wenn **alle** Bedingungen erfüllt sind: Review ohne offene Befunde, CI grün mit
  mindestens 12 Checks, davon 0 rot und 0 offen. Steht der Merge-Status auf `UNKNOWN`, neu abfragen
  statt zu raten:

  ```bash
  gh pr view <nr> --json mergeable,statusCheckRollup,headRefOid
  ```

- **Squash-Merge** mit eigenem englischem Titel und Body (was und warum, ohne Fußzeilen) und
  festgenageltem Stand, damit nichts Ungeprüftes mitgeht:

  ```bash
  gh pr ready <nr>
  gh pr merge <nr> --squash --subject "<type(scope): summary> (#<nr>)" --body "<what and why>" --match-head-commit <sha>
  ```

- Kein `--admin`, kein Umgehen von Branch-Schutz. Merges gehen nur nach `develop`; `main`, Tags
  und Releases macht nur der Besitzer (siehe [HANDOVER.md](HANDOVER.md), „Nur der Besitzer“).

## 4. Tests und Klicktests

- Tests, Klicktests und UI-Tests laufen **immer headless im Hintergrund**: kein Fenster, kein
  Fokuswechsel, keine Systemänderung. Alle gestarteten Prozesse am Ende beenden.
- **Vorher prüfen, ob ein Spiel läuft** (unter Windows mit `tasklist` nach dem Prozess des Spiels suchen).
  Läuft eines, lokal nichts rechnen und nur die CI nutzen.
- Lokal gezielt testen (die betroffene Datei oder der betroffene Bereich), die volle Suite übernimmt
  die CI. Schwere Läufe (volle Suite, UI-Builds, Browser-Tests) laufen nur nacheinander: vorher
  eine gemeinsame Sperre als Verzeichnis anlegen (`mkdir -p ../tmp`, dann `mkdir ../tmp/heavy.lock`,
  atomar; existiert es, warten), danach sofort wieder entfernen, auch bei Fehler.
- Im PR ehrlich schreiben, was lokal lief und was nur die CI geprüft hat.

## 5. Commits

- Identität immer mit der Noreply-Adresse:

  ```bash
  git -c user.name=Crackxsy -c user.email="237838057+Crackxsy@users.noreply.github.com" commit -m "<type(scope): summary>"
  ```

- **Keine** Claude-Fußzeilen, `Co-Authored-By`-Zeilen, Session-Links oder sonstige Zuschreibung in
  Commits, PR-Texten und Issues.
- Vor **jedem** Push: `python scripts/check_privacy.py --range origin/develop..HEAD`. Der Wächter
  liest keine PR-Texte und kennt keine Namen: PR-Beschreibung selbst gegenlesen.

## 6. Datenschutz-Grundsätze des Produkts

Diese Grundsätze gelten für jede Änderung, auch wenn ein PR sie nur am Rand berührt. Ausführlich in
[PRIVACY.md](../PRIVACY.md) und [SECURITY.md](../SECURITY.md).

- **Rechte unterhalb des Modells:** Not-Aus, Privatzonen, Rechteprüfung und harte Verbote wirken im
  Code, nie im Prompt. Alles, was Nox aus eigenem Antrieb tut, läuft durch die Rechte-Schicht
  („die Leine“): ab Werk „fragen“ oder „nie“, und Nox kann seine eigenen Stufen nicht anheben.
- **Privatmodus:** nur lokal, nichts wird gespeichert, keine Cloud, auch nicht als Ausweichweg.
- **Aufnahme nur mit Erlaubnis:** Mikrofon, Kamera und Bildschirm sind geschlossen, bis sie
  ausdrücklich erlaubt sind; rohes Audio wird nie gespeichert; die Aufnahmeanzeige lässt sich nicht
  abschalten.
- **Nichts Persönliches in `/health`** und anderen Statusflächen: nur feste Codes.
- **Spiele nur beobachten:** keine Eingaben in Spiele, kein Lesen von Spielspeicher (CI erzwingt es).
- **Keine Telemetrie,** ausgehende Verbindungen nur über den Egress-Wächter.
- **Keine Attrappen:** Eine Funktion funktioniert und ist getestet, oder sie meldet ehrlich, dass
  sie fehlt oder eingeschränkt ist.

## 7. Agenten führen

- Jeder Agent bekommt einen klaren Auftrag: Ziel, Worktree-Name, Zweig, was nicht angefasst wird,
  welche Prüfungen, und die Regeln dieser Seite (vor allem: headless, fiktive Daten, keine
  Zuschreibung, kein Merge ohne Review).
- **Modell:** Unteragenten mit `sonnet` starten (spart Tokens).
- **Nutzungslimit beachten:** Bricht ein Agent wegen des Limits ab, nicht neu starten, sondern den
  vorhandenen Agenten mit `SendMessage` fortsetzen, damit sein Kontext erhalten bleibt.
- Netzfehler (gh, git, Downloads) höchstens zweimal wiederholen, dann melden.
- Berichte kurz halten: PR-Nummer, Head-SHA, CI-Stand, geänderte Dateien, was offen ist.

## 8. Aufräumen

- Nach dem Merge den Worktree entfernen und den lokalen Zweig löschen:

  ```bash
  git worktree remove ../wt/<name>
  git branch -D <zweig>
  git worktree prune
  ```

- Alle selbst gestarteten Prozesse (python, node, uv, Testbrowser) beenden, nur die eigenen.
- [HANDOVER.md](HANDOVER.md) aktualisieren, wenn sich Stand, offene PRs oder Warteschlange geändert
  haben.
