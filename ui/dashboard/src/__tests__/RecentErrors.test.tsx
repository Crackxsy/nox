/** The last errors, kept across restarts: asked for on click, shown as codes. */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { translator } from '../i18n';
import { type IpcClient, IpcError } from '../ipc';
import { RecentErrors } from '../pages/settings/RecentErrors';

const t = translator('en');

function fakeClient(entries: unknown[] | IpcError) {
  const sent: string[] = [];
  const client = {
    request: async (name: string) => {
      sent.push(name);
      if (entries instanceof IpcError) throw entries;
      return { entries };
    },
  } as unknown as IpcClient;
  return { client, sent };
}

const show = () => fireEvent.click(screen.getByRole('button', { name: t('errors_show') }));

describe('RecentErrors', () => {
  it('asks only on click and lists time, module, event and kind of error', async () => {
    const { client, sent } = fakeClient([
      {
        ts: '2030-03-01T12:00:00Z',
        level: 'error',
        source: 'nox.example',
        event: 'example.broke',
        error_type: 'ValueError',
      },
    ]);
    render(<RecentErrors t={t} lang="en" client={client} />);
    expect(sent).toEqual([]);
    show();
    await screen.findByText('example.broke');
    screen.getByText('nox.example');
    screen.getByText('ValueError');
    expect(sent).toEqual(['health.errors']);
  });

  it('says that there are none, and that asking failed', async () => {
    const none = render(<RecentErrors t={t} lang="en" client={fakeClient([]).client} />);
    show();
    await screen.findByText(t('errors_none'));
    none.unmount();
    render(
      <RecentErrors t={t} lang="en" client={fakeClient(new IpcError('internal', 'x', false)).client} />,
    );
    show();
    await screen.findByRole('alert');
  });
});
