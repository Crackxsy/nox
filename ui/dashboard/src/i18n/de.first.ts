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
  first_talk_title: 'So sprichst du mit Nox',
  first_talk_hold: 'Halte {0} gedrückt, sag „Hallo Nox“ und lass wieder los.',
  first_talk_closed: 'Solange du die Tasten nicht hältst, bleibt das Mikrofon zu.',
  first_talk_wake: 'Du kannst auch „Nox“ sagen und dann deine Frage. Dafür bleibt das Mikrofon offen.',
  first_talk_no_key: 'Es ist keine Sprechtaste eingestellt. Du legst sie unter Einstellungen › Stimme fest.',
  first_talk_no_hotkey: 'Die Sprechtaste gibt es nur unter Windows.',
  first_talk_type: 'Schreiben geht immer: Nox › Gespräch.',
  first_talk_pending: 'Noch nicht bereit: {0}. Bis die Dateien da sind, schreib Nox.',
  first_talk_restart: 'Neu geladene Dateien nutzt Nox erst nach einem Neustart. Starte ihn einmal neu, bevor du sprichst.',
  first_talk_mic_off: 'Das Mikrofon ist ausgeschaltet. Du schaltest es unter Einstellungen › Privatsphäre und Sicherheit ein.',
  first_talk_mic_trouble: 'Das Mikrofon antwortet gerade nicht. Mehr dazu unter Einstellungen › System.',
  first_talk_voice_down: 'Die Sprachfunktion läuft gerade nicht. Mehr dazu unter Einstellungen › System.',
  first_pin_title: 'Sicherheits-PIN (freiwillig)',
  first_pin_unsaved: 'Die PIN ist noch nicht gespeichert: „PIN festlegen“ drücken oder „Überspringen“.',
} as const;
