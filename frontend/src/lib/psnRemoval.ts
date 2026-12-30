/** Card 608: excluir console já oferece excluir a conta PSN. Ordem obrigatória: console e depois conta. */
type ConsoleRef = { id: string; name: string; psn_account_id?: string | null; owner_requested_psn_account_id?: string | null };
type AccountRef = { id: string; label: string; multiplayer_guest?: boolean };

const uses = (console: ConsoleRef, accountId: string) =>
  console.psn_account_id === accountId || console.owner_requested_psn_account_id === accountId;

/** Contas que o console usa (em uso ou pedida na troca) e os outros consoles ativos que também as usam. */
export function consolePsnAccounts<A extends AccountRef>(console: ConsoleRef, consoles: ConsoleRef[], accounts: A[]) {
  return accounts.filter((account) => uses(console, account.id)).map((account) => ({
    account,
    sharedWith: consoles.filter((other) => other.id !== console.id && uses(other, account.id)).map((other) => other.name),
  }));
}

/** Contas que nenhum console ativo usa. Sem as duas listas carregadas, não oferece nada.
 *  A conta B do multiplayer fica de fora: a lista de consoles não diz quem a usa e a API recusa enquanto houver vínculo. */
export function unusedPsnAccounts<A extends AccountRef>(consoles: ConsoleRef[] | null, accounts: A[] | null): A[] {
  if (!consoles || !accounts) return [];
  return accounts.filter((account) => !account.multiplayer_guest && !consoles.some((console) => uses(console, account.id)));
}

/** Se o console falhar, nada de conta é apagado. Se só a conta falhar, a mensagem diz o que já foi feito. */
export async function deleteConsoleThenAccounts(
  removeConsole: () => Promise<unknown>, removeAccount: (account: AccountRef) => Promise<unknown>, accounts: AccountRef[],
) {
  await removeConsole();
  const failed: string[] = [];
  for (const account of accounts) {
    try { await removeAccount(account); }
    catch (error) { failed.push(`${account.label} (${error instanceof Error ? error.message : 'falha na comunicação'})`); }
  }
  if (failed.length) throw new Error(`O console foi excluído, mas a conta PSN não: ${failed.join('; ')}. Para tentar de novo, use “Excluir conta PSN” nesta mesma tela.`);
}

/** Card 608: o aviso de conta em uso diz onde clicar; o restante do erro fica como veio da API. */
export async function withUnlinkHint(request: () => Promise<unknown>, scope: 'owner' | 'admin') {
  try { return await request(); }
  catch (error) {
    if ((error as { code?: string }).code !== 'account_in_use') throw error;
    throw new Error(`${(error as Error).message} ${scope === 'owner'
      ? 'Onde clicar: em “Meus cadastros”, exclua primeiro cada console citado, pelo botão “Excluir”; no último, deixe marcada a exclusão da conta PSN. Se a conta sobrar, use “Excluir conta PSN”.'
      : 'Onde clicar: no menu Consoles, abra o console citado e use “Desvincular conta PSN” na conexão.'}`);
  }
}
