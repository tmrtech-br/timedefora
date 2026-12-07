export type ConsoleProfile = {
  id: string; version: number; display_name: string; psn_online_id: string;
  state: string; is_current: boolean; warning_code?: string | null;
  rejection_reason?: string | null; rejected_by?: string | null; rejected_at?: string | null;
};

export type ConsoleProfileState = {
  profile: ConsoleProfile | null; version: number; requirement_enabled: boolean;
  deadline: string | null; expired_at: string | null;
};

export const PROFILE_STATES: Record<string, string> = {
  proposto: 'Aguardando aprovação', recusado: 'Recusado', aprovado_para_teste: 'Aprovado para teste',
  verificado: 'Verificado', habilitado: 'Habilitado', suspenso: 'Suspenso', retirado: 'Retirado',
};

// Mesma normalização da API: strip, até 80 pontos de código e nenhum caractere < 32.
export function normalizeProfileName(value: string): string {
  // Espaços de str.strip() do Python (não remove BOM como String.trim()).
  return value.replace(/^[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\u0009-\u000d\u001c-\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/g, '');
}

export function profileNameError(value: string): string | undefined {
  const name = normalizeProfileName(value);
  if (!name) return 'Preencha este campo.';
  if (Array.from(name).length > 80) return 'Use até 80 caracteres.';
  if (Array.from(name).some((ch) => ch.codePointAt(0)! < 32)) return 'Não use caracteres de controle.';
}

export const PROFILE_MISMATCH = 'O nome na PSN difere do nome exibido no console. A equipe precisa conferir os dois nomes.';

export function rejectionReasonError(value: string): string | undefined {
  const reason = normalizeProfileName(value);
  if (Array.from(reason).length < 10 || Array.from(reason).length > 1000) return 'Informe o motivo da recusa (10 a 1000 caracteres).';
  if (Array.from(reason).some((ch) => ch.codePointAt(0)! < 32 && !'\n\r\t'.includes(ch))) return 'Não use caracteres de controle.';
}
