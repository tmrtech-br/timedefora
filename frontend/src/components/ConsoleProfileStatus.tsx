import { Alert, StatusPill } from './ui';
import { dateTime } from '@/lib/format';
import { PROFILE_MISMATCH, PROFILE_STATES, type ConsoleProfileState } from '@/lib/consoleProfile';

const STATE_TONE: Record<string, string> = { proposto: 'amber', recusado: 'red', aprovado_para_teste: 'cyan', verificado: 'green',
  habilitado: 'green', suspenso: 'amber', retirado: 'red' };

export default function ConsoleProfileStatus({ data }: { data: ConsoleProfileState }) {
  return <div className="stack" style={{ overflowWrap: 'anywhere', minWidth: 0 }}>
    <div role="status">{data.expired_at ? <span className="pill amber">Expirado</span>
      : data.profile ? <StatusPill status={data.profile.state} map={PROFILE_STATES} tone={STATE_TONE[data.profile.state]} /> : 'Perfil ainda não cadastrado'}</div>
    {data.requirement_enabled && data.deadline && <p className="small">Prazo de adequação: {dateTime(data.deadline)}</p>}
    {!data.requirement_enabled && <p className="small muted">A exigência de perfil está desligada para este console.</p>}
    {data.profile?.warning_code === 'psn_online_id_mismatch' && <Alert inline kind="warn">{PROFILE_MISMATCH}</Alert>}
    {data.profile?.rejection_reason && <Alert inline kind="warn"><strong>Motivo da recusa:</strong>
      <p style={{ whiteSpace: 'pre-wrap' }}>{data.profile.rejection_reason}</p>
      <p>Ajuste o perfil e envie uma nova proposta para a equipe.</p></Alert>}
  </div>;
}
