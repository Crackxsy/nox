/**
 * An unreadable privacy choice is part of the state, so a dashboard that connects after the start
 * shows it, with the way out, until a new choice is saved.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { translator } from '../i18n';
import { INITIAL_STATE, applyStateSnapshot, reduceEvent } from '../model';
import { StatusStrip } from '../shell/StatusStrip';

const t = translator('de');

describe('an unreadable privacy choice', () => {
  it('comes with the snapshot and ends when the core says so', () => {
    const late = applyStateSnapshot(INITIAL_STATE, { privacy: { kept_choice_unreadable: true } });
    expect(late.privacyUnreadable).toBe(true);
    const saved = reduceEvent(
      late,
      'state.changed',
      { path: 'privacy.kept_choice_unreadable', new: false },
      '2026-12-29T10:00:00Z',
    );
    expect(saved.privacyUnreadable).toBe(false);
  });

  it('is shown with a way to the privacy settings', () => {
    const open = vi.fn();
    render(
      <StatusStrip
        t={t}
        lang="de"
        client={null}
        device={false}
        stopped={false}
        stoppedAt={null}
        computerUse={null}
        offline={false}
        lanOff={false}
        privacyUnreadable
        onOpenPrivacy={open}
        onReconnect={() => undefined}
        onResumed={() => undefined}
      />,
    );
    expect(screen.getByRole('alert').textContent).toContain('nicht lesbar');
    fireEvent.click(screen.getByRole('button', { name: t('privacy_unreadable_open') }));
    expect(open).toHaveBeenCalledOnce();
  });
});
