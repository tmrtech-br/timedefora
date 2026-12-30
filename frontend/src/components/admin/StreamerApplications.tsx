'use client';
import Link from 'next/link';
import { useState } from 'react';
import { BusyButton } from '@/components/busy/Busy';
import { Alert, BlockError, Field, Modal, Skeleton, Switch } from '@/components/ui';
import { ApiError, del, post } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { dateTime } from '@/lib/format';
import { useApi } from '@/lib/hooks';
import { AUDIENCES, PLATFORMS, labelOf, maskName, maskWhatsapp } from '@/lib/streamerApplication';
import { DataTable, DropdownActions, FilterBar, need, useAction, useAsk } from './common';
import { REASONS, REJECTION_REASONS_PATH, canManageRejectionReasons, type Reason } from './RejectionReasons';
import styles from './StreamerApplications.module.css';

type Status = 'new' | 'review' | 'approved' | 'rejected' | 'duplicate';
type Conflict = { kind: 'streamer' | 'application'; id: string; name: string; by: string };
export type Application = {
  id: string; name: string; email: string; channel_url: string; platforms: string[]; audience: string; whatsapp: string;
  message: string; status: Status; created_at: string; terms_version: string; terms_accepted_at: string;
  rejection_reason: string | null; rejection_email_at: string | null; streamer_id: string | null;
  owner_interest_at: string | null; owner_match_labels?: string[]; duplicate_auto: boolean; duplicates?: number; email_confirmed_at: string | null;
  duplicate_streamer_id?: string | null;
  // Card 614. API antiga não devolve: a tela não afirma nada sobre o conflito.
  conflict?: Conflict | null; reopen_expired?: boolean;
};
type Detail = Omit<Application, 'duplicates'> & {
  duplicates: { id: string; name: string; email: string; channel_url: string; created_at: string }[];
  events: { at: string; note: string; by_username: string | null }[];
  original: { id: string; name: string; created_at: string } | null;
  original_streamer: { id: string; name: string } | null;
};

const FILTERS: [Status, string, string][] = [['new', 'Novas', 'cyan'], ['review', 'Em análise', 'amber'],
  ['approved', 'Aprovadas', 'green'], ['rejected', 'Recusadas', 'red'], ['duplicate', 'Duplicadas', '']];
const BASE = '/admin/streamers/applications';
const statusOf = (status: Status) => FILTERS.find(([s]) => s === status)!;
const ONE: Record<Status, string> = { new: 'Nova', review: 'Em análise', approved: 'Aprovada', rejected: 'Recusada', duplicate: 'Duplicada' };
const platformNames = (codes: string[]) => codes.map((c) => labelOf(PLATFORMS, c)).join(', ');
const orphan = (r: Pick<Application, 'status' | 'streamer_id' | 'conflict'>) => r.status === 'approved' && !r.streamer_id && r.conflict !== undefined;
const conflictWith = (c: Conflict) => `${c.kind === 'streamer' ? 'Streamer' : 'Candidatura em aberto de'} “${c.name}” (mesmo ${c.by})`;
const yesNo = (value: boolean) => <span style={{ whiteSpace: 'nowrap' }}>{value ? 'Sim' : 'Não'}</span>;

function ApproveModal({ row, onDone, onClose }: { row: Detail; onDone: (message: string) => void; onClose: () => void }) {
  const [name, setName] = useState(row.name);
  const [needsCheck, setNeedsCheck] = useState(Boolean(row.owner_match_labels?.length));
  const [checked, setChecked] = useState(false);
  const { run, msg, busy } = useAction();
  const again = row.status === 'approved';
  const approve = () => run(async () => {
    need(name.trim().length >= 2, 'Informe o nome do cadastro.');
    need(!needsCheck || checked, 'Marque que conferiu a coincidência para aprovar.');
    try {
      await post(`${BASE}/${row.id}/approve`, { name: name.trim(), confirm_owner_match: checked });
      onDone('Cadastro criado. Defina a comissão e o cupom na aba Parceiros para enviar o convite.');
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === 'owner_match') setNeedsCheck(true);
      throw cause;
    }
  });
  return <Modal compact title={again ? 'Criar novo cadastro' : 'Aprovar candidatura'} onClose={onClose}>
    <form className="stack" onSubmit={(e) => { e.preventDefault(); void approve(); }}>
      {msg}
      <p className="small">{again ? 'Cria um novo cadastro de streamer a partir desta candidatura.' : 'Aprovar cria o cadastro de streamer.'} Nenhum e-mail sai agora: o convite para <b>{row.email}</b> só pode ser enviado depois que você definir a comissão e o cupom na aba Parceiros. Aprovar não torna a pessoa proprietária.</p>
      <Alert inline kind="warn">O e-mail foi confirmado, mas a posse do canal não é verificada: confira no canal se ele é mesmo desta pessoa.
        {row.duplicates.length > 0 && ` Há ${row.duplicates.length === 1 ? 'outra candidatura' : `outras ${row.duplicates.length} candidaturas`} com o mesmo e-mail ou canal: compare antes de aprovar.`}</Alert>
      <Field label="Nome do cadastro" required><input maxLength={60} value={name} onChange={(e) => setName(maskName(e.target.value))} /></Field>
      {needsCheck && <>
        <Alert inline kind="warn">{row.owner_match_labels?.length ? `Coincidência com proprietário de console (${row.owner_match_labels.join(', ')}). O cupom não vale em console próprio.` : 'Esta candidatura pede conferência pela regra de parceria.'}</Alert>
        <Switch label="Conferi a coincidência e quero aprovar mesmo assim" checked={checked} onChange={setChecked} />
      </>}
      <BusyButton type="submit" className="btn primary" busy={busy} busyLabel={again ? 'Criando…' : 'Aprovando…'} disabled={busy}>{again ? 'Criar novo cadastro' : 'Aprovar: cria o cadastro'}</BusyButton>
      <p className="small muted">O convite sai depois de definir comissão e cupom.</p>
    </form>
  </Modal>;
}

export function RejectModal({ row, onDone, onClose }: { row: Pick<Detail, 'id' | 'name'>; onDone: (message: string) => void; onClose: () => void }) {
  const { me } = useAuth();
  const canManage = canManageRejectionReasons(me);
  const reasons = useApi<Reason[]>(REASONS);
  const [id, setId] = useState('');
  const { run, msg, busy } = useAction();
  const active = reasons.data?.filter((r) => r.active) ?? [];
  const chosen = active.find((r) => r.id === id);
  const reject = () => run(async () => {
    need(chosen, 'Escolha o motivo da recusa.');
    const r = await post<{ email_sent: boolean }>(`${BASE}/${row.id}/reject`, { reason_id: id });
    onDone(r.email_sent ? 'Candidatura recusada e e-mail enviado.' : 'Candidatura recusada, mas o e-mail NÃO foi enviado. Reenvie pela candidatura.');
  });
  return <Modal compact title={`Recusar ${row.name}?`} onClose={onClose}>
    <form className="stack" noValidate onSubmit={(e) => { e.preventDefault(); void reject(); }}>
      {msg}
      {reasons.error && <BlockError what="os motivos" error={reasons.error} onRetry={() => void reasons.reload()} />}
      <Field label="Motivo" required><select value={id} onChange={(e) => setId(e.target.value)}>
        <option value="">Selecione o motivo</option>{active.map((r) => <option key={r.id} value={r.id}>{r.title}</option>)}</select></Field>
      {canManage && <p className="small"><Link className="link-purple" href={REJECTION_REASONS_PATH}>Gerenciar motivos</Link></p>}
      {chosen && <p className="small">A pessoa receberá: <b>{chosen.text}</b></p>}
      {reasons.data && !active.length && <Alert inline kind="warn">{canManage
        ? <>Nenhum motivo ativo. Cadastre em <Link className="link-purple" href={REJECTION_REASONS_PATH}>Sistema → Motivos de recusa</Link>.</>
        : 'Nenhum motivo ativo. Peça a um administrador para cadastrar em Sistema → Motivos de recusa.'}</Alert>}
      <BusyButton type="submit" className="btn danger" busy={busy} busyLabel="Recusando…" disabled={busy || !active.length}>Recusar e avisar por e-mail</BusyButton>
    </form>
  </Modal>;
}

function DuplicateModal({ row, rows, onDone, onClose }: { row: Detail; rows: Application[]; onDone: (message: string) => void; onClose: () => void }) {
  const others = rows.filter((x) => x.id !== row.id && x.status !== 'duplicate');
  const [original, setOriginal] = useState(others.find((x) => x.email === row.email)?.id ?? '');
  const { run, msg, busy } = useAction();
  const mark = () => run(async () => {
    need(original, 'Escolha a candidatura original.');
    await post(`${BASE}/${row.id}/duplicate`, { original_id: original });
    onDone('Marcada como duplicada.');
  });
  return <Modal compact title="Marcar como duplicada" onClose={onClose}>
    <form className="stack" onSubmit={(e) => { e.preventDefault(); void mark(); }}>
      {msg}
      <p className="small">Repetições com o mesmo e-mail ou canal já são marcadas sozinhas. Use aqui quando for a mesma pessoa com e-mail e canal diferentes: a candidatura é encerrada sem e-mail de recusa e fica ligada à original.</p>
      <Field label="Duplicada de" required><select value={original} onChange={(e) => setOriginal(e.target.value)}>
        <option value="">Selecione a candidatura original</option>
        {others.map((x) => <option key={x.id} value={x.id}>{x.name} — {x.email} — {dateTime(x.created_at)}</option>)}</select></Field>
      <BusyButton type="submit" className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy}>Marcar duplicada</BusyButton>
    </form>
  </Modal>;
}

function ApplicationDetail({ id, rows, onOpen, onStreamer, onClose, onChanged }: {
  id: string; rows: Application[]; onOpen: (id: string) => void; onStreamer: (id: string) => void; onClose: () => void; onChanged: (message: string) => void;
}) {
  const detail = useApi<Detail>(`${BASE}/${id}`);
  const [modal, setModal] = useState<'approve' | 'duplicate' | 'reject' | null>(null);
  const [ask, askDialog] = useAsk();
  const { run, msg, busy } = useAction();
  const row = detail.data;
  const done = (message: string) => { setModal(null); void detail.reload(); onChanged(message); };
  const pending = row?.status === 'new' || row?.status === 'review';
  const reopen = () => run(async () => {
    try {
      await post(`${BASE}/${id}/restore`, {});
    } catch (cause) {
      void detail.reload(); onChanged('');        // o conflito pode ter mudado desde que a janela abriu
      throw cause;
    }
    done('Candidatura reaberta: voltou para Novas.');
  });
  const resend = () => run(async () => {
    const r = await post<{ email_sent: boolean }>(`${BASE}/${id}/rejection-email`, {});
    need(r.email_sent, 'Não foi possível enviar o e-mail agora. Tente mais tarde.');
    done('E-mail de recusa enviado.');
  });
  const remove = async () => {
    const reason = await ask({ title: `Apagar as candidaturas de ${row!.email}?`, label: 'Motivo da exclusão (fica na auditoria; não inclua dados pessoais)', danger: true, confirm: 'Apagar todas',
      defaultValue: 'pedido do titular', validate: (v) => (v.includes('@') || v.toLowerCase().includes(row!.name.toLowerCase()) ? 'Não inclua nome nem e-mail.' : ''),
      message: 'Apaga todas as candidaturas deste e-mail, inclusive as duplicadas. Atenda só pedido vindo do próprio e-mail. O cadastro de streamer, se já criado, não muda: trate o pedido lá também.' });
    if (reason) await run(async () => { await del(`${BASE}/${id}`, { reason }); onClose(); onChanged('Candidaturas deste e-mail apagadas.'); });
  };
  const openConflict = (c: Conflict) => { if (c.kind === 'streamer') { onClose(); onStreamer(c.id); } else onOpen(c.id); };
  const conflictValue = (c: Conflict | null) => c
    ? <button type="button" className={styles.link} onClick={() => openConflict(c)}>{conflictWith(c)}</button>
    : 'Nada: nenhum streamer ou candidatura em aberto com o mesmo e-mail ou canal';
  const lines: [string, React.ReactNode][] = row ? [
    ['Situação', <span key="s"><span className={`pill ${statusOf(row.status)[2]}`}>{ONE[row.status]}</span>{row.duplicate_auto && <> <span className="pill amber">Automática</span></>}{orphan(row) && <> <span className="pill amber">Cadastro excluído</span></>}</span>],
    ...(row.conflict !== undefined && (row.status === 'duplicate' || row.conflict) ? [['Conflita com', conflictValue(row.conflict)] as [string, React.ReactNode]] : []),
    ['Nome', row.name],
    ['E-mail', row.email],
    ['E-mail confirmado', row.email_confirmed_at ? `Sim, em ${dateTime(row.email_confirmed_at)}` : 'Não'],
    ['WhatsApp', row.whatsapp ? maskWhatsapp(row.whatsapp) : 'Não informado'],
    ['Canal', <a key="c" className="link-purple" href={row.channel_url} target="_blank" rel="noopener noreferrer">{row.channel_url}</a>],
    ['Plataformas', platformNames(row.platforms)],
    ['Audiência (declarada)', labelOf(AUDIENCES, row.audience)],
    ['Mensagem', row.message || 'Sem mensagem'],
    ['Enviada em', dateTime(row.created_at)],
    ['Termos do Streamer', `Concordou com a versão ${row.terms_version} em ${dateTime(row.terms_accepted_at)}. O aceite com senha acontece depois, pelo convite.`],
    ...(row.rejection_reason ? [['Motivo da recusa', row.rejection_reason] as [string, React.ReactNode]] : []),
    ...(row.original ? [['Duplicada de', <button key="o" type="button" className={styles.link} onClick={() => onOpen(row.original!.id)}>{row.original.name}, enviada em {dateTime(row.original.created_at)}</button>] as [string, React.ReactNode]] : []),
    // API antiga: sem o conflito calculado, fica o atalho do cadastro.
    ...(row.conflict === undefined && row.original_streamer ? [['Já é streamer', <button key="st" type="button" className={styles.link} onClick={() => { onClose(); onStreamer(row.original_streamer!.id); }}>Abrir o cadastro de {row.original_streamer.name}</button>] as [string, React.ReactNode]] : []),
  ] : [];
  return <Modal title={row ? row.name : 'Candidatura'} onClose={onClose}><div className="stack">
    {detail.error && <BlockError what="a candidatura" error={detail.error} onRetry={() => void detail.reload()} />}
    {!row && !detail.error && <Skeleton h={300} />}
    {msg}{askDialog}
    {row && <>
      {Boolean(row.owner_match_labels?.length) && <Alert inline kind="warn">Possível conflito: coincide com proprietário de console ({row.owner_match_labels!.join(', ')}). Confira antes de aprovar.</Alert>}
      {row.owner_interest_at && <Alert inline kind="info">Também tem interesse em alugar o console (registrado em {dateTime(row.owner_interest_at)}). Nada foi liberado.</Alert>}
      {row.status === 'approved' && !orphan(row) && <Alert inline kind="info">Cadastro criado. O convite é enviado pela aba Parceiros, depois de definir comissão e cupom.</Alert>}
      {orphan(row) && <Alert inline kind="warn">{row.conflict
        ? <><b>Cadastro excluído.</b> Já existe outro cadastro com o mesmo {row.conflict.by}: {row.conflict.name}.</>
        : <><b>Cadastro excluído.</b> O streamer criado a partir desta candidatura não existe mais. Você pode criar um novo cadastro: a comissão nasce em 0 e nenhum e-mail sai agora.</>}</Alert>}
      {row.status === 'duplicate' && <Alert inline kind="info">{row.duplicate_auto ? 'Marcada automaticamente por repetir o e-mail ou o canal.' : 'Marcada como duplicada pela equipe.'} Nenhum e-mail foi enviado.</Alert>}
      {row.status === 'duplicate' && row.reopen_expired && <Alert inline kind="warn">Enviada há mais de 30 dias: pelo prazo da Política de Privacidade não pode voltar para a fila. Peça para a pessoa se candidatar de novo.</Alert>}
      {row.status === 'duplicate' && !row.reopen_expired && row.conflict && <Alert inline kind="warn"><b>Não dá para reabrir ainda.</b> {conflictWith(row.conflict)}. Resolva o conflito e reavalie.</Alert>}
      {row.status === 'duplicate' && !row.reopen_expired && row.conflict === null && <Alert inline kind="ok">Sem conflito: o motivo da duplicidade não existe mais.</Alert>}
      <dl className={styles.data}>{lines.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      {row.duplicates.length > 0 && <div><h3>Outras candidaturas com o mesmo e-mail ou canal</h3>
        <ul className={styles.history}>{row.duplicates.map((d) => <li key={d.id}>
          <button type="button" className={styles.link} onClick={() => onOpen(d.id)}>{d.name}</button> · {d.email} · {d.channel_url} · {dateTime(d.created_at)}
        </li>)}</ul></div>}
      <div><h3>Histórico</h3><ol className={styles.events}>{row.events.map((e, i) => <li key={i}><time>{dateTime(e.at)}</time><span>{e.note}{e.by_username ? ` — por ${e.by_username}` : ''}</span></li>)}</ol></div>
      <div className="row">
        {pending && <>
          <button type="button" className="btn primary" disabled={busy} onClick={() => setModal('approve')}>Aprovar</button>
          <button type="button" className="btn danger" disabled={busy} onClick={() => setModal('reject')}>Recusar</button>
          <button type="button" className="btn" disabled={busy} onClick={() => setModal('duplicate')}>Marcar duplicada</button>
        </>}
        {row.status === 'duplicate' && !row.reopen_expired && <button type="button" className="btn primary" disabled={busy} onClick={() => { void reopen(); }}>Reavaliar e reabrir</button>}
        {orphan(row) && !row.conflict && <button type="button" className="btn primary" disabled={busy} onClick={() => setModal('approve')}>Criar novo cadastro</button>}
        {row.status === 'rejected' && !row.rejection_email_at && <button type="button" className="btn" disabled={busy} onClick={() => { void resend(); }}>Reenviar e-mail de recusa</button>}
        <button type="button" className="btn sm" disabled={busy} onClick={() => { void remove(); }}>Apagar (LGPD)</button>
      </div>
      {modal === 'reject' && <RejectModal row={row} onDone={done} onClose={() => setModal(null)} />}
      {modal === 'approve' && <ApproveModal row={row} onDone={done} onClose={() => setModal(null)} />}
      {modal === 'duplicate' && <DuplicateModal row={row} rows={rows} onDone={done} onClose={() => setModal(null)} />}
    </>}
  </div></Modal>;
}

export default function StreamerApplications({ rows, error, reload, onChanged, onStreamer }: {
  rows: Application[] | null; error: ApiError | Error | null; reload: () => void; onChanged: (message: string) => void; onStreamer: (id: string) => void;
}) {
  const [filter, setFilter] = useState<Status | ''>('new');
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<string | null>(null);
  const { run, msg } = useAction();
  const term = search.trim().toLowerCase();
  const list = rows?.filter((r) => (!filter || r.status === filter) && (!term || `${r.name} ${r.email}`.toLowerCase().includes(term))) ?? null;
  const review = (r: Application) => run(async () => { await post(`${BASE}/${r.id}/review`, {}); onChanged('Candidatura em análise.'); });
  return <section className="card stack" aria-label="Candidaturas"><h2>Candidaturas</h2>
    {msg}
    <FilterBar>
      <Field label="Buscar candidato"><input type="search" maxLength={60} placeholder="Nome ou e-mail" value={search} onChange={(e) => setSearch(e.target.value)} /></Field>
      <Field label="Situação"><select value={filter} onChange={(e) => setFilter(e.target.value as Status | '')}>
        <option value="">Todas</option>{FILTERS.map(([status, text]) => <option key={status} value={status}>{text} ({rows?.filter((r) => r.status === status).length ?? 0})</option>)}</select></Field>
    </FilterBar>
    {filter === 'duplicate' && <Alert inline kind="info">Duplicadas: repetem o e-mail ou o canal de outra candidatura em aberto ou de um streamer cadastrado, ou foram marcadas pela equipe. Nenhum e-mail é enviado. Se o motivo deixou de existir, abra e use <b>Reavaliar e reabrir</b>.</Alert>}
    <DataTable mobileCards="tablet" limit={10} rows={list} error={error?.message} empty="Nenhuma candidatura para o filtro." cols={[
      ['Nome', (r) => <strong>{r.name}</strong>],
      ['E-mail', (r) => r.email],
      ...(filter === 'duplicate' ? [['Conflita com', (r: Application) => (r.reopen_expired ? 'Prazo de 30 dias vencido'
        : r.conflict ? conflictWith(r.conflict) : r.conflict === null ? <span className="pill green">Sem conflito: pode reabrir</span> : '—')] as [string, (r: Application) => React.ReactNode]] : []),
      // Sem permissão para ver a coincidência, ou já decidida (não é calculada): "—", nunca um "Não" falso.
      ['Proprietário', (r) => (r.owner_match_labels ? <span title={r.owner_match_labels.join(', ') || undefined}>{yesNo(r.owner_match_labels.length > 0)}</span> : '—')],
      ['Quer alugar', (r) => yesNo(Boolean(r.owner_interest_at))],
      ['Duplicata', (r) => yesNo(r.status === 'duplicate' || Boolean(r.duplicates))],
      ['Audiência', (r) => labelOf(AUDIENCES, r.audience)],
      ['Enviada em', (r) => dateTime(r.created_at)],
      ['Situação', (r) => <><span className={`pill ${statusOf(r.status)[2]}`} style={{ whiteSpace: 'nowrap' }}>{ONE[r.status]}</span>{orphan(r) && <> <span className="pill amber">Cadastro excluído</span></>}</>],
      ['', (r) => <DropdownActions label={`Ações de ${r.name}`} actions={[
        { id: 'view', label: 'Ver', execute: () => setSelected(r.id) },
        ...(r.status === 'new' ? [{ id: 'review', label: 'Colocar em análise', execute: () => { void review(r); } }] : []),
      ]} />],
    ]} />
    {error && <button type="button" className="btn sm" onClick={reload}>Tentar novamente</button>}
    {selected && <ApplicationDetail key={selected} id={selected} rows={rows ?? []} onOpen={setSelected} onStreamer={onStreamer} onClose={() => setSelected(null)} onChanged={onChanged} />}
  </section>;
}
