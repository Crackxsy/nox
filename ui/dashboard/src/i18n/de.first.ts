/**
 * German copy only the first start says (`areas/FirstRun.tsx`), fetched with it (`withFirstCopy`)
 * so it does not weigh on every area. Same rules as `de.ts`.
 */

export const deFirst = {
  first_think_title: 'So denkt Nox',
  first_think_checking: 'Ich prüfe noch, womit Nox denken kann …',
  first_think_failed: 'Womit Nox denken kann, ist gerade nicht abrufbar.',
  first_think_claude: 'Nox kann schon denken: Claude Code ist auf diesem Computer angemeldet. Was du fragst, geht dafür an Anthropic.',
  first_think_claude_blocked: 'Bei deiner jetzigen Privatsphärestufe nutzt Nox Claude nicht.',
  first_think_local: 'Ein lokales Sprachmodell ist bereit. Deine Fragen bleiben auf diesem Computer.',
  first_think_local_restart: 'Das lokale Sprachmodell ist eingerichtet. Nox nutzt es nach seinem nächsten Start.',
  first_think_none: 'Noch kann Nox nur mit festen Sätzen antworten. Für freie Fragen braucht er ein Sprachmodell: hier ein lokales einrichten, oder Claude Code installieren, anmelden und Nox neu starten.',
  first_think_optional: 'Freiwillig: ein lokales Modell, damit er auch ohne Anthropic antwortet.',
  first_privacy_no_thinking: 'In dieser Stufe nutzt Nox Claude nicht und lädt kein Modell herunter. Ohne lokales Modell antwortet er nur mit festen Sätzen.',
  first_think_claude_first: 'Claude Code ist angemeldet, und ein lokales Modell gibt es auch. Außerhalb von „Nur lokal“ und „Offline“ antwortet zuerst Claude: Was du fragst, geht dann an Anthropic. Das lokale Modell springt ein, wenn Claude nicht erreichbar ist. In „Nur lokal“ und „Offline“ antwortet nur das lokale Modell.',
  first_privacy_stops_model: 'Der laufende Download des Sprachmodells wird dabei abgebrochen.',
  first_back_think: 'Zurück zum Sprachmodell',
} as const;
