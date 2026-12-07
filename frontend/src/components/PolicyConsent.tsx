'use client';

import Link from 'next/link';
import { useEffect, useId, useRef, useState } from 'react';
import { ArrowDown, CalendarClock, Clock3, Coins, Gavel, Hourglass, ShieldCheck, Ticket, Undo2, Wrench } from 'lucide-react';
import { policySections } from './PolicyPage';
import { Switch } from './ui';

const ICONS = [CalendarClock, Undo2, Clock3, Wrench, Hourglass, Coins, Gavel, Ticket];

/** Aceite da política antes de reservar: documento em cartões numerados, rolagem até o fim e switch padrão. */
export default function PolicyConsent({ policy, action, onClose, onConfirm, checkout = false, extra }: {
  policy: { title: string; body: string }; action: string; onClose: () => void; onConfirm: () => void; checkout?: boolean;
  /** Conteúdo opcional dentro do termo, antes do aceite (ex.: teste de conexão sob demanda). */
  extra?: React.ReactNode;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const document = useRef<HTMLDivElement>(null);
  const title = useId();
  const [read, setRead] = useState(false);
  const [accepted, setAccepted] = useState(false);
  const [progress, setProgress] = useState(0);
  const { intro, sections } = policySections(policy.body);
  function checkEnd() {
    const area = document.current;
    if (!area) return;
    const max = Math.max(1, area.scrollHeight - area.clientHeight);
    setProgress(area.scrollHeight <= area.clientHeight ? 100 : Math.min(100, Math.round((area.scrollTop / max) * 100)));
    if (area.scrollTop + area.clientHeight >= area.scrollHeight - 2) setRead(true);
  }

  useEffect(() => {
    dialog.current?.showModal();
    const observer = new ResizeObserver(checkEnd);
    if (document.current) observer.observe(document.current);
    return () => observer.disconnect();
  }, []);

  return <dialog className="card policy-dialog" ref={dialog} aria-labelledby={title} onCancel={(e) => { e.preventDefault(); onClose(); }}>
    <header className="policy-dialog-head">
      <span className="policy-dialog-icon"><ShieldCheck size={24} aria-hidden /></span>
      <div className="policy-dialog-title"><span className="legal-eyebrow">{checkout ? 'Antes de pagar' : 'Antes de reservar'}</span><h2 id={title}>{policy.title}</h2></div>
      <button className="btn sm" type="button" onClick={onClose}>Fechar</button>
    </header>
    <div className="policy-read" aria-hidden><span style={{ width: `${progress}%` }} /></div>
    <div className="policy-document" ref={document} onScroll={checkEnd} tabIndex={0} role="region" aria-labelledby={title}>
      {intro.map((p, i) => <p key={i} className="policy-intro">{p}</p>)}
      {sections.map((s, i) => {
        const Icon = ICONS[i % ICONS.length];
        return <section key={s.title} className="policy-item" style={{ '--i': i } as React.CSSProperties}>
          <h3><span><Icon size={16} aria-hidden /></span>{s.title.replace(/^\d+\.\s*/, '')}</h3>
          {s.paragraphs.map((p, j) => <p key={j}>{p}</p>)}
        </section>;
      })}
      {extra && <section className="policy-extra">{extra}</section>}
      <p className="small muted policy-link">Versão completa em <Link className="link-purple" href="/politica-cancelamento" target="_blank">Política de cancelamento e reembolso</Link>.</p>
    </div>
    <footer className="policy-dialog-foot">
      {!read && <p className="small muted policy-hint"><ArrowDown size={14} aria-hidden />Role até o fim do documento para liberar o aceite.</p>}
      <Switch checked={accepted} disabled={!read} onChange={setAccepted}
        label={checkout ? 'Li e aceito os requisitos de conexão e as condições de pagamento apresentados.' : 'Li e aceito a política de agendamento, ausência, atraso, cancelamento e reembolso.'} />
      <button type="button" className="btn primary" disabled={!accepted} onClick={onConfirm}>{action}</button>
    </footer>
  </dialog>;
}
