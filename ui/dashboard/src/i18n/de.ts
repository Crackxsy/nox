/**
 * German dictionary — the primary language (German first, English of equal quality). This object is
 * also the *shape* of the contract: `Key` is derived from it, so `en.ts` cannot compile with a key
 * missing or a key too many.
 *
 * House style for this copy:
 *  - address the reader with "du", say what happens, no exclamation marks, no apologies;
 *  - a label is a word, never a config path, an id or a file path — those belong in a secondary
 *    muted line or a `title`, never in a headline;
 *  - a state word says the state ("nicht verbunden"), never "Loading …";
 *  - one word per concept across tray, dashboard and README ("Stopp", never "Not-Aus"/"Kill
 *    switch" on a button; "Modus", never "Betriebsart"; "Abläufe", never "Presets"; "koppeln" for
 *    the act and "verbunden" for the state; "Sicherheitsmodus", never "Safe Mode").
 *
 * `{0}` in a value is a placeholder filled by `fill()` in `index.ts`.
 */

export const de = {
  // -- shell --------------------------------------------------------------------------------------
  skip_to_main: 'Zum Inhalt springen',
  nav: 'Bereiche',
  presets_run: 'Ausführen',
  presets_running: 'Läuft …',
  presets_run_ok: 'Alle Schritte liefen durch',
  presets_run_partial: 'Ein Schritt hat nicht geklappt',
  presets_run_partial_many: 'Mehrere Schritte haben nicht geklappt',
  no_token: 'Nicht angemeldet. Rechtsklick aufs Nox-Symbol neben der Uhr → „Dashboard öffnen“.',
  unknown: 'unbekannt',

  component_ai_claude_code: 'Claude Code',
  component_ai_ollama: 'Ollama',
  component_ai_rules: 'Regelantworten',
  component_db: 'Datenbank',
  component_vault: 'Notizen-Ordner',
  component_voice: 'Sprachfunktion',
  component_memory_embeddings: 'Gedächtnis-Suche',
  component_pm: 'Projektverwaltung',
  component_sensors: 'Sensoren',
  component_tokens: 'Sitzungs-Token',

  // -- privacy ------------------------------------------------------------------------------------
  privacy_title: 'Privatsphäre',
  privacy_full: 'Alles erlaubt',
  privacy_balanced: 'Standard',
  privacy_private: 'Nur lokal',
  privacy_offline: 'Offline – keine Cloud',

  // -- mode / mute --------------------------------------------------------------------------------
  mode_title: 'Modus',
  mode_companion: 'Begleiter',
  mode_coding: 'Programmieren',
  mode_project: 'Projekt',
  mode_stream: 'Stream',
  mode_rocket_league: 'Rocket League',
  mode_creative: 'Kreativ',
  mode_research: 'Recherche',
  mode_focus: 'Fokus',
  mode_idle: 'Ruhe',
  mode_work: 'Arbeit',
  mode_suffix: '{0}-Modus',

  pin_required: 'PIN nötig – bitte eingeben und erneut versuchen.',
  pin_wrong: 'PIN falsch – nichts wurde geändert.',

  // -- notifications ------------------------------------------------------------------------------
  notif_title: 'Benachrichtigungen',
  notif_dismiss: 'Schließen',

  error_prefix: 'Fehler',

  // -- shared small actions -----------------------------------------------------------------------
  rail_prev: 'Zurück',
  rail_next: 'Weiter',
  day_title: 'Dein Tag',
  day_hint: 'Termine aus deinen Kalendern und Erinnerungen, die Nox dir ansagt.',
  day_loading: 'Lade deinen Tag …',
  day_unavailable: 'Dein Tag ist gerade nicht erreichbar.',
  day_empty: 'Heute steht nichts im Kalender.',
  day_no_calendar: 'Noch kein Kalender verbunden.',
  day_no_calendar_link: 'Kalender in den Einstellungen verbinden',
  day_calendar_error: 'Ein Kalender konnte gerade nicht geladen werden: {0}.',
  day_all_day: 'ganztägig',
  day_reminders_title: 'Erinnerungen',
  day_reminders_empty: 'Keine Erinnerungen für heute.',
  day_fired: 'angesagt',
  day_cancel: 'Abbrechen',
  day_add_label: 'Neue Erinnerung',
  day_add_placeholder: 'Woran soll Nox dich erinnern?',
  day_add_when: 'Wann',
  day_add: 'Erinnern',
  day_add_past: 'Dieser Zeitpunkt liegt in der Vergangenheit.',
  home_disconnected: 'Nicht verbunden.',
  home_disconnected_hint:
    'Trage unter Einstellungen → Zuhause die Adresse deiner Home-Assistant-Instanz ein und hinterlege einen Zugriffstoken. Danach „Verbindung testen“.',
  home_refused: 'Zuhause ist für dieses Fenster nicht freigegeben.',
  home_refused_hint:
    'Der Kern lässt die Geräteliste für das Dashboard nicht zu. An deinen Geräten ändert das nichts.',
  home_state_on: 'an',
  home_state_off: 'aus',
  home_state_unknown: 'unbekannt',
  home_scene_activate: 'Aktivieren',
  home_pending: 'Wird geschaltet …',
  home_failed: 'Konnte nicht geschaltet werden',
  home_command_unmatched: 'Nicht verstanden. Formulier es anders oder frag Nox im Chat.',
  home_command_refused: 'Das macht Nox nicht.',
  home_command_done: 'Erledigt',
  home_command_latency: 'in {0} ms erkannt',

  // Settings -> Zuhause
  device_lan_off: 'Nox lässt gerade keine Geräte herein. Deine Kopplung bleibt bestehen; sobald es wieder geht, verbindet sich diese Seite von selbst.',
  device_reconnect: 'Jetzt neu verbinden',
  pair_no_storage: 'Dieser Browser speichert nichts (privater Modus?). Die Kopplung gilt nur, solange dieser Tab offen ist.',
  perm_pin: 'Sicherheits-PIN',
  perm_offline: 'Keine Verbindung zu Nox – Antwort gerade nicht möglich.',
  perm_decided_elsewhere: 'Auf einem anderen Gerät entschieden.',
  perm_timed_out: 'Keine Antwort – Nox hat es nicht getan.',
  reason_off: 'Der Netzwerkzugriff ist ausgeschaltet.',
  reason_starting: 'Der Netzwerkzugriff startet gerade. Versuch es in ein paar Sekunden noch einmal.',
  reason_failed: 'Der Netzwerkzugriff läuft gerade nicht.',
  reason_no_address: 'Der Rechner, auf dem Nox läuft, hat gerade keine Adresse im Heimnetz. Ist er mit dem WLAN oder dem Netzwerkkabel verbunden?',
  reason_pin_not_set: 'Dafür braucht es eine Sicherheits-PIN, und es ist keine eingerichtet. Das geht nur am Rechner, auf dem Nox läuft.',
  reason_pin_required: 'Bitte die Sicherheits-PIN eingeben.',
  reason_pin_wrong: 'Die PIN stimmt nicht. Nach drei falschen Versuchen wird dieses Gerät entfernt.',
  reason_removed: 'Zu viele falsche PINs: Dieses Gerät wurde entfernt. Mit einem neuen Code koppelst du es wieder.',
  device_local_only: 'Geht nur am Rechner, auf dem Nox läuft.',
  computer_use_banner: 'Nox steuert gerade Maus und Tastatur – {0} beendet sofort.',
  computer_use_banner_node: 'Nox steuert gerade Maus und Tastatur auf {0}.',
  computer_use_banner_node_hotkey: '{0} an diesem Gerät beendet sofort, „Stopp“ beendet überall.',
  computer_use_release: 'Sperre lösen',
  computer_use_stuck: 'Antwortet {0} nicht mehr?',
  computer_use_release_hint:
    'Nur dann: Ist {0} aus oder ohne Netz, hält Nox die Sperre, bis die längste Sitzung um ist. Mit der PIN löst du sie hier früher. Steuert Nox dort noch, sperrt er gleich wieder.',
  computer_use_saturated: 'Nox steuert ein Gerät mit sehr vielen Adressen – Freigaben nur nach Ende der Sitzung.',
  computer_use_release_pin: 'PIN zum Lösen der Sperre',
  computer_use_release_failed: 'Die Sperre wurde nicht gelöst.',
  computer_use_banner_no_hotkey: 'Nox steuert gerade Maus und Tastatur – „Stopp“ beendet sofort.',

  // -- UX redesign: shell, Heute, palette, permission, Stopp, settings pages --
  ux_area_today: 'Heute',
  ux_area_nox: 'Nox',
  ux_area_devices: 'Geräte & Fähigkeiten',
  ux_area_devices_short: 'Geräte',
  ux_area_settings: 'Einstellungen',
  ux_nav_bottom: 'Bereiche',
  ux_key_ctrl: 'Strg',
  ux_palette: 'Befehlszeile',
  ux_palette_open: 'Befehlszeile öffnen',
  ux_close: 'Schließen',
  ux_on: 'an',
  ux_mic_on: 'Mikrofon an',
  ux_all_settings: 'Alle Einstellungen',
  ux_presence_offline: 'Keine Verbindung',
  ux_presence_stopped: 'Gestoppt',
  ux_presence_live: 'Live',
  ux_presence_muted: 'Stumm',
  ux_presence_speaking: 'Spricht',
  ux_presence_listening: 'Hört zu',
  ux_presence_ready: 'Bereit',
  ux_mode_open: 'Modus ändern',
  ux_mode_lede: 'Der Modus bestimmt, wobei Nox hilft und was er darf.',
  ux_waiting_word_one: 'wartet auf dich',
  ux_waiting_word_many: 'warten auf dich',
  ux_stop: 'Stopp',
  ux_stop_desc: 'Hält Nox sofort an: Programme, Maus und Tastatur, Aufnahmen und Mikrofon. Strg+Alt+Pause tut dasselbe.',
  ux_stop_failed: 'Stopp hat nicht geklappt.',
  ux_stopped_title: 'Nox ist gestoppt.',
  ux_stopped_since: 'Seit {0} läuft nichts mehr.',
  ux_stopped_body: 'Auch nach einem Neustart. Nur du kannst ihn wieder starten: mit „Fortsetzen“.',
  ux_stopped_device: 'Fortsetzen geht nur am Rechner, auf dem Nox läuft.',
  ux_resume: 'Fortsetzen',
  ux_resuming: 'Startet …',
  ux_resume_pin: 'Nach diesem Stopp braucht Fortsetzen die Sicherheits-PIN.',
  ux_chunk_failed: 'Dieser Teil der Seite wurde nicht geladen.',
  ux_reload: 'Neu laden',
  ux_privacy_short_full: 'Offen',
  ux_privacy_short_balanced: 'Standard',
  private_chip: 'Privatmodus',
  privacy_unreadable: 'Deine gespeicherte Privatsphäre-Wahl war nicht lesbar. Nox ist offline, im Privatmodus und ohne Mikrofon, Kamera und Bildschirm. Wähle die Stufe Standard und schalte dann jedes Gerät, das du nutzen willst, einmal aus und wieder ein.',
  privacy_unreadable_open: 'Privatsphäre-Einstellungen öffnen',
  ux_privacy_short_private: 'Lokal',
  ux_privacy_short_offline: 'Offline',
  ux_resume_unclear: 'Nox hat nicht bestätigt, dass er wieder läuft. Versuch es noch einmal.',
  ux_offline_title: 'Keine Verbindung zu Nox.',
  ux_offline_body: 'Läuft Nox auf dem Rechner? Die Seite verbindet sich von selbst wieder.',
  ux_offline_step_1: 'Läuft Nox auf dem Rechner? Das Nox-Fenster oder das Symbol in der Taskleiste zeigt es.',
  ux_offline_step_2: 'Auf einem Handy oder Tablet: Ist es im selben WLAN wie der Rechner?',
  ux_offline_step_3: 'Diese Seite verbindet sich von selbst wieder; neu laden hilft, wenn es länger dauert.',
  ux_input_stopped: 'Nox ist gestoppt. Erst fortsetzen, dann geht das wieder.',
  ux_input_stopped_short: 'Nox ist gestoppt',
  ux_composer_label: 'Eingabe',
  ux_composer_placeholder: 'Sag Nox, was er tun soll',
  ux_pal_turn_on: '{0} einschalten',
  ux_pal_turn_off: '{0} ausschalten',
  ux_pal_scene: 'Szene „{0}“ starten',
  ux_pal_command: 'Als Befehl ausführen: „{0}“',
  ux_pal_ask_item: 'Nox fragen: „{0}“',
  ux_pal_done: 'Erledigt: {0}.',
  ux_perm_allowed: 'Erlaubt. Nox macht es jetzt.',
  ux_perm_denied: 'Abgelehnt. Nox tut es nicht.',
  ux_perm_stopped: 'Abgebrochen durch Stopp.',
  ux_greet_morning: 'Guten Morgen',
  ux_greet_day: 'Guten Tag',
  ux_greet_evening: 'Guten Abend',
  ux_sum_no_events: 'Heute stehen keine Termine an.',
  ux_sum_event_one: 'Heute noch ein Termin.',
  ux_sum_events: 'Heute noch {0} Termine.',
  ux_sum_question_one: 'Nox hat eine Frage an dich.',
  ux_sum_questions: 'Nox hat {0} Fragen an dich.',
  ux_sum_fact: 'Nox hat sich etwas gemerkt, das du bestätigen kannst.',
  ux_sum_calm: 'Alles ruhig.',
  ux_sum_waiting: 'Etwas wartet auf dich.',
  ux_waiting_title: 'Wartet auf dich',
  ux_waiting_none: 'Gerade wartet nichts auf dich.',
  ux_fact_title: 'Nox hat sich etwas gemerkt',
  ux_fact_hint: 'Aus einer Nachricht oder einem eingefügten Text. Nox nutzt es erst, wenn du es bestätigst.',
  ux_fact_keep: 'Stimmt, behalten',
  ux_fact_forget: 'Vergessen',
  ux_skill_ready_one: 'Eine neue Fähigkeit ist bereit zum Prüfen',
  ux_skill_ready_many: '{0} neue Fähigkeiten sind bereit zum Prüfen',
  ux_skill_ready_hint: 'Nox hat sie selbst gelernt. Sie läuft erst, wenn du sie aktivierst.',
  ux_skill_review: 'Ansehen',
  ux_trouble_title: '{0} geht gerade nicht',
  ux_trouble_hint: 'Nox läuft weiter, kann das aber gerade nicht nutzen.',
  ux_trouble_open: 'Details',
  ux_home_title: 'Zuhause',
  ux_home_all: 'Alle Räume',
  ux_home_quick_empty: 'Hier erscheinen Szenen und Lampen, sobald Home Assistant verbunden ist.',
  ux_home_quick_off: 'Home Assistant ist gerade nicht verbunden.',
  ux_flows_title: 'Abläufe',
  ux_flows_all: 'Alle Abläufe',
  ux_flows_empty: 'Abläufe legst du unter Fähigkeiten an, z. B. „Stream vorbereiten“.',
  ux_health_ok: 'Alles läuft.',
  ux_health_one: '1 Teil von Nox geht gerade nicht.',
  ux_health_many: '{0} Teile von Nox gehen gerade nicht.',
  ux_health_limited: 'Nox läuft, aber manches geht nur eingeschränkt.',
  ux_health_unknown: 'Zustand noch nicht bekannt.',
  ux_health_details: 'Zustand',
  ux_today_empty_title: 'Nox ist eingerichtet.',
  ux_today_quiet_title: 'Noch nichts für heute.',
  ux_open_think: 'Es ist noch kein Sprachmodell bereit.',
  ux_open_voice: 'Sprechen und Hören sind noch nicht bereit.',
  ux_open_setup: 'Einrichten',
  profile_forget_refused: 'Nicht gelöscht: Nox hat die Anfrage abgelehnt.',
  profile_confirm_refused: 'Nicht bestätigt: Nox hat die Anfrage abgelehnt.',
  ux_today_empty_body: 'Hier steht bald, was heute ansteht und was Nox von dir braucht. Probier einen Satz:',
  ux_today_example_1: 'Erinnere mich um 18 Uhr ans Training',
  ux_today_example_2: 'Was steht morgen an?',
  ux_today_example_3: 'Was kannst du alles?',
  ux_connect_calendar_hint: 'Termine erscheinen hier, wenn ein Kalender verbunden ist.',
  ux_connect_calendar: 'Kalender verbinden',
  ux_connect_home_hint: 'Licht und Steckdosen steuerst du, wenn Home Assistant verbunden ist.',
  ux_connect_home: 'Home Assistant verbinden',
  ux_live_title: 'Live',
  ux_day_add_more: 'Erinnerung hinzufügen',
} as const;

/** Keys the start bundle carries (shell, Heute, the identifier tables in `shellLabels.ts`). */
export type CoreKey = keyof typeof de;
/** Keys only the lazily loaded areas use (`de.more.ts`, fetched by `loadMore`). */
export type MoreKey = keyof typeof import('./de.more').deMore;
/** Geräte › Computer und Server: fetched with that section only (`de.nodes.ts`). */
export type NodeKey = keyof typeof import('./de.nodes').deNodes;
/** The health codes' sentences: fetched with the views that show them (`de.health.ts`). */
export type HealthKey = keyof typeof import('./de.health').deHealth;
/** What only the first start says: fetched with it (`de.first.ts`). */
export type FirstKey = keyof typeof import('./de.first').deFirst;
/** Fähigkeiten: fetched with that tab only (`de.caps.ts`). */
export type CapsKey = keyof typeof import('./de.caps').deCaps;
/** Geräte › paired phones and the home network: fetched with that area (`de.devices.ts`). */
export type DevicesKey = keyof typeof import('./de.devices').deDevices;
/** The settings tiles fetched on their own (`de.tiles.ts`). */
export type TilesKey = keyof typeof import('./de.tiles').deTiles;
/** The PIN dialog: fetched when a change first needs it (`de.pin.ts`). */
export type PinKey = keyof typeof import('./de.pin').dePin;
export type Key = CoreKey | MoreKey | NodeKey | HealthKey | FirstKey | PinKey | CapsKey | DevicesKey | TilesKey;
