'use client';

import { useEffect, useRef, useState } from 'react';
import { Check, X, Minus, AlertTriangle } from 'lucide-react';
import { Alert, ModalShell } from '@/components/ui';
import RadarController from './RadarController';
import styles from './StepWindow.module.css';

/** Moldura das janelas acompanhadas por etapas (card 519; o card 521 reaproveita). */
export type StepKind = 'wait' | 'run' | 'ok' | 'warn' | 'fail' | 'skip';
export type Step = { id: string; label: string; kind: StepKind; pill: string; detail?: string };

const ICON = { ok: Check, warn: AlertTriangle, fail: X, skip: Minus } as const;

export default function StepWindow({ title, heading, message, error, warning, progressLabel, done, total, steps, running, slowAfter, slowKey,
  still, actions, onDismiss }: {
  title: string; heading: string; message?: string; error?: string; warning?: string;
  progressLabel: string; done: number; total: number; steps: Step[];
  /** Enquanto roda conta o tempo e avisa quando uma etapa demora. */
  running: boolean; slowAfter: number; slowKey: string;
  /** Sem varredura na ilustração (terminado). */
  still?: boolean; actions?: React.ReactNode;
  /** Só quando fechar é seguro: libera o Esc. */
  onDismiss?: () => void;
}) {
  const [seconds, setSeconds] = useState(0);
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    if (!running) return;
    const started = Date.now() - seconds * 1000;
    const timer = window.setInterval(() => setSeconds(Math.floor((Date.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
    // O relógio parte do que já contou; reiniciar a cada segundo atrasaria a contagem.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [running]);
  useEffect(() => {
    setSlow(false);
    if (!running) return;
    const timer = window.setTimeout(() => setSlow(true), slowAfter);
    return () => window.clearTimeout(timer);
  }, [running, slowAfter, slowKey]);
  // Em tela baixa a etapa atual pode ficar fora da área que rola.
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => { if (running) list.current?.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest' }); }, [running, slowKey]);
  const percent = total ? Math.round((done / total) * 100) : 0;
  return <ModalShell title={title} onClose={() => onDismiss?.()} allowEscape={Boolean(onDismiss)} showCloseButton={false} hideTitle className={styles.window}>
    <header className={styles.head}><h2>{title}</h2></header>
    <div className={styles.body}>
      <div className={styles.main}>
        <div className={styles.status} role="status"><b>{heading}</b>{message && <span>{message}</span>}</div>
        {error && <Alert inline kind="error">{error}</Alert>}
        <div className={styles.meter}>
          <div><span>{progressLabel}{running && seconds > 0 ? ` • ${seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`}` : ''}</span><strong>{percent}%</strong></div>
          <progress className={styles.track} aria-label={progressLabel} value={done} max={Math.max(1, total)} />
        </div>
        {slow && running && <Alert inline kind="info">Está demorando mais que o normal. Aguarde ou cancele e tente de novo.</Alert>}
        {warning && <Alert inline kind="warn">{warning}</Alert>}
        <ol className={styles.steps} ref={list}>{steps.map((step) => {
          const Icon = step.kind in ICON ? ICON[step.kind as keyof typeof ICON] : null;
          return <li key={step.id} data-kind={step.kind} aria-current={step.kind === 'run' ? 'step' : undefined}>
            <span className={styles.icon} aria-hidden>{Icon && <Icon size={14} />}</span>
            <span className={styles.label}>{step.label}</span>
            <span className={styles.pill}>{step.pill}</span>
            {step.detail && <small>{step.detail}</small>}
          </li>;
        })}</ol>
      </div>
      <div className={styles.hero} aria-hidden><RadarController still={still} /></div>
    </div>
    {actions && <footer className={styles.foot}>{actions}</footer>}
  </ModalShell>;
}
