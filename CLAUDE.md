# CLAUDE.md

## Weitermachen

Wenn der Besitzer „mach weiter“ sagt: lies [docs/dev/HANDOVER.md](docs/dev/HANDOVER.md), prüfe
`gh pr list`, arbeite die Warteschlange ab. Wie gearbeitet wird (Worktree je Aufgabe, Entwurfs-PR,
Review vor jedem Merge, Merge-Bedingungen): [docs/dev/WORKFLOW.md](docs/dev/WORKFLOW.md).

## Grundregeln

- **Öffentliches Repo:** keine persönlichen Daten (echte Namen, Orte, Arbeitgeber, Konten,
  Mailadressen, Pfade mit Benutzernamen), nur fiktive Testdaten; vor jedem Push
  `python scripts/check_privacy.py --range origin/develop..HEAD`.
- **Keine Zuschreibung:** keine Claude-Fußzeilen, `Co-Authored-By`-Zeilen oder Session-Links in
  Commits, PRs und Issues.
- **Fail closed:** Unbekannt oder fehlerhaft heißt „nicht erlaubt“; Rechte und Verbote wirken im
  Code unterhalb des Modells.
- Alle weiteren Regeln: [CONTRIBUTING.md](CONTRIBUTING.md) und [docs/ENGINEERING.md](docs/ENGINEERING.md).
