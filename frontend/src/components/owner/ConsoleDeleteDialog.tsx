'use client';
import { useState } from 'react';
import { Field, Modal, Switch } from '@/components/ui';
import { consolePsnAccounts } from '@/lib/psnRemoval';
import type { OwnerConsole, PsnAccount } from './shared';

/** Uma confirmação para excluir o console e, se nenhum outro a usa, a conta PSN dele (card 608). */
export default function ConsoleDeleteDialog({ console: item, consoles, accounts, onClose, onConfirm }: {
  console: OwnerConsole; consoles: OwnerConsole[]; accounts: PsnAccount[];
  onClose: () => void; onConfirm: (reason: string, accounts: PsnAccount[]) => void;
}) {
  const [reason, setReason] = useState('');
  const [keep, setKeep] = useState<string[]>([]);
  const [error, setError] = useState('');
  const used = consolePsnAccounts(item, consoles, accounts);
  return <Modal title={`Excluir o console ${item.name}?`} onClose={onClose} allowEscape compact>
    <form className="stack" onSubmit={(event) => {
      event.preventDefault();
      if (reason.trim().length < 3) { setError('Escreva pelo menos 3 caracteres (fica registrado na auditoria).'); return; }
      onConfirm(reason.trim(), used.filter((u) => !u.sharedWith.length && !keep.includes(u.account.id)).map((u) => u.account));
    }}>
      <div className="small muted">Com reservas futuras a exclusão é recusada: tire o console do ar e aguarde elas terminarem. Sem reservas, ele sai do ar e do portal e perde o vínculo com a conta PSN, o PlayStation App e os períodos de jogos. Seus jogos continuam no cadastro.</div>
      {used.map(({ account, sharedWith }) => sharedWith.length
        ? <p key={account.id} className="small" style={{ margin: 0 }}>Este console usa a conta PSN <b>{account.label}</b>, que também é usada por {sharedWith.join(', ')}. Ela continua no cadastro.</p>
        : <Switch key={account.id} checked={!keep.includes(account.id)}
          onChange={(checked) => setKeep((current) => checked ? current.filter((id) => id !== account.id) : [...current, account.id])}
          label={<>Excluir também a conta PSN <b>{account.label}</b> (o login Sony guardado no agente será apagado)</>} />)}
      <Field label="Motivo da exclusão" required error={error || undefined}>
        <textarea autoFocus rows={3} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
      </Field>
      <div className="row">
        <button type="submit" className="btn danger">Excluir</button>
        <button type="button" className="btn" onClick={onClose}>Voltar</button>
      </div>
    </form>
  </Modal>;
}
