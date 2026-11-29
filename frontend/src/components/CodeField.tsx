'use client';
import { ClipboardPaste } from 'lucide-react';
import { useId, useRef } from 'react';
import styles from './CodeField.module.css';

/** Campo de código (e-mail ou autenticador) com o botão de colar dentro dele e o erro logo abaixo. */
export default function CodeField({ label, value, onChange, fromClipboard, onError, error, maxLength, numeric = false }: {
  label: string; value: string; onChange: (value: string) => void;
  /** Extrai o código do texto copiado; devolve '' quando não encontra um. */
  fromClipboard: (copied: string) => string;
  onError: (message: string) => void; error?: string; maxLength: number; numeric?: boolean;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);

  async function paste() {
    try {
      const code = fromClipboard((await navigator.clipboard.readText()).trim());
      if (code) onChange(code);
      else onError('Não encontrei um código no que foi copiado. Copie o código e tente novamente.');
    } catch {
      onError('O navegador não permitiu ler a área de transferência. Cole o código direto no campo.');
    } finally {
      input.current?.focus();
    }
  }

  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className={styles.box}>
        <input id={id} ref={input} className={numeric ? styles.digits : styles.text} inputMode={numeric ? 'numeric' : 'text'}
          autoComplete="one-time-code" autoCapitalize="none" spellCheck={false} maxLength={maxLength} value={value}
          aria-invalid={error ? true : undefined} aria-describedby={error ? `${id}-err` : undefined} onChange={(e) => onChange(e.target.value)} />
        <button type="button" className={`icon-btn ${styles.paste}`} aria-label="Colar código" title="Colar código" onClick={paste}>
          <ClipboardPaste size={19} aria-hidden />
        </button>
      </div>
      {error && <span id={`${id}-err`} className={styles.error} role="alert">{error}</span>}
    </div>
  );
}
