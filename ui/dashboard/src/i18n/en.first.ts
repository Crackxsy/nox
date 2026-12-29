/**
 * English for the first start; typed against the German `deFirst`, so a missing or extra key
 * fails the build. See `de.first.ts`.
 */

import type { FirstKey } from './de';

export const enFirst: Record<FirstKey, string> = {
  first_think_title: 'How Nox thinks',
  first_think_checking: 'Still checking what Nox can think with …',
  first_think_failed: 'What Nox can think with cannot be read right now.',
  first_think_claude: 'Nox can already think: Claude Code is signed in on this computer. What you ask is sent to Anthropic for it.',
  first_think_claude_blocked: 'With your current privacy level Nox does not use Claude.',
  first_think_local: 'A local language model is ready. Your questions stay on this computer.',
  first_think_local_restart: 'The local language model is set up. Nox uses it after its next start.',
  first_think_none: 'So far Nox can only answer with fixed sentences. Free questions need a language model: set up a local one here, or install Claude Code, sign in and restart Nox.',
  first_think_optional: 'Optional: a local model, so it also answers without Anthropic.',
  first_privacy_no_thinking: 'In this level Nox does not use Claude and downloads no model. Without a local model it answers only with fixed sentences.',
  first_think_claude_first: 'Claude Code is signed in, and there is a local model too. Outside "Local only" and "Offline" Claude answers first: what you ask is then sent to Anthropic. The local model steps in when Claude cannot be reached. In "Local only" and "Offline" only the local model answers.',
  first_privacy_stops_model: 'The running download of the language model is stopped by it.',
  first_back_think: 'Back to the language model',
  first_talk_title: 'How to talk to Nox',
  first_talk_hold: 'Hold {0}, say "Hello Nox", then let go.',
  first_talk_closed: 'While you do not hold the keys, the microphone stays closed.',
  first_talk_wake: 'You can also say "Nox" and then your question. The microphone stays open for that.',
  first_talk_no_key: 'No push-to-talk key is set. You choose one under Settings › Voice.',
  first_talk_no_hotkey: 'The push-to-talk key exists on Windows only.',
  first_talk_type: 'Typing always works: Nox › Conversation.',
  first_talk_pending: 'Not ready yet: {0}. Until the files are there, type to Nox.',
  first_talk_restart: 'Nox uses newly downloaded files only after a restart. Restart it once before you speak.',
  first_talk_mic_off: 'The microphone is switched off. You turn it on under Settings › Privacy and security.',
  first_talk_mic_trouble: 'The microphone is not answering right now. More under Settings › System.',
  first_talk_voice_down: 'Voice is not running right now. More under Settings › System.',
  first_pin_title: 'Security PIN (optional)',
  first_pin_unsaved: 'The PIN is not saved yet: press "Set PIN" or "Skip".',
};
