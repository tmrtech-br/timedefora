'use client';
import Link from 'next/link';
import { useState } from 'react';
import MfaDialog from '@/components/mfa/MfaDialog';
import { safeNextPath } from '@/lib/auth';

const OWNER_RETURN_PATHS = new Set(['/proprietario']);

/** Somente o portal pode ser destino de retorno; queries e caminhos arbitrários são descartados. */
export function ownerReturnPath(path?: string | null): string {
  const safe = safeNextPath(path, '/proprietario');
  return OWNER_RETURN_PATHS.has(safe) ? safe : '/proprietario';
}

/** Abre o segundo fator numa janela: a pessoa não sai da tela. */
function MfaRecovery({ setup, onRecovered, autoOpen }: { setup: boolean; onRecovered?: () => void; autoOpen?: boolean }) {
  const [open, setOpen] = useState(Boolean(autoOpen));
  const [done, setDone] = useState(false);
  if (done) return <span className="small" role="status">Autenticação confirmada. Repita a ação para continuar.</span>;
  return <>
    <button type="button" className="btn primary sm" onClick={() => setOpen(true)}>{setup ? 'Ativar MFA' : 'Confirmar MFA'}</button>
    <span className="small">Senha e código PlayStation não são guardados: digite de novo depois de confirmar.</span>
    {open && <MfaDialog onClose={() => setOpen(false)} onDone={() => { setOpen(false); setDone(true); onRecovered?.(); }} />}
  </>;
}

export function OwnerActionRecovery({ code, onRecovered, autoOpen }: {
  code: string; onRecovered?: () => void;
  /** A janela do segundo fator abre assim que o erro chega; o botão continua para reabrir. */
  autoOpen?: boolean;
}) {
  if (code === 'owner_terms_outdated') return <Link className="btn primary sm" href="/proprietario/termos">Ler e aceitar termos</Link>;
  if (code === 'mfa_setup_required' || code === 'mfa_required') return <MfaRecovery setup={code === 'mfa_setup_required'} onRecovered={onRecovered} autoOpen={autoOpen} />;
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
