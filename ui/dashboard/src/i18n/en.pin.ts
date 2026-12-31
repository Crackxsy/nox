/** English for the PIN dialog; typed against the German `dePin`. See `de.pin.ts`. */

import type { PinKey } from './de';

export const enPin: Record<PinKey, string> = {
  pinmanage_title: 'Security PIN',
  pinmanage_lede: 'The PIN protects changes to security and privacy. It has at least 6 characters. Network access and computer control can only be switched on with a PIN.',
  pinmanage_exists: 'A PIN is already set. You can change it under Settings › Privacy and security.',
  pinmanage_current: 'Current PIN',
  pinmanage_new: 'New PIN',
  pinmanage_again: 'Repeat the new PIN',
  pinmanage_set: 'Set PIN',
  pinmanage_change: 'Change PIN',
  pinmanage_remove: 'Remove PIN',
  pinmanage_remove_hint: 'To remove it, enter the current PIN. Network access and computer control are then switched off.',
  pinmanage_saved: 'The PIN is saved.',
  pinmanage_removed: 'The PIN is removed. Network access and computer control are now off.',
  pinmanage_differ: 'The two entries differ. Nothing was changed.',
  pinmanage_short: 'The PIN needs at least 6 characters. Nothing was changed.',
  pinmanage_not_saved: 'The settings could not be saved. The PIN stays.',
  pinmanage_forgot: 'Forgot the PIN?',
  pinmanage_forgot_body: 'On the computer Nox runs on: quit Nox (icon next to the clock, "Quit"). Open "Nox – PIN zurücksetzen" or "Nox - reset the PIN" in the Start menu and follow the instructions. Then start Nox and set a new PIN. Network access and computer control are off then. Without that entry (Raspberry Pi, Linux) see the manual.',
  pingate_title: 'Enter the security PIN',
  pingate_lede: 'This change affects security. The PIN is used for it only and is not stored.',
  pingate_submit: 'Confirm',
  pingate_checking: 'Checking …',
  pingate_wrong: 'Wrong PIN — nothing was changed. Five failed attempts lock the PIN for 15 minutes.',
  pingate_locked: 'Too many failed attempts: the PIN is locked for 15 minutes. Nothing was changed. Try again later.',
  pingate_set_first: 'This needs a security PIN first. Set it in the dashboard on the computer Nox runs on: Settings › Privacy and security (or "nox pin set").',
  pingate_unchecked: 'The PIN could not be checked — nothing was changed. "nox doctor" names the cause.',
};
