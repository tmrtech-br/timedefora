/** Orientação extra para erros de seleção PS5 em que o proprietário não consegue resolver sozinho. */
const SUPPORT_HINTS: Record<string, string> = {
  ps5_device_platform_owned: 'Este aparelho ainda está cadastrado como console da plataforma. Peça ao suporte/administrador da Time de Fora para liberá-lo e tente salvar de novo.',
  ps5_device_other_owner: 'Este aparelho consta em outro cadastro. Fale com o suporte para conferir quem é o titular e liberar o vínculo.',
  ps5_device_other_holder: 'Este aparelho consta em outro cadastro. Fale com o suporte para conferir quem é o titular e liberar o vínculo.',
  ps5_device_alias_conflict: 'Há outro cadastro do mesmo aparelho com titular ou plataforma diferente. Fale com o suporte para unificar os cadastros.',
  ps5_device_identity_mismatch: 'O aparelho encontrado não bate com o cadastro físico. Fale com o suporte antes de trocar o console.',
};

export function ps5DeviceSupportHint(code: string | null | undefined): string {
  return code ? (SUPPORT_HINTS[code] ?? '') : '';
}
