/**
 * The PIN dialog of `usePinGate`, its own chunk. The PIN lives in the field, is emptied after
 * every attempt and is never stored or logged.
 */

import { useEffect, useId, useRef, useState } from 'react';

import type { T } from '../i18n';
import { type PinRefusal, pinRefusal } from '../model';
import { Sheet } from './Sheet';

export interface PinDialogProps {
  t: T;
  /** Why the request without (or with the form's) PIN was refused. */
  refusal: PinRefusal;
  send: (pin: string) => Promise<unknown>;
  onDone: (value: unknown) => void;
  /** A failure that is not the PIN gate's: the dialog cannot help with it. */
  onFail: (error: unknown) => void;
  onCancel: () => void;
}

const MESSAGE = {
  required: null,
  wrong: 'pingate_wrong',
  locked: 'pingate_locked',
  set_first: 'pingate_set_first',
  unchecked: 'pingate_unchecked',
} as const;

export function PinDialog({ t, refusal: first, send, onDone, onFail, onCancel }: PinDialogProps) {
  const id = useId();
  const [pin, setPin] = useState('');
  const [refusal, setRefusal] = useState(first);
  const [busy, setBusy] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  /** A request with the PIN is out: the core may still make the change. */
  const checkingRef = useRef(false);
  const locked = refusal === 'locked';

  // The field is disabled by a lockout; focus moves to the one control left.
  useEffect(() => {
    if (locked) cancelRef.current?.focus();
  }, [locked]);

  // Not while checking: "cancelled, nothing changed" could then be untrue.
  const cancel = () => {
    if (!checkingRef.current) onCancel();
  };

  const submit = async () => {
    if (checkingRef.current || pin === '') return;
    const typed = pin;
    setPin('');
    setBusy(true);
    checkingRef.current = true;
    // The clicked button is disabled now; keys (Escape) still have to arrive in the field.
    inputRef.current?.focus();
    try {
      onDone(await send(typed));
    } catch (e) {
      const why = pinRefusal(e);
      if (!why) {
        onFail(e);
        return;
      }
      checkingRef.current = false;
      setRefusal(why);
      setBusy(false);
      if (why !== 'locked') window.setTimeout(() => inputRef.current?.focus(), 0);
    }
  };

  const message = MESSAGE[refusal];

  return (
    <Sheet open onClose={cancel} labelledBy={`${id}-title`} initialFocus={inputRef}>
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
}
