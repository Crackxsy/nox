/**
 * The security PIN for one change the core's gate refused.
 *
 * `withPin(send)` sends the request as it is; only a PIN refusal opens the dialog, and `send` runs
 * again with the typed PIN. The PIN lives in the dialog's field, is emptied after every attempt and
 * is never stored or logged.
 */

import { type ReactNode, useCallback, useEffect, useId, useRef, useState } from 'react';

import type { T } from '../i18n';
import { type PinRefusal, pinRefusal } from '../model';
import { PinCancelled } from './pinCancelled';
import { Sheet } from './Sheet';

type Send = (pin: string) => Promise<unknown>;

interface Pending {
  send: Send;
  resolve: (value: unknown) => void;
  reject: (error: unknown) => void;
  /** What had focus when the change was started; it gets it back. */
  trigger: Element | null;
}

export interface PinGate {
  withPin: <R>(send: (pin: string) => Promise<R>, pin?: string) => Promise<R>;
  /** Render once, outside any `<form>`. */
  dialog: ReactNode;
}

/** Refusals no PIN typed here can answer are thrown in this UI's words. */
const NOT_ASKABLE = { set_first: 'pingate_set_first', unchecked: 'pingate_unchecked' } as const;

const MESSAGE = {
  required: null,
  wrong: 'pingate_wrong',
  locked: 'pingate_locked',
  ...NOT_ASKABLE,
} as const;

export function usePinGate(t: T): PinGate {
  const id = useId();
  const pendingRef = useRef<Pending | null>(null);
  const [open, setOpen] = useState(false);
  const [pin, setPin] = useState('');
  const [refusal, setRefusal] = useState<PinRefusal>('required');
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  /** A request with the PIN is out: the core may still make the change. */
  const checkingRef = useRef(false);
  const locked = refusal === 'locked';

  // The field is disabled by a lockout; focus moves to the one control left.
  useEffect(() => {
    if (open && locked) cancelRef.current?.focus();
  }, [open, locked]);

  const finish = useCallback((settle: (pending: Pending) => void) => {
    const pending = pendingRef.current;
    if (!pending) return;
    pendingRef.current = null;
    checkingRef.current = false;
    setOpen(false);
    setPin('');
    setBusy(false);
    settle(pending);
    // After the caller has re-enabled its button.
    window.setTimeout(() => {
      const target = pending.trigger;
      if (target instanceof HTMLElement && target.isConnected) target.focus();
    }, 0);
  }, []);

  // Not while checking: "cancelled, nothing changed" could then be untrue.
  const cancel = useCallback(() => {
    if (!checkingRef.current) finish((p) => p.reject(new PinCancelled()));
  }, [finish]);

  useEffect(
    () => () => {
      pendingRef.current?.reject(new PinCancelled());
      pendingRef.current = null;
    },
    [],
  );

  const withPin = async <R,>(send: (pin: string) => Promise<R>, first = ''): Promise<R> => {
    const trigger = document.activeElement;
    try {
      return await send(first);
    } catch (e) {
      const why = pinRefusal(e);
      if (why === 'set_first' || why === 'unchecked') throw new Error(t(NOT_ASKABLE[why]));
      if (!why) throw e;
      if (pendingRef.current) throw new PinCancelled();
      return new Promise<R>((resolve, reject) => {
        pendingRef.current = { send, resolve: resolve as (value: unknown) => void, reject, trigger };
        setRefusal(why);
        setPin('');
        setOpen(true);
      });
    }
  };

  const submit = async () => {
    const pending = pendingRef.current;
    if (!pending || busy || pin === '') return;
    const typed = pin;
    setPin('');
    setBusy(true);
    checkingRef.current = true;
    // The clicked button is disabled now; keys (Escape) still have to arrive in the form.
    inputRef.current?.focus();
    try {
      const result = await pending.send(typed);
      if (pendingRef.current === pending) finish((p) => p.resolve(result));
    } catch (e) {
      if (pendingRef.current !== pending) return;
      const why = pinRefusal(e);
      if (!why) {
        finish((p) => p.reject(e));
        return;
      }
      checkingRef.current = false;
      setRefusal(why);
      setBusy(false);
      if (why !== 'locked') window.setTimeout(() => inputRef.current?.focus(), 0);
    }
  };

  const message = MESSAGE[refusal];

  const dialog = (
    <Sheet open={open} onClose={cancel} labelledBy={`${id}-title`} initialFocus={inputRef}>
      <form
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
      >
        <div className="dlg-h">
          <h2 id={`${id}-title`}>{t('pingate_title')}</h2>
        </div>
        <p id={`${id}-lede`} className="hint">
          {t('pingate_lede')}
        </p>
        <div className="field field--spaced">
          <label htmlFor={`${id}-pin`} className="label">
            {t('pin_label')}
          </label>
          <input
            ref={inputRef}
            id={`${id}-pin`}
            type="password"
            className="input"
            autoComplete="off"
            maxLength={128}
            disabled={locked}
            readOnly={busy}
            aria-invalid={refusal === 'wrong'}
            aria-describedby={message ? `${id}-error ${id}-lede` : `${id}-lede`}
            value={pin}
            onChange={(e) => setPin(e.target.value)}
            // A browser closes a modal dialog on a repeated Escape even if `cancel` was
            // prevented; focus stays here while checking.
            onKeyDown={(e) => {
              if (busy && e.key === 'Escape') e.preventDefault();
            }}
          />
        </div>
        {message && (
          <p id={`${id}-error`} role="alert" className="alert">
            {t(message)}
          </p>
        )}
        <div className="dlg-foot">
          <button
            ref={cancelRef}
            type="button"
            className="btn btn--quiet"
            disabled={busy}
            onClick={cancel}
          >
            {t('secret_cancel')}
          </button>
          <button type="submit" className="btn" disabled={busy || locked || pin === ''}>
            {busy ? t('pingate_checking') : t('pingate_submit')}
          </button>
        </div>
      </form>
    </Sheet>
  );

  return { withPin, dialog };
}
