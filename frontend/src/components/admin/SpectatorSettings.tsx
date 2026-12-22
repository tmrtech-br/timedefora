'use client';
import { useState } from 'react';
import { Alert, Modal } from '@/components/ui';

export type SpectatorConsole = { id: string; platform_code: string; name: string; code: string; status: string;
  owner_name?: string | null; connection?: { agent_name?: string | null } | null };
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
  const [managing, setManaging] = useState(false);
  const [marked, setMarked] = useState<string[]>([]);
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
  const draft = (ids: string[]) => { setSelection({ saved: savedIds, value: ids }); setMarked([]); };
  const open = () => { setMarked([]); setManaging(true); };
  // Fechar sem salvar descarta o rascunho.
  const close = () => { setManaging(false); setSelection(null); setMarked([]); };
  const item = (c: SpectatorConsole) => {
    const missing = [v.spectator_mode_enabled !== true && 'ativar o modo', !saved.includes(c.id) && 'liberar este console',
      v.spectator_requires_screen_guard !== false && v.screen_guard_enabled !== true && 'ligar a proteção de tela'].filter(Boolean);
    return <li key={c.id}><label>
      <input type="checkbox" aria-label={c.name || c.code} disabled={locked} checked={marked.includes(c.id)}
        onChange={(e) => setMarked(e.target.checked ? [...marked, c.id] : marked.filter((id) => id !== c.id))} />
      <span>
        <b>{c.name || c.code}</b>
        <span className="small muted">Identificador: {c.code}</span>
        <span className="small muted">Agente: {c.connection?.agent_name || 'sem agente'}</span>
        <span className="small muted">Status: {STATUS[c.status] ?? 'Status indisponível'}</span>
        {c.owner_name && <span className="small muted">Proprietário: {c.owner_name}</span>}
        <span className="small muted">{missing.length ? `Pendente: ${missing.join('; ')}.` : 'Elegível pela configuração.'}</span>
      </span>
    </label></li>;
  };
  const card = (title: string, rows: SpectatorConsole[]) => <section className="card spectator-list" aria-label={title}>
    <h3>{title} ({rows.length})</h3>
    {rows.length ? <ul>{rows.map(item)}</ul> : <p className="small muted">Nenhum console.</p>}
  </section>;
  const free = ps5?.filter((c) => !nextIds.includes(c.id)) ?? [];
  const released = ps5?.filter((c) => nextIds.includes(c.id)) ?? [];
  const marks = (rows: SpectatorConsole[]) => rows.filter((c) => marked.includes(c.id)).map((c) => c.id);
  const legacy = Boolean(ps5 && saved.some((id) => !ps5.some((c) => c.id === id)));
  const savedPs5 = ps5?.filter((c) => saved.includes(c.id)) ?? [];
  return <div className="params">
    <Alert inline kind="warn">O Modo Espectador permanece desativado e oculto por padrão. Antes de ativá-lo, valide os direitos de transmissão dos jogos, a proteção de tela, a Política de Privacidade e a autorização específica do jogador e do proprietário.</Alert>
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
      <div className="param-ctrl spectator-ctrl">
        <input className="btn sm" type="number" min={1} max={50} step={1} aria-label="Limite de espectadores por console" aria-invalid={invalid || undefined}
          value={value} disabled={locked} onChange={(e) => setLimit({ saved: current, value: e.target.value })} />
        <button className="btn sm" disabled={locked || invalid || parsedLimit === Number(current)}
          onClick={() => ask('spectator_max_per_console', parsedLimit,
            parsedLimit > 10
              ? `Limite de espectadores por console: ${current} → ${parsedLimit}. ${PERF_WARN}`
              : `Limite de espectadores por console: ${current} → ${parsedLimit}`)}>Salvar limite</button>
      </div>
    </div>
    <div className="param">
      <div>
        <h3>Consoles PS5 liberados</h3>
        <p>Nenhum selecionado significa que nenhum console está liberado. PS4 não oferece transmissão para espectadores.</p>
        {legacy && <Alert inline kind="warn">A lista salva contém consoles fora desta seleção de PS5. Salvar consoles removerá essas liberações antigas.</Alert>}
        {error ? <Alert inline kind="error">Não foi possível carregar os consoles. Tente novamente.</Alert>
          : !ps5 ? <p role="status">Carregando consoles…</p> : !ps5.length ? <p>Nenhum console PS5 cadastrado.</p>
            : <p>Liberados agora: {savedPs5.length ? savedPs5.map((c) => c.name || c.code).join(', ') : 'nenhum'}.</p>}
      </div>
      <div className="param-ctrl spectator-ctrl">
        <button className="btn sm" disabled={!ps5?.length || !!error} onClick={open}>Gerenciar consoles</button>
      </div>
    </div>
    {managing && ps5 && <Modal title="Consoles PS5 liberados" onClose={close} allowEscape>
      <div className="stack">
        <div className="spectator-transfer">
          {card('Não liberados', free)}
          <div className="spectator-moves">
            <button type="button" className="btn sm" aria-label="Liberar selecionados" disabled={locked || !marks(free).length}
              onClick={() => draft([...nextIds, ...marks(free)])}><span className="spectator-arrow">&gt;</span></button>
            <button type="button" className="btn sm" aria-label="Remover selecionados" disabled={locked || !marks(released).length}
              onClick={() => draft(nextIds.filter((id) => !marked.includes(id)))}><span className="spectator-arrow">&lt;</span></button>
          </div>
          {card('Liberados', released)}
        </div>
        <div className="row">
          <button type="button" className="btn sm" disabled={locked || !free.length} onClick={() => draft(ps5.map((c) => c.id))}>Adicionar todos</button>
          <button type="button" className="btn sm" disabled={locked || !released.length} onClick={() => draft([])}>Remover todos</button>
          <button type="button" className="btn primary sm" disabled={locked || !changed}
            onClick={() => { setManaging(false); ask('spectator_console_ids', nextIds, 'Salvar consoles PS5 liberados para o Modo Espectador'); }}>Salvar</button>
        </div>
      </div>
    </Modal>}
    <p className="small muted">O estado acima usa a configuração salva. A transmissão ainda depende de sessão ativa, autorização do jogador atual, mesmo jogo e disponibilidade do agente.</p>
  </div>;
}
