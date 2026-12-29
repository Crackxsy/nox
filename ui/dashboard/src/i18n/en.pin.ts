/** English for the PIN dialog; typed against the German `dePin`. See `de.pin.ts`. */

import type { PinKey } from './de';

export const enPin: Record<PinKey, string> = {
  pingate_title: 'Enter the security PIN',
  pingate_lede: 'This change affects security. The PIN is used for it only and is not stored.',
  pingate_submit: 'Confirm',
  pingate_checking: 'Checking …',
  pingate_wrong: 'Wrong PIN — nothing was changed. Five failed attempts lock the PIN for 15 minutes.',
  pingate_locked: 'Too many failed attempts: the PIN is locked for 15 minutes. Nothing was changed. Try again later.',
  pingate_set_first: 'This needs a security PIN first. Set it with "nox pin set" on the computer Nox runs on.',
  pingate_unchecked: 'The PIN could not be checked — nothing was changed. "nox doctor" names the cause.',
};
