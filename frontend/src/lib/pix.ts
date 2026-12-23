/** Chave Pix do cadastro de streamer: máscara e validação por tipo, para avisar antes de enviar.
 *  Segue os tipos da tela do proprietário; quem decide é o servidor, com a mesma regra dele (`_pix_key_ok`). */
export const PIX_TYPES = {
  cpf: { label: 'CPF', placeholder: '000.000.000-00', mode: 'numeric' },
  cnpj: { label: 'CNPJ', placeholder: '00.000.000/0000-00', mode: 'numeric' },
  email: { label: 'E-mail', placeholder: 'nome@exemplo.com', mode: 'email' },
  phone: { label: 'Telefone', placeholder: '(11) 91234-5678', mode: 'tel' },
  random: { label: 'Chave aleatória', placeholder: '00000000-0000-0000-0000-000000000000', mode: 'text' },
} as const;
export type PixType = keyof typeof PIX_TYPES;

/** Na API a chave aleatória se chama `evp`. */
export const pixApiType = (type: PixType) => (type === 'random' ? 'evp' : type);
export const pixTypeFromApi = (type: string | null | undefined): PixType | '' => (type === 'evp' ? 'random' : ((type ?? '') as PixType | ''));

/** Como na tela do proprietário: a API reconhece telefone só no formato +55. */
export function pixKeyValue(type: PixType, raw: string) {
  const key = raw.trim();
  return type === 'phone' && !key.startsWith('+') ? `+55${key.replace(/\D/g, '')}` : key;
}

const group = (digits: string, sizes: number[], separators: string[]) => {
  let out = '';
  let start = 0;
  sizes.forEach((size, i) => {
    const part = digits.slice(start, start + size);
    if (part) out += (i ? separators[i - 1] : '') + part;
    start += size;
  });
  return out;
};

/** Máscara do tipo escolhido: o que não pertence à chave não entra no campo. */
export function maskPix(type: PixType, raw: string): string {
  if (type === 'cpf') return group(raw.replace(/\D/g, '').slice(0, 11), [3, 3, 3, 2], ['.', '.', '-']);
  if (type === 'cnpj') return group(raw.replace(/\D/g, '').slice(0, 14), [2, 3, 3, 4, 2], ['.', '.', '/', '-']);
  if (type === 'phone') {
    const digits = raw.trim().replace(/^\+55/, '').replace(/\D/g, '').slice(0, 11);
    if (digits.length <= 2) return digits;
    const cut = digits.length > 10 ? 7 : 6;
    const rest = digits.length > cut ? `-${digits.slice(cut)}` : '';
    return `(${digits.slice(0, 2)}) ${digits.slice(2, cut)}${rest}`;
  }
  if (type === 'random') return group(raw.replace(/[^0-9a-fA-F]/g, '').slice(0, 32).toLowerCase(), [8, 4, 4, 4, 12], ['-', '-', '-', '-']);
  return raw.replace(/\s/g, '').slice(0, 140);
}

/** CPF/CNPJ: dígitos verificadores. */
function documentOk(digits: string) {
  if (/^(\d)\1*$/.test(digits)) return false;
  const weights = digits.length === 11 ? [10, 9, 8, 7, 6, 5, 4, 3, 2] : [5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2];
  let base = digits.slice(0, -2);
  for (const current of [weights, [weights[0] + 1, ...weights]]) {
    const rest = current.reduce((sum, weight, i) => sum + weight * Number(base[i]), 0) % 11;
    base += String(rest < 2 ? 0 : 11 - rest);
  }
  return base === digits;
}

const DDDS = new Set('11 12 13 14 15 16 17 18 19 21 22 24 27 28 31 32 33 34 35 37 38 41 42 43 44 45 46 47 48 49 51 53 54 55 61 62 63 64 65 66 67 68 69 71 73 74 75 77 79 81 82 83 84 85 86 87 88 89 91 92 93 94 95 96 97 98 99'.split(' '));

/** `null` quando a chave vale para o tipo; senão, o que corrigir. */
export function pixError(type: PixType, raw: string): string | null {
  const key = raw.trim();
  const digits = key.replace(/\D/g, '');
  if (type === 'cpf') return digits.length === 11 && documentOk(digits) ? null : 'CPF inválido: informe os 11 números e confira os dígitos verificadores.';
  if (type === 'cnpj') return digits.length === 14 && documentOk(digits) ? null : 'CNPJ inválido: informe os 14 números e confira os dígitos verificadores.';
  if (type === 'email') return /^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$/.test(key) ? null : 'Chave Pix de e-mail inválida: informe um e-mail completo.';
  if (type === 'phone') {
    const phone = pixKeyValue('phone', key).replace(/[\s()-]/g, '');
    return /^\+55\d{2}(9\d{8}|[2-5]\d{7})$/.test(phone) && DDDS.has(phone.slice(3, 5)) ? null : 'Telefone inválido: informe o DDD e o número.';
  }
  return /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(key) ? null : 'Chave aleatória inválida: cole os 36 caracteres, com os hífens.';
}
