/**
 * `privacy.zones` ("Das soll Nox nie sehen"): a checkbox per shipped area, and the user's own
 * programs and window words as a list. Every other entry stays exactly as it is, so adding one
 * never counts as taking one away.
 */

import { useState } from 'react';

import { fill, type T } from '../../i18n';
import { useUnsaved } from '../../shell/unsaved';

const WORDS = {
  de: {
    hint: 'Ist eins davon vorn, sieht Nox nicht hin und merkt sich nichts. Etwas dazunehmen geht ohne PIN, zum Wegnehmen braucht es sie.',
    label: 'Eigenes Programm oder Wort aus dem Fenstertitel',
    add: 'Schützen',
    remove: '{0} nicht mehr schützen',
    banking: 'Banken und Zahlungen',
    password_manager: 'Passwort-Programme',
    email: 'E-Mail',
    private_chats: 'Private Chats',
    personal_documents: 'Persönliche Unterlagen und Gesundheit',
    discord: 'Discord',
  },
  en: {
    hint: 'While one of these is in front, Nox does not look and remembers nothing. Adding needs no PIN, removing does.',
    label: 'Your own program or a word from the window title',
    add: 'Protect',
    remove: 'Stop protecting {0}',
    banking: 'Banks and payments',
    password_manager: 'Password managers',
    email: 'E-mail',
    private_chats: 'Private chats',
    personal_documents: 'Personal papers and health',
    discord: 'Discord',
  },
};

export interface ZonesFieldProps {
  id: string;
  t: T;
  /** The ids of the shipped areas. */
  options: string[];
  value: string[];
  disabled: boolean;
  onChange: (next: string[]) => void;
}

export default function ZonesField({ id, t, options, value, disabled, onChange }: ZonesFieldProps) {
  const [text, setText] = useState('');
  useUnsaved(text.trim() !== '', t('settings_leave_confirm'));
  const words = WORDS[t('perm_lang') === 'en' ? 'en' : 'de'];
  const shipped: Record<string, string> = words;
  const own = value.filter((entry) => !options.includes(entry));

  const add = () => {
    const entry = text.trim();
    if (entry && !value.includes(entry)) onChange([...value, entry]);
    setText('');
  };

  return (
    <span>
      <span className="hint">{words.hint}</span>
      <ul className="choice-list">
        {options.map((option) => (
          <li key={option} className="choice-row">
            <label className="choice-label">
              <input
                type="checkbox"
                checked={value.includes(option)}
                disabled={disabled}
                onChange={(e) =>
                  onChange(e.target.checked ? [...value, option] : value.filter((v) => v !== option))
                }
              />
              <span>{shipped[option] ?? option}</span>
            </label>
          </li>
        ))}
        {own.map((entry) => (
          <li key={`own-${entry}`} className="choice-row">
            <span className="choice-label">{entry}</span>
            <button
              type="button"
              className="btn btn--quiet btn--icon"
              disabled={disabled}
              aria-label={fill(words.remove, entry)}
              onClick={() => onChange(value.filter((v) => v !== entry))}
            >
              ×
            </button>
          </li>
        ))}
      </ul>
      <input
        id={id}
        className="input"
        type="text"
        aria-label={words.label}
        placeholder={words.label}
        value={text}
        disabled={disabled}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== 'Enter') return;
          e.preventDefault();
          add();
        }}
      />
      <button type="button" className="btn btn--quiet" disabled={disabled || !text.trim()} onClick={add}>
        {words.add}
      </button>
    </span>
  );
}
