/** A `user.yaml` that does not parse is said in the page's language, with the line. */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { translator } from '../i18n';
import { type IpcClient, IpcError } from '../ipc';
import type { EditableConfig } from '../model';
import { ConfigForm } from '../pages/settings/ConfigForm';

const t = translator('de');

const CONFIG: EditableConfig = {
  userConfigPath: '',
  values: { 'identity.name': 'Nox' },
  schema: [
    {
      path: 'identity.name',
      type: 'string',
      group: 'identity',
      options: [],
      ordered: false,
      nullable: false,
      min: null,
      max: null,
      restartRequired: false,
    },
  ],
};

describe('a broken user.yaml', () => {
  it('names the line in German', async () => {
    const client = {
      request: () =>
        Promise.reject(new IpcError('config.unreadable', 'user.yaml cannot be read', false, { line: 7 })),
    } as unknown as IpcClient;
    render(<ConfigForm t={t} client={client} config={CONFIG} onApplied={() => undefined} />);
    fireEvent.change(screen.getByDisplayValue('Nox'), { target: { value: 'Mila' } });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: t('settings_save') })));

    const alert = screen.getByRole('alert').textContent ?? '';
    expect(alert).toContain('Zeile 7');
    expect(alert).toContain('config-backups');
    expect(alert).not.toContain('cannot be read');
  });
});
