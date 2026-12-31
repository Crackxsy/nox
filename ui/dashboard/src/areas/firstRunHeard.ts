/**
 * What Nox last heard, for the first start's "say hello": read from the voice events, which carry
 * the words only to this computer's own dashboard.
 */

export type Heard =
  | { kind: 'listening' }
  | { kind: 'unclear' }
  | { kind: 'text'; text: string; addressed: boolean };

/** The same object back for every event that changes nothing. */
export function heardFrom(prev: Heard | null, name: string, payload: Record<string, unknown>): Heard | null {
  if (name === 'voice.input_started') return { kind: 'listening' };
  if (name === 'voice.input_stopped') return payload.dropped === true ? { kind: 'unclear' } : prev;
  if (name !== 'voice.transcript_ready') return prev;
  const text = typeof payload.text === 'string' ? payload.text.trim() : '';
  return text ? { kind: 'text', text, addressed: payload.addressed_to_nox === true } : { kind: 'unclear' };
}
