'use client';
import { ClipboardPaste } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import { applyBackspace, applyInputChange, applyPaste, fromSlots, onlyDigits, toSlots } from '@/lib/digitCode.mjs';
import styles from './DigitCodeField.module.css';

export type DigitCodeFieldProps = {
  label: string;
  length?: number;
  value: string;
  onChange: (value: string) => void;
  onError?: (message: string) => void;
  onSubmit?: () => void;
  error?: string;
  hint?: string;
  describedBy?: string;
  disabled?: boolean;
  autoComplete?: 'one-time-code' | 'off';
  autoFocus?: boolean;
  focusSignal?: number;
  centered?: boolean;
  className?: string;
};

/** Campo de código com uma caixa por dígito, botão de colar e navegação por teclado. */
export default function DigitCodeField({
  label,
  length = 6,
  value,
  onChange,
  onError,
  onSubmit,
  error,
  hint,
  describedBy,
  disabled = false,
  autoComplete = 'off',
  autoFocus = false,
  focusSignal = 0,
  centered = false,
  className = '',
}: DigitCodeFieldProps) {
  const id = useId();
  const labelId = `${id}-label`;
  const inputs = useRef<(HTMLInputElement | null)[]>([]);
  const autoFocused = useRef(false);
  const handledFocusSignal = useRef(0);
  const normalizedValue = onlyDigits(value).slice(0, length);
  const [slots, setSlots] = useState<string[]>(() => toSlots(normalizedValue, length));

  useEffect(() => {
    if (autoFocus && !disabled && !autoFocused.current) {
      autoFocused.current = true;
      inputs.current[0]?.focus();
    }
    if (!autoFocus) {
      autoFocused.current = false;
    }
  }, [autoFocus, disabled]);

  useEffect(() => {
    if (!focusSignal || focusSignal === handledFocusSignal.current || disabled) return;
    handledFocusSignal.current = focusSignal;
    requestAnimationFrame(() => {
      inputs.current[0]?.focus();
      inputs.current[0]?.select();
    });
  }, [focusSignal, disabled]);

  if (slots.length !== length || fromSlots(slots) !== normalizedValue) {
    setSlots(toSlots(normalizedValue, length));
  }

  function focusBox(index: number) {
    const target = inputs.current[Math.max(0, Math.min(length - 1, index))];
    target?.focus();
    target?.select();
  }

  function commit(nextSlots: string[], focusIndex?: number) {
    setSlots(nextSlots);
    onChange(fromSlots(nextSlots));
    if (focusIndex !== undefined) {
      requestAnimationFrame(() => focusBox(focusIndex));
    }
  }

  function handleChange(index: number, raw: string) {
    if (disabled) return;
    const digits = onlyDigits(raw);
    const current = slots[index];
    // Se o usuário digitou 1 novo dígito em uma caixa já preenchida sem seleção, substitui pelo novo dígito.
    let effective = digits;
    if (current && digits.length === 2 && digits.includes(current)) {
      effective = digits[0] === current ? digits[1] : digits[0];
    }
    const result = applyInputChange(slots, index, effective);
    const shouldAdvance = effective.length > 0;
    commit(result.slots, shouldAdvance ? result.focusIndex : undefined);
  }

  function handleKeyDown(index: number, e: React.KeyboardEvent<HTMLInputElement>) {
    if (disabled) return;
    if (e.key === 'Backspace') {
      e.preventDefault();
      const result = applyBackspace(slots, index);
      commit(result.slots, result.focusIndex);
      return;
    }
    if (e.key === 'Delete') {
      e.preventDefault();
      if (slots[index]) {
        const next = [...slots];
        next[index] = '';
        commit(next);
      }
      return;
    }
    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      if (index > 0) focusBox(index - 1);
      return;
    }
    if (e.key === 'ArrowRight') {
      e.preventDefault();
      if (index < length - 1) focusBox(index + 1);
      return;
    }
    if (e.key === 'Home') {
      e.preventDefault();
      focusBox(0);
      return;
    }
    if (e.key === 'End') {
      e.preventDefault();
      focusBox(length - 1);
      return;
    }
    if (e.key === 'Enter' && onSubmit) {
      e.preventDefault();
      onSubmit();
    }
  }

  function handlePaste(index: number, e: React.ClipboardEvent<HTMLInputElement>) {
    if (disabled) return;
    e.preventDefault();
    const raw = e.clipboardData?.getData('text') ?? '';
    const result = applyPaste(slots, index, raw);
    if (!result.accepted) {
      onError?.('Não encontrei dígitos no que foi copiado. Copie o código e tente novamente.');
      return;
    }
    commit(result.slots, result.focusIndex);
  }

  async function handlePasteButton() {
    if (disabled) return;
    try {
      const raw = await navigator.clipboard.readText();
      const result = applyPaste(slots, 0, raw);
      if (!result.accepted) {
        onError?.('Não encontrei um código numérico no que foi copiado. Copie o código e tente novamente.');
        focusBox(0);
        return;
      }
      commit(result.slots, result.focusIndex);
    } catch {
      onError?.('O navegador não permitiu ler a área de transferência. Cole o código direto no campo.');
      focusBox(0);
    }
  }

  const groupDescribedBy = [
    hint && !error ? `${id}-hint` : '',
    error ? `${id}-err` : '',
    describedBy ?? '',
  ].filter(Boolean).join(' ') || undefined;

  return (
    <div className={`field ${styles.root} ${centered ? styles.centered : ''} ${error ? 'invalid' : ''} ${className}`.trim()}>
      <div className="field-label">
        <label id={labelId} htmlFor={`${id}-0`}>{label}</label>
      </div>
      <div
        className={styles.row}
        role="group"
        aria-labelledby={labelId}
        aria-describedby={groupDescribedBy}
        data-length={length}
      >
        {slots.map((digit, index) => (
          <input
            key={index}
            id={`${id}-${index}`}
            ref={(el) => { inputs.current[index] = el; }}
            className={styles.digit}
            type="text"
            inputMode="numeric"
            pattern="[0-9]*"
            autoComplete={index === 0 ? autoComplete : 'off'}
            autoCapitalize="none"
            spellCheck={false}
            disabled={disabled}
            value={digit}
            aria-label={`Dígito ${index + 1} de ${length}`}
            aria-invalid={error ? true : undefined}
            onFocus={(e) => e.currentTarget.select()}
            onChange={(e) => handleChange(index, e.target.value)}
            onKeyDown={(e) => handleKeyDown(index, e)}
            onPaste={(e) => handlePaste(index, e)}
          />
        ))}
      </div>
      <button
        type="button"
        className={styles.paste}
        aria-label="Colar código"
        title="Colar código"
        disabled={disabled}
        onClick={() => void handlePasteButton()}
      >
        <span className={styles.pasteVisual}>
          <ClipboardPaste size={13} aria-hidden />
          <span>Colar</span>
        </span>
      </button>
      {hint && !error && <span id={`${id}-hint`} className="dim small">{hint}</span>}
      {error && <span id={`${id}-err`} className={styles.error} role="alert">{error}</span>}
    </div>
  );
}
