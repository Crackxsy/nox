/** Status dots and device rows only say what is known right now. */

import { act, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { translator } from '../i18n';
import type { IpcClient } from '../ipc';
import { type DashboardState, INITIAL_STATE, setConnected } from '../model';
import { EntityRow, type HomeController } from '../pages/Home';
import { ComputersSection } from '../pages/Nodes';
import { HealthLine } from '../shell/HealthLine';

const t = translator('de');

const withHealth = (...statuses: string[]): DashboardState => ({
  ...INITIAL_STATE,
  health: {
    components: statuses.map((status, i) => ({ component: `c${i}`, status, reason: '' })),
    generatedAt: null,
  },
});

describe('the health line', () => {
  const line = (state: DashboardState) => {
    const { container } = render(<HealthLine t={t} state={state} onDetails={() => undefined} />);
    return { text: container.textContent ?? '', dot: container.querySelector('.dot')!.className };
  };

  it('is not green while nothing is known', () => {
    expect(line(INITIAL_STATE).dot).toBe('dot dot--unknown');
  });

  it('is green only when every part is available', () => {
    expect(line(withHealth('available')).dot).toBe('dot dot--ok');
  });

  it('does not say all is well while a part is limited', () => {
    const got = line(withHealth('available', 'limited'));
    expect(got.dot).toBe('dot dot--unknown');
    expect(got.text).not.toContain(t('ux_health_ok'));
    expect(got.text).toContain(t('ux_health_limited'));
  });

  it('forgets the health report when the connection is lost', () => {
    const online = { ...withHealth('available'), connected: true };
    expect(setConnected(online, false).health).toBeNull();
  });
});

describe('devices while the connection is lost', () => {
  it('a switched-on home device is not shown as on', () => {
    const entity = { entityId: 'light.demo', domain: 'light', name: 'Demo', state: 'on', area: '', attributes: {} };
    const home = { pending: {}, failed: {} } as unknown as HomeController;
    const { container } = render(
      <ul>
        <EntityRow t={t} entity={entity as never} home={home} disabled />
      </ul>,
    );
    expect(container.querySelector('.state--ok')).toBeNull();
    expect(container.textContent).toContain(t('home_state_unknown'));
  });

  it('a paired computer is not shown as connected', async () => {
    const node = {
      id: 'a'.repeat(32), name: 'Demo-PC', label: 'Demo-PC', online: true, compatible: true, os: 'windows',
      arch: 'AMD64', version: '0.7.0', paired_at: '2026-01-01T00:00:00+00:00', last_seen_at: null,
      revoked: false, tools: ['system.info'], linked_device_id: null, groups: [],
    };
    const client = {
      request: vi.fn((name: string) =>
        Promise.resolve(name === 'node.list' ? { enabled: true, nodes: [node], defaults: [] } : { configured: false }),
      ),
    } as unknown as IpcClient;
    const section = (c: IpcClient | null) => (
      <ComputersSection
        t={t}
        lang="de"
        client={c}
        device={false}
        revision={0}
        audit={[]}
        onOpenSettings={() => undefined}
        onOpenHistory={() => undefined}
      />
    );
    let view!: ReturnType<typeof render>;
    await act(async () => {
      view = render(section(client));
    });
    expect(view.container.querySelector('.state--ok')).not.toBeNull();
    await act(async () => view.rerender(section(null)));
    expect(screen.getByText('Demo-PC')).toBeTruthy();
    expect(view.container.querySelector('.state--ok')).toBeNull();
  });
});

describe('paired devices', () => {
  it('are called paired, not active', () => {
    expect(translator('de')('remote_state_active')).toBe('gekoppelt');
    expect(translator('de')('lan_state_active')).toBe('gekoppelt');
  });
});
