/** "Das soll Nox nie sehen": the shipped areas to tick, the own entries to add and remove. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { pageOfPath, unplacedPaths } from '../areas/settings/layout';
import { translator } from '../i18n';
import type { IpcClient } from '../ipc';
import type { EditableConfig } from '../model';
import { ConfigForm } from '../pages/settings/ConfigForm';

const t = translator('de');

const CONFIG: EditableConfig = {
  userConfigPath: '',
  values: { 'privacy.zones': ['banking', 'Tagebuch'] },
  schema: [
    {
      path: 'privacy.zones',
      type: 'list[str]',
      group: 'privacy',
      options: ['banking', 'email'],
      ordered: false,
      nullable: false,
      min: null,
      max: null,
      restartRequired: false,
    },
  ],
};

async function saved(change: () => void): Promise<unknown> {
  const sent: unknown[] = [];
  const client = {
    request: (_name: string, payload: unknown) => {
      sent.push(payload);
      return Promise.resolve({ ok: true, applied: ['privacy.zones'] });
    },
  } as unknown as IpcClient;
  render(<ConfigForm t={t} client={client} config={CONFIG} onApplied={() => undefined} />);
  await screen.findByRole('checkbox', { name: 'E-Mail' });
  change();
  await act(async () => fireEvent.click(screen.getByRole('button', { name: t('settings_save') })));
  return (sent[0] as { values: Record<string, unknown> }).values['privacy.zones'];
}

describe('privacy zones', () => {
  it('adds an own program', async () => {
    const value = await saved(() => {
      fireEvent.change(screen.getByLabelText('Eigenes Programm oder Wort aus dem Fenstertitel'), { target: { value: ' Notizbuch ' } });
      fireEvent.click(screen.getByRole('button', { name: 'Schützen' }));
    });
    expect(value).toEqual(['banking', 'Tagebuch', 'Notizbuch']);
  });

  it('ticks a shipped area and removes an own entry, keeping the rest', async () => {
    const value = await saved(() => {
      fireEvent.click(screen.getByRole('checkbox', { name: 'E-Mail' }));
      fireEvent.click(screen.getByRole('button', { name: 'Tagebuch nicht mehr schützen' }));
    });
    expect(value).toEqual(['banking', 'email']);
  });
});

describe('where the zones are found', () => {
  it('is on the privacy page, not among the leftovers', () => {
    expect(pageOfPath('privacy.zones')).toBe('privacy');
    expect(unplacedPaths(['privacy.zones'])).toEqual([]);
  });
});
