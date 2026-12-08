'use client';
import switchStyles from '@/app/configuracoes/settings.module.css';

export type Hour = { weekday: number; opens_at: string; closes_at: string };
const DAYS = ['Domingo', 'Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado'];
const NEW_RANGE = { opens_at: '08:00', closes_at: '22:00' };

/** Faixas semanais no mesmo visual da Disponibilidade do proprietário; o admin pode ter mais de uma por dia. */
export default function ConsoleHours({ hours, onChange }: { hours: Hour[]; onChange: (hours: Hour[]) => void }) {
  const set = (target: Hour, patch: Partial<Hour>) => onChange(hours.map((h) => (h === target ? { ...h, ...patch } : h)));
  const toggle = (weekdays: number[]) => onChange(weekdays.flatMap((weekday) => {
    const kept = hours.filter((h) => h.weekday === weekday);
    return kept.length ? kept : [{ weekday, ...NEW_RANGE }];
  }));
  return <>
    <div className="owner-hours">
      {DAYS.map((day, weekday) => {
        const ranges = hours.filter((h) => h.weekday === weekday);
        const on = ranges.length > 0;
        const wrong = ranges.some((h) => h.opens_at >= h.closes_at);
        return <div key={day} className={`owner-hour${on ? ' on' : ''}${wrong ? ' wrong' : ''}`}>
          <label className="owner-hour-day">
            <span>{day}</span>
            <input type="checkbox" role="switch" className={`switch ${switchStyles.toggle}`} checked={on}
              onChange={(e) => onChange(e.target.checked ? [...hours, { weekday, ...NEW_RANGE }] : hours.filter((h) => h.weekday !== weekday))} />
          </label>
          {ranges.map((h, i) => <div key={i} className="owner-hour-times">
            <input type="time" value={h.opens_at.slice(0, 5)} aria-label={`${day}: abre às`} onChange={(e) => set(h, { opens_at: e.target.value })} />
            <span className="small muted">até</span>
            <input type="time" value={h.closes_at.slice(0, 5)} aria-label={`${day}: fecha às`} onChange={(e) => set(h, { closes_at: e.target.value })} />
            {ranges.length > 1 && <button type="button" className="btn sm danger" onClick={() => onChange(hours.filter((x) => x !== h))}>Remover</button>}
          </div>)}
          {on && <button type="button" className="btn sm" onClick={() => onChange([...hours, { weekday, opens_at: '18:00', closes_at: '22:00' }])}>Adicionar faixa</button>}
          <small className="owner-hour-note">{wrong ? 'Abertura deve ser antes do fechamento' : on ? 'Disponível' : 'Fechado'}</small>
        </div>;
      })}
    </div>
    <div className="row">
      <button type="button" className="btn sm" onClick={() => toggle([1, 2, 3, 4, 5])}>Segunda a sexta</button>
      <button type="button" className="btn sm" onClick={() => toggle([0, 1, 2, 3, 4, 5, 6])}>Todos os dias</button>
    </div>
  </>;
}
