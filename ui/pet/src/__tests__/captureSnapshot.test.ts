import { describe, expect, it } from 'vitest';

import { captureFromSnapshot } from '../petState';

describe('capture flags out of a state.get reply', () => {
  it('reads what is in force at load', () => {
    const reply = { privacy: { microphone: true, camera: false, screen: true, cloud_request_active: false } };
    expect(captureFromSnapshot(reply)).toEqual({ microphone: true, camera: false, screen: true, cloud: false });
  });

  it('is null when the reply does not say', () => {
    expect(captureFromSnapshot({})).toBeNull();
    expect(captureFromSnapshot({ privacy: { mode: 'balanced' } })).toBeNull();
  });
});
