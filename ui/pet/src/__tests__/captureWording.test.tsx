/** The flags mean "allowed", not "running right now": the indicator must not claim more. */

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { CaptureIndicator } from '../CaptureIndicator';
import { petTranslator } from '../strings';

describe('capture wording', () => {
  it('says allowed, not active', () => {
    render(
      <CaptureIndicator
        t={petTranslator('de')}
        capture={{ microphone: false, camera: false, screen: false, cloud: true }}
        connected
        privacyMode="balanced"
        muted={false}
      />,
    );
    expect(screen.getByRole('status').getAttribute('aria-label')).toBe('Cloud erlaubt');
  });
});
