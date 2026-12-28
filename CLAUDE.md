# CLAUDE.md

## Weitermachen

Wenn der Besitzer „mach weiter“ sagt: hole den Stand (`git fetch origin`), lies
[docs/dev/HANDOVER.md](docs/dev/HANDOVER.md) (Stand, „Aktuelles Programm“, Warteschlange), prüfe
`gh pr list` und arbeite die Warteschlange ab. Nachgefragt wird bei dem, was unter „Nur der
Besitzer“ steht, nicht beim nächsten Schritt. Wie gearbeitet wird (Worktree je Aufgabe,
Entwurfs-PR, Review vor jedem Merge, Merge-Bedingungen):
[docs/dev/WORKFLOW.md](docs/dev/WORKFLOW.md). Unteragenten laufen mit dem Modell `sonnet`, schwere
Testläufe nur nacheinander.

## Grundregeln

- **Öffentliches Repo:** keine persönlichen Daten (echte Namen, Orte, Arbeitgeber, Konten,
  Mailadressen, Pfade mit Benutzernamen), nur fiktive Testdaten; vor jedem Push
  `python scripts/check_privacy.py --range origin/develop..HEAD`.
- **Keine Zuschreibung:** keine Claude-Fußzeilen, `Co-Authored-By`-Zeilen oder Session-Links in
  Commits, PRs und Issues.
- **Fail closed:** Unbekannt oder fehlerhaft heißt „nicht erlaubt“; Rechte und Verbote wirken im
  Code unterhalb des Modells.
- Alle weiteren Regeln: [CONTRIBUTING.md](CONTRIBUTING.md) und [docs/ENGINEERING.md](docs/ENGINEERING.md).
