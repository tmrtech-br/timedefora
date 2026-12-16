'use client';
import Link from 'next/link';
import { safeNextPath } from '@/lib/auth';

const OWNER_RETURN_PATHS = new Set(['/proprietario']);

/** Somente o portal pode ser destino de retorno; queries e caminhos arbitrários são descartados. */
export function ownerReturnPath(path?: string | null): string {
  const safe = safeNextPath(path, '/proprietario');
  return OWNER_RETURN_PATHS.has(safe) ? safe : '/proprietario';
}

export function OwnerActionRecovery({ code }: { code: string }) {
  if (code === 'owner_terms_outdated') return <Link className="btn primary sm" href="/proprietario/termos">Ler e aceitar termos</Link>;
  if (code === 'mfa_setup_required' || code === 'mfa_required') return <>
    <Link className="btn primary sm" href={`/configuracoes?proximo=${encodeURIComponent(ownerReturnPath())}#mfa`}>
      {code === 'mfa_setup_required' ? 'Ativar MFA nas Configurações' : 'Confirmar MFA nas Configurações'}
    </Link>
    <span className="small">Ao voltar, abra o vínculo novamente; senha e código PlayStation não serão guardados.</span>
  </>;
  return null;
}

export function SettingsMfaRecovery({ enabled, verified }: { enabled: boolean; verified: boolean }) {
  return <div className="stack">
    <p>Para retomar o vínculo do PlayStation App, {enabled ? verified ? 'volte ao portal e abra o vínculo novamente.' : 'confirme o autenticador da sua conta Time de Fora.' : 'ative o autenticador abaixo e guarde os códigos de recuperação.'}</p>
    {enabled && (verified
      ? <Link className="btn primary" href={ownerReturnPath()}>Voltar ao vínculo no portal</Link>
      : <Link className="btn primary" href={`/mfa?proximo=${encodeURIComponent(ownerReturnPath())}`}>Confirmar MFA e voltar ao vínculo</Link>)}
  </div>;
}
