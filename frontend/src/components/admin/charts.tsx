'use client';
import Link from 'next/link';
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { LucideIcon } from 'lucide-react';

/**
 * Gráficos do painel (SVG próprio, sem dependências). Paleta categórica validada para o fundo escuro do painel
 * (CVD ΔE ≥ 12,8 entre vizinhos). Cores seguem a entidade, nunca a posição; textos usam as cores de texto do tema.
 */
export const SERIES = ['#9887ef', '#00a888', '#e76624', '#338ced', '#e24d8b'] as const;
export const STATUS_TONE = { good: '#2fe07c', warning: '#ffbf3c', critical: '#ff4b5c', neutral: '#7d7699' } as const;

const nf = new Intl.NumberFormat('pt-BR');
export const compact = (v: number) => new Intl.NumberFormat('pt-BR', { notation: 'compact', maximumFractionDigits: 1 }).format(v);
/** Eixo de valores em centavos exibidos em reais (R$ 1,2 mil). */
export const moneyAxis = (cents: number) => 'R$ ' + compact(cents / 100);

function niceMax(v: number) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * p;
}

/** Cartão de indicador com valor principal, variação e sparkline opcional. */
export function KpiCard({ label, value, hint, icon: Icon, tone = SERIES[0], delta, spark, index = 0 }: {
  label: string; value: string; hint?: string; icon?: LucideIcon; tone?: string;
  delta?: { value: number; label: string } | null; spark?: number[]; index?: number;
}) {
  const id = useId();
  const points = spark && spark.length > 1 ? (() => {
    const max = Math.max(1, ...spark);
    return spark.map((v, i) => `${(i / (spark.length - 1)) * 100},${28 - (v / max) * 24}`).join(' ');
  })() : null;
  const up = delta && delta.value >= 0;
  return <div className="viz-kpi" style={{ '--tone': tone, '--i': index } as React.CSSProperties}>
    <div className="viz-kpi-head">
      {Icon && <span className="viz-kpi-icon"><Icon size={17} aria-hidden /></span>}
      <span className="viz-kpi-label">{label}</span>
    </div>
    <strong className="viz-kpi-value">{value}</strong>
    <div className="viz-kpi-foot">
      {delta && Number.isFinite(delta.value) && <span className={`viz-delta ${up ? 'up' : 'down'}`}>
        <span aria-hidden>{up ? '▲' : '▼'}</span>{Math.abs(delta.value).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}%
        <small>{delta.label}</small></span>}
      {hint && <span className="viz-kpi-hint">{hint}</span>}
    </div>
    {points && <svg className="viz-spark" viewBox="0 0 100 30" preserveAspectRatio="none" aria-hidden>
      <defs><linearGradient id={id} x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor={tone} stopOpacity=".35" /><stop offset="1" stopColor={tone} stopOpacity="0" /></linearGradient></defs>
      <polygon points={`0,30 ${points} 100,30`} fill={`url(#${id})`} />
      <polyline points={points} fill="none" stroke={tone} strokeWidth="2" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
    </svg>}
  </div>;
}

type Series = { key: string; label: string; color: string; values: number[] };

/** Linha/área ao longo do tempo com cursor vertical e dica ao passar o mouse (eixo único). */
export function TrendChart({ labels, series, format = (v) => nf.format(v), axis = compact, height = 240, title, area = true }: {
  labels: string[]; series: Series[]; format?: (v: number) => string; axis?: (v: number) => string; height?: number; title: string; area?: boolean;
}) {
  const id = useId();
  const ref = useRef<SVGSVGElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  const W = 720, H = height, L = 52, R = 14, T = 14, B = 28;
  const max = niceMax(Math.max(0, ...series.flatMap((s) => s.values)));
  const n = labels.length;
  const x = (i: number) => L + (n <= 1 ? (W - L - R) / 2 : (i / (n - 1)) * (W - L - R));
  const y = (v: number) => T + (1 - v / max) * (H - T - B);
  const empty = series.every((x) => x.values.every((v) => !v));
  const ticks = empty ? [0] : [0, .25, .5, .75, 1].map((t) => t * max);
  const step = Math.max(1, Math.ceil(n / 8));
  function move(e: React.PointerEvent) {
    const svg = ref.current;
    if (!svg || !n) return;
    const r = svg.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    setHover(Math.max(0, Math.min(n - 1, Math.round(((px - L) / (W - L - R)) * (n - 1)))));
  }
  if (!n) return <p className="small muted">Sem dados no período.</p>;
  return <figure className="viz-figure">
    {series.length > 1 && <div className="viz-legend" aria-hidden>{series.map((s) => <span key={s.key}><i style={{ background: s.color }} />{s.label}</span>)}</div>}
    <div className="viz-plot">
      <svg ref={ref} viewBox={`0 0 ${W} ${H}`} className="viz-svg" role="img" aria-label={title}
        onPointerMove={move} onPointerLeave={() => setHover(null)}>
        <defs>{series.map((s) => <linearGradient key={s.key} id={`${id}-${s.key}`} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stopColor={s.color} stopOpacity=".32" /><stop offset="1" stopColor={s.color} stopOpacity="0" /></linearGradient>)}</defs>
        {ticks.map((t) => <g key={t}>
          <line x1={L} x2={W - R} y1={y(t)} y2={y(t)} className="viz-grid" />
          <text x={L - 8} y={y(t) + 4} className="viz-axis" textAnchor="end">{axis(t)}</text>
        </g>)}
        {labels.map((l, i) => (i % step === 0 && n - 1 - i >= step / 2) || i === n - 1 ? <text key={i} x={x(i)} y={H - 8} className="viz-axis" textAnchor="middle">{l}</text> : null)}
        {series.map((s) => {
          const line = s.values.map((v, i) => `${x(i)},${y(v)}`).join(' ');
          return <g key={s.key} className="viz-series">
            {area && <polygon points={`${x(0)},${y(0)} ${line} ${x(n - 1)},${y(0)}`} fill={`url(#${id}-${s.key})`} />}
            <polyline points={line} fill="none" stroke={s.color} strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" className="viz-line" />
          </g>;
        })}
        {hover != null && <g>
          <line x1={x(hover)} x2={x(hover)} y1={T} y2={H - B} className="viz-cursor" />
          {series.map((s) => <circle key={s.key} cx={x(hover)} cy={y(s.values[hover])} r="5" fill={s.color} stroke="var(--panel)" strokeWidth="2" />)}
        </g>}
      </svg>
      {hover != null && <div className="viz-tip" style={{ left: `${(x(hover) / W) * 100}%` }} role="status">
        <b>{labels[hover]}</b>
        {series.map((s) => <span key={s.key}><i style={{ background: s.color }} />{s.label}<strong>{format(s.values[hover])}</strong></span>)}
      </div>}
    </div>
  </figure>;
}

/** Barras horizontais ordenadas (ranking), com dica ao passar o mouse. */
export function BarList({ rows, format = (v) => nf.format(v), color = SERIES[0], empty = 'Sem dados no período.', limit = 8, visible, extra }: {
  rows: { label: string; value: number; note?: string; href?: string }[]; format?: (v: number) => string; color?: string; empty?: string; limit?: number;
  /** Mostra só esta quantidade de itens e põe o restante numa rolagem (sem agrupar em "Outros"). */
  visible?: number;
  extra?: (row: { label: string; value: number; note?: string }) => React.ReactNode;
}) {
  const sorted = useMemo(() => [...rows].sort((a, b) => b.value - a.value), [rows]);
  const max_items = visible ? sorted.length : limit;
  const shown = sorted.slice(0, max_items);
  const rest = sorted.slice(max_items);
  const list = useRef<HTMLUListElement>(null);
  const [height, setHeight] = useState<number>();
  const scrolls = Boolean(visible && sorted.length > visible);
  useEffect(() => {
    const node = list.current;
    if (!node || !scrolls) { setHeight(undefined); return; }
    const measure = () => {
      const last = node.children[visible! - 1] as HTMLElement | undefined;
      if (last) setHeight(Math.ceil(last.offsetTop - (node.children[0] as HTMLElement).offsetTop + last.offsetHeight));
    };
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    measure();
    return () => observer.disconnect();
  }, [scrolls, visible, sorted]);
  const max = Math.max(1, ...sorted.map((r) => r.value));
  const total = sorted.reduce((a, r) => a + r.value, 0);
  if (!sorted.length) return <p className="small muted viz-empty">{empty}</p>;
  const all = rest.length ? [...shown, { label: `Outros (${rest.length})`, value: rest.reduce((a, r) => a + r.value, 0) }] : shown;
  return <ul ref={list} className={`viz-bars${scrolls ? ' viz-bars-scroll' : ''}`} style={{ maxHeight: height }} tabIndex={scrolls ? 0 : undefined}
    aria-label={scrolls ? 'Lista com rolagem' : undefined}>
    {all.map((r, i) => <li key={r.label} style={{ '--i': i } as React.CSSProperties}
      title={`${r.label}: ${format(r.value)}${total ? ` (${Math.round((r.value / total) * 100)}%)` : ''}`}>
      {(() => {
        const bar = <>
          <div className="viz-bar-label"><span>{r.label}</span><strong>{format(r.value)}</strong></div>
          <div className="viz-bar-track"><span style={{ width: `${Math.max(1.5, (r.value / max) * 100)}%`, background: color }} /></div>
        </>;
        return 'href' in r && r.href ? <Link className="viz-bar-link" href={r.href}>{bar}</Link> : bar;
      })()}
      {('note' in r && r.note) || extra ? <div className="viz-bar-note">{'note' in r ? r.note : null}{extra?.(r)}</div> : null}
    </li>)}
  </ul>;
}

/** Rosca de partes de um todo (até 5 fatias + legenda com valores; nunca só a cor). */
export function Donut({ parts, center, sub, format = (v) => nf.format(v) }: {
  parts: { label: string; value: number; color: string }[]; center: string; sub?: string; format?: (v: number) => string;
}) {
  const [active, setActive] = useState<number | null>(null);
  const total = parts.reduce((a, p) => a + p.value, 0);
  const R = 52, C = 2 * Math.PI * R;
  let offset = 0;
  return <div className="viz-donut">
    <svg viewBox="0 0 140 140" role="img" aria-label={`${center} ${sub ?? ''}`}>
      <circle cx="70" cy="70" r={R} className="viz-donut-bg" />
      {total > 0 && parts.map((p, i) => {
        const len = (p.value / total) * C;
        const gap = parts.filter((x) => x.value > 0).length > 1 ? Math.min(3, len / 3) : 0;
        const el = p.value > 0 ? <circle key={p.label} cx="70" cy="70" r={R} fill="none" stroke={p.color}
          strokeWidth={active === i ? 18 : 14} strokeDasharray={`${Math.max(0, len - gap)} ${C}`} strokeDashoffset={-offset}
          transform="rotate(-90 70 70)" className="viz-donut-arc" style={{ '--i': i } as React.CSSProperties}
          onPointerEnter={() => setActive(i)} onPointerLeave={() => setActive(null)}><title>{`${p.label}: ${format(p.value)}`}</title></circle> : null;
        offset += len;
        return el;
      })}
      <text x="70" y={sub ? 68 : 75} textAnchor="middle" className="viz-donut-center">{active != null ? format(parts[active].value) : center}</text>
      {sub && <text x="70" y="86" textAnchor="middle" className="viz-donut-sub">{active != null ? parts[active].label : sub}</text>}
    </svg>
    <ul className="viz-donut-legend">{parts.map((p, i) => <li key={p.label} onPointerEnter={() => setActive(i)} onPointerLeave={() => setActive(null)}
      className={active === i ? 'on' : ''}>
      <i style={{ background: p.color }} /><span>{p.label}</span><strong>{format(p.value)}</strong>
      <small>{total ? `${Math.round((p.value / total) * 100)}%` : '0%'}</small></li>)}</ul>
  </div>;
}

/** Medidor semicircular (0–100%). */
export function Gauge({ value, label, color = SERIES[1] }: { value: number; label: string; color?: string }) {
  const v = Math.max(0, Math.min(100, value));
  const R = 50, C = Math.PI * R;
  return <div className="viz-gauge">
    <svg viewBox="0 0 120 70" role="img" aria-label={`${label}: ${Math.round(v)}%`}>
      <path d="M10 62 A50 50 0 0 1 110 62" className="viz-gauge-bg" />
      <path d="M10 62 A50 50 0 0 1 110 62" fill="none" stroke={color} strokeWidth="11" strokeLinecap="round"
        strokeDasharray={`${(v / 100) * C} ${C}`} className="viz-gauge-arc" />
      <text x="60" y="58" textAnchor="middle" className="viz-donut-center">{Math.round(v)}%</text>
    </svg>
    <span>{label}</span>
  </div>;
}

/** Cartão de painel (título, ícone e conteúdo) com animação de entrada escalonada. */
export function VizCard({ title, subtitle, icon: Icon, children, className = '', index = 0, action }: {
  title: string; subtitle?: string; icon?: LucideIcon; children: React.ReactNode; className?: string; index?: number; action?: React.ReactNode;
}) {
  return <section className={`viz-card ${className}`} style={{ '--i': index } as React.CSSProperties}>
    <header className="viz-card-head">
      {Icon && <span className="viz-card-icon"><Icon size={16} aria-hidden /></span>}
      <div><h2>{title}</h2>{subtitle && <p>{subtitle}</p>}</div>
      {action && <div className="viz-card-action">{action}</div>}
    </header>
    {children}
  </section>;
}
