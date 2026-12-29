/** The PIN dialog's sentences: fetched when the dialog is first needed (`withPinCopy`). */

export const dePin = {
  pingate_title: 'Sicherheits-PIN eingeben',
  pingate_lede: 'Diese Änderung betrifft die Sicherheit. Die PIN wird nur dafür benutzt und nicht gespeichert.',
  pingate_submit: 'Bestätigen',
  pingate_checking: 'Wird geprüft …',
  pingate_wrong: 'PIN falsch – nichts wurde geändert. Nach fünf Fehlversuchen ist die PIN 15 Minuten gesperrt.',
  pingate_locked: 'Zu viele Fehlversuche: Die PIN ist für 15 Minuten gesperrt. Nichts wurde geändert. Versuch es später noch einmal.',
  pingate_set_first: 'Dafür braucht es zuerst eine Sicherheits-PIN. Lege sie am Rechner, auf dem Nox läuft, mit „nox pin set“ fest.',
  pingate_unchecked: 'Die PIN konnte nicht geprüft werden – nichts wurde geändert. „nox doctor“ nennt die Ursache.',
} as const;
