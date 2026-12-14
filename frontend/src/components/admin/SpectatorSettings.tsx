'use client';
import { useState } from 'react';
import { Alert } from '@/components/ui';

export type SpectatorConsole = { id: string; platform_code: string; name: string; code: string; status: string };
type Props = {
  values: Record<string, unknown>; consoles: SpectatorConsole[] | null; error?: string;
  editable: boolean; busy: boolean; ask: (key: string, value: unknown, label: string) => void;
};
const TOGGLES = [
  { key: 'spectator_mode_enabled', title: 'Ativar Modo Espectador', desc: 'Permite assistir ao jogador atual enquanto aguarda na fila de um console PS5 liberado.' },
  { key: 'spectator_requires_screen_guard', title: 'Exigir proteção de tela para espectadores', desc: 'Desligado: quem está na fila pode ver telas sensíveis do jogo (menus, avisos, dados pessoais). Ligado: exige a proteção de tela.' },
  { key: 'screen_guard_enabled', title: 'Proteção de tela', desc: 'Global: afeta todos os consoles. Exige sessões e preparos encerrados para alterar. A detecção de telas sensíveis pode falhar; também depende da ativação local no agente e da validação do perfil.' },
];
export const SPECTATOR_FIELDS = [...TOGGLES,
  { key: 'spectator_max_per_console', title: 'Limite de espectadores por console', desc: 'De 1 a 50 espectadores.' },
  { key: 'spectator_console_ids', title: 'Consoles PS5 liberados', desc: 'Nenhum selecionado significa que nenhum console está liberado.' },
];
const RISK = 'Desligado: quem está na fila pode ver telas sensíveis do jogo (menus, avisos, dados pessoais).';
const PERF_WARN = 'Acima de 10 espectadores por console pode degradar o desempenho da transmissão e do PC do agente. Teste antes de usar em produção.';
const STATUS: Record<string, string> = { online: 'Online', offline: 'Offline', available: 'Disponível', busy: 'Em uso', maintenance: 'Em manutenção', ready: 'Pronto', playing: 'Em jogo', error: 'Erro' };

export default function SpectatorSettings({ values: v, consoles, error, editable, busy, ask }: Props) {
  const [selection, setSelection] = useState<{ saved: string; value: string[] } | null>(null);
  const [limit, setLimit] = useState<{ saved: string; value: string } | null>(null);
  const ps5 = consoles?.filter((c) => c.platform_code === 'PS5');
  const saved = Array.isArray(v.spectator_console_ids) ? (v.spectator_console_ids as unknown[]).filter((id): id is string => typeof id === 'string') : [];
  const savedIds = JSON.stringify(saved);
  const selected = selection?.saved === savedIds ? selection.value : saved;
  const current = String(v.spectator_max_per_console ?? 1);
  const value = limit?.saved === current ? limit.value : current;
  // Descarta somente o rascunho cujo valor salvo foi atualizado, sem remontar os demais controles.
  if (selection && selection.saved !== savedIds) setSelection(null);
  if (limit && limit.saved !== current) setLimit(null);
  const trimmed = value.trim();
  const isPlainInt = /^\d+$/.test(trimmed);
  const parsedLimit = isPlainInt ? Number(trimmed) : NaN;
  const invalid = !isPlainInt || !Number.isInteger(parsedLimit) || parsedLimit < 1 || parsedLimit > 50;
  const highLimitWarning = !invalid && parsedLimit > 10;
  const nextIds = Array.from(new Set(selected.filter((id) => ps5?.some((c) => c.id === id))));
  const changed = nextIds.length !== saved.length || nextIds.some((id) => !saved.includes(id));
  const locked = busy || !editable;
  return <div className="params">
    <p className="small muted">Somente superadministradores alteram estes parâmetros. As alterações exigem confirmação e ficam na auditoria.</p>
    {v.spectator_requires_screen_guard === false && <Alert inline kind="warn">{RISK}</Alert>}
    {TOGGLES.map((t) => {
      const on = t.key === 'spectator_requires_screen_guard' ? v[t.key] !== false : v[t.key] === true;
      return <div className={`param ${on ? '' : 'off'}`} key={t.key}>
        <div><h3>{t.title}<span className="pill amber" style={{ marginLeft: 8 }}>crítico</span></h3><p>{t.desc}</p></div>
        <button className="switch" role="switch" aria-checked={on} aria-label={t.title} disabled={locked}
          onClick={() => ask(t.key, !on, t.key === 'spectator_requires_screen_guard'
            ? on ? `Dispensar a proteção de tela para espectadores? ${RISK}` : 'Ligado: exige a proteção de tela. A detecção de telas sensíveis pode falhar.'
            : `${on ? 'Desligar' : 'Ligar'}: ${t.title}. ${t.desc}`)} />
      </div>;
    })}
    <div className="param">
      <div>
        <h3>Limite de espectadores por console</h3>
        <p>De 1 a 50 espectadores. Atual: {current}.</p>
        {highLimitWarning && <Alert inline kind="warn">{PERF_WARN}</Alert>}
      </div>
      <div className="param-ctrl">
        <input className="btn sm" type="number" min={1} max={50} step={1} aria-label="Limite de espectadores por console" aria-invalid={invalid || undefined}
          value={value} disabled={locked} onChange={(e) => setLimit({ saved: current, value: e.target.value })} />
        <button className="btn sm" disabled={locked || invalid || parsedLimit === Number(current)}
          onClick={() => ask('spectator_max_per_console', parsedLimit,
            parsedLimit > 10
              ? `Limite de espectadores por console: ${current} → ${parsedLimit}. ${PERF_WARN}`
              : `Limite de espectadores por console: ${current} → ${parsedLimit}`)}>Salvar limite</button>
      </div>
    </div>
    <fieldset disabled={locked || !ps5 || !!error} style={{ border: 0, padding: 0, minWidth: 0 }}>
      <legend>Consoles PS5 liberados</legend>
      <p className="small muted">Nenhum selecionado significa que nenhum console está liberado. PS4 não oferece transmissão para espectadores.</p>
      {ps5 && saved.some((id) => !ps5.some((c) => c.id === id)) && <Alert inline kind="warn">A lista salva contém consoles fora desta seleção de PS5. Salvar consoles removerá essas liberações antigas.</Alert>}
      {error ? <Alert inline kind="error">Não foi possível carregar os consoles. Tente novamente.</Alert>
        : !ps5 ? <p role="status">Carregando consoles…</p> : !ps5.length ? <p>Nenhum console PS5 cadastrado.</p> : ps5.map((c) => {
          const missing = [v.spectator_mode_enabled !== true && 'ativar o modo', !saved.includes(c.id) && 'liberar este console',
            v.spectator_requires_screen_guard !== false && v.screen_guard_enabled !== true && 'ligar a proteção de tela'].filter(Boolean);
          return <div className="param" key={c.id}>
            <div><label><input type="checkbox" checked={selected.includes(c.id)} onChange={(e) => setSelection({ saved: savedIds, value: e.target.checked ? [...selected, c.id] : selected.filter((id) => id !== c.id) })} /> {c.name || c.code}</label>
              <p>{STATUS[c.status] ?? 'Status indisponível'} · {c.code}</p>
              <p>{missing.length ? `Pendente: ${missing.join('; ')}.` : 'Elegível pela configuração.'}</p></div>
          </div>;
        })}
      <button className="btn sm" disabled={!changed} onClick={() => ask('spectator_console_ids', nextIds, 'Salvar consoles PS5 liberados para o Modo Espectador')}>Salvar consoles</button>
    </fieldset>
    <p className="small muted">O estado acima usa a configuração salva. A transmissão ainda depende de sessão ativa, autorização do jogador atual, mesmo jogo e disponibilidade do agente.</p>
  </div>;
}
