# Time de Fora — Backup e Restauração (cards #331 e #342)

Aplicativo Windows 10/11 x64 independente (Python 3.11 + PySide6, um único EXE). Não depende
da API, do agente nem do painel web. Dois painéis — **Criar backup** e **Restaurar backup** —,
modo Sistema ou Full nos dois, andamento, registro e histórico locais
(`%LOCALAPPDATA%\TimeDeForaBackup`, sem senhas). Ao salvar, o EXE é copiado para junto do backup.

## Gerar e abrir

Na raiz deste worktree, com Python 3.11 instalado e acesso à internet:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File installer/build.ps1
installer/dist/TimeDeFora-Backup.exe
```

O build instala dependências apenas em `installer/.venv`, roda os testes e cria um único
EXE em `installer/dist`. O EXE inclui Python, Qt, criptografia e scripts auxiliares;
não inclui backups, senhas, banco, código do backend nem ferramentas de terceiros.
Sem assinatura digital: distribuição final e assinatura cabem ao coordenador.

Para desenvolvimento: `installer/.venv/Scripts/python.exe -m installer.app`.
Smoke do EXE: `TimeDeFora-Backup.exe --self-test` (código de saída 0; sem instalar,
abrir janela ou iniciar serviços; confere Qt, recursos empacotados, cofre e DPAPI sintético).
Para testes: `installer/.venv/Scripts/python.exe -m pytest installer/tests -q`.
Para capturar telas: `installer/.venv/Scripts/python.exe -m installer.capture_screens`.
As capturas em `screenshots/` são da interface real com dados fictícios, sem instalação.

## Backup Sistema e Full (card #342)

| Modo | Entra |
|---|---|
| **Sistema** (padrão) | `%LOCALAPPDATA%\Timedefora` (com mídia e avatares; sem venvs e logs), `%LOCALAPPDATA%\TimedeforaTest` (ambiente de teste local: scripts, configuração e lista de dependências/versões; sem banco descartável, venvs, `pgsql` ou `node_modules`), `agent/config.json`, `agent/data`, `backend/.env`, `.ssh`, `.config`, `.cloudflared`, `.gitconfig`, bundle do código, versões dos venvs |
| **Full** | Sistema + Orca (`AppData\Roaming\orca`, `.orca`), perfis Claude/Codex/AGY e pastas da equipe na raiz. Exige o Orca fechado |

- Um arquivo `TimeDeFora-<modo>-<data>.tdfbackup`, **inteiro cifrado** (AES-256-GCM, PBKDF2-SHA256
  600 mil iterações). Só a senha abre; nada depende do Windows antigo. **Sem a senha não há recuperação.**
- Os `.dpapi` (inclusive PSN e credencial do PS4) são abertos em memória e recifrados para o usuário novo.
  Na restauração, arquivos `.dpapi` mais novos neste PC (ou sem data confiável no backup, como em pastas antigas)
  não são sobrescritos sem confirmação explícita.
- A restauração confere o arquivo inteiro (senha, integridade, modo) antes de gravar, preserva arquivos
  mais novos (listando-os no relatório final) e exige confirmação para substituir existentes. Sistema nunca
  grava dados do Orca (inclusive `.config/orca` em pastas antigas).
- O registro do chiaki-ng (`HKCU\Software\Chiaki`), quando presente, entra cifrado no backup e é restaurado
  apenas quando a chave ainda não tem dados neste PC (evitando mesclar listas do QSettings).
- Somente destino local (rede é recusada). **O banco (Supabase) não entra**, e os dois painéis avisam.
- Parte esperada ausente, atalho ou arquivo só na nuvem ignorado: o backup sai marcado como
  **parcial**, com a lista no resultado, no histórico, na restauração e no relatório.
- O bundle do código é montado no `%TEMP%` local; no disco de destino só existe conteúdo cifrado.
- Firewall: somente entrada UDP, rede Privada, para o `python.exe` do agente.
- Ao final, `relatorio-restauracao.txt` em `Timedefora` lista API, agente, versões dos venvs, tarefas,
  firewall, PSN, certificado COMODO e mídia, mais o que é manual (`gh auth login`, logins do Orca/AGY).
- Pastas do formato antigo (`Salvar-Tudo.ps1`, com `MANIFESTO.sha256`) continuam restauráveis.

## Usar em um PC limpo / VM

1. Criar VM Windows 10/11 x64 com usuário de nome diferente da origem. Instalar o
   Instalador de Aplicativo da Microsoft Store se `winget` não estiver disponível.
2. Levar o `TimeDeFora-Backup.exe` e o `.tdfbackup` num disco externo. O backup deve ficar fora
   da raiz escolhida e fora do perfil do usuário.
3. Abrir o EXE como administrador usando a conta que executará o Time de Fora. Não usar
   credenciais de outro usuário: o DPAPI e a tarefa ficam vinculados à conta que abre o aplicativo.
   Os serviços iniciados diretamente ao final da restauração, incluindo API, agente e túnel,
   herdam essa elevação. Execute essa etapa somente em ambiente isolado ou na janela autorizada.
4. No painel **Restaurar backup**: escolher modo, arquivo, pasta do Time de Fora, senha do backup e,
   para registrar o início automático, senha da conta Windows (não PIN); conferir
   a confirmação com o número de arquivos novos, substituídos e preservados.
5. Acompanhar as etapas. Winget, powercfg e o firewall podem pedir elevação; erros ficam na etapa e
   permitem repetir. O aplicativo não reinicia nem mata serviços.
6. Em VM ou PC limpo, com autorização, reiniciar sem fazer logon e conferir a tarefa
   **Time de Fora - Iniciar**; testar também o logon e os recursos interativos.
7. Refazer logins, conectores e drivers indicados no resumo. Validar hardware somente
   com autorização do owner. Um teste em VM não comprova funcionamento em console real.

## Compatibilidade e segurança

- Formato antigo (somente restauração) `TDFV1`: cabeçalho de 5 bytes, HMAC-SHA256 de 32 bytes sobre salt+IV+ciphertext,
  salt de 16, IV de 16, AES-256-CBC com PKCS7. PBKDF2-SHA256, 600000 iterações, 64 bytes
  separados em chave AES e HMAC. JSON UTF-8. Vetor público gerado pelo `Cofre.ps1` original
  e teste bidirecional real com Windows PowerShell, incluindo Unicode e DPAPI CurrentUser.
- `.dpapi` é o hexadecimal do CryptProtectData aplicado a UTF-16LE, compatível com
  `Get-Content | ConvertTo-SecureString` no Windows PowerShell 5.1. Não usa PowerShell 7
  nem exibe valores. Senhas ficam apenas em memória e não vão para argumentos de processos.
- Pasta no formato antigo contém SSH e sessões **em claro** (o cofre só protege os `.dpapi`):
  guarde-a em volume protegido ou gere um `.tdfbackup`, que é cifrado por inteiro.
- Manifesto obrigatório no formato antigo: rejeita diferenças, arquivos extras, duplicatas, caminhos
  que escapam da pasta, symlinks e junctions. Use somente cópias de origem confiável: scripts
  restaurados serão executados.
- Links e junctions nas pastas de origem não são seguidos; o resumo informa quantos ficaram fora.
- O Salvar-Tudo.ps1 de referência adiciona a última linha de `salvar-tudo.log` depois de
  gerar o manifesto. Esses backups legados apresentam hash inconsistente e são recusados.
  Gere uma nova cópia íntegra na origem; o instalador não ignora nem corrige hashes sozinho.
- A restauração de pasta antiga usa robocopy com `/XO`, sem `/MIR` nem exclusões de destino: arquivos
  mais novos no destino são preservados. Arquivos avulsos de perfil seguem a mesma regra
  por data de modificação; arquivos ausentes, iguais ou mais antigos podem ser copiados.
  As etapas posteriores continuam
  recriando DPAPI e ajustando caminhos nas configurações. Prefira PC novo e
  mantenha cópia do destino.
- O ajuste de caminhos preserva BOM (ou sua ausência), UTF-16 LE/BE e quebras de linha
  originais por gravação em bytes; em JSON modifica somente os tokens de texto afetados,
  preservando a formatação e as linhas restantes.
- A tarefa nova usa a conta Windows atual, senha fornecida na restauração (não o PIN),
  gatilhos de boot e logon e prioridade 4. A senha segue pelo canal de entrada do processo,
  sem argumentos, logs ou arquivo; o Windows mantém a credencial da tarefa. Uma tarefa
  existente com o mesmo nome não é substituída automaticamente, inclusive quando o registro
  falha: sua substituição exige procedimento manual autorizado. O registro pode exigir
  privilégios administrativos e o direito de executar tarefas em lote. O aplicativo verifica
  ambos antes de gravar. Sem senha utilizável, é possível restaurar sem registrar a tarefa;
  o relatório de avisos solicita configuração manual. A execução antes do
  logon e a disponibilidade de recursos interativos precisam de validação em máquina isolada.
  O fluxo do painel não solicita essa senha: restaura sem registrar a tarefa e mostra aviso.
- O Module Logging do PowerShell pode registrar o parâmetro `-Password` do cmdlet no log
  de eventos. Não use o registro automático enquanto essa política estiver ativa sem uma
  avaliação de segurança; não desative políticas de auditoria automaticamente. Os logs
  existentes devem ser tratados como dados sensíveis. Não foi validado em ambiente real.
- O código é clonado do bundle quando presente, com origin corrigido para GitHub. Não faz
  pull/reset em repositório existente. Requirements ausentes ou painel ausente interrompem
  a preparação. Pip reexecuta instalações idempotentes; ferramentas já disponíveis são
  preservadas e winget aceita o código de pacote já instalado.

## Logins PSN e ferramentas de console (card #333)

- O agente cifra `agent/data/psn_accounts.json.dpapi` e `psn_app_accounts.json.dpapi` para o
  usuário do Windows. **Criar backup** decifra em memória e os grava dentro do arquivo cifrado
  (entradas `psn-agent-accounts.dpapi` e `psn-agent-app-accounts.dpapi`).
  A restauração os recifra para o usuário novo depois do clone. Login que já abre no PC prevalece;
  arquivo que não abre é renomeado para `*.ilegivel-*`, nunca apagado. Nada em claro vai para
  disco, log ou argumento de processo.
- Arquivos `*.ilegivel-*` (cofre antigo posto de lado) ficam para sempre: guardam tokens cifrados para um
  usuário que não existe mais, não têm retenção automática e a exclusão da conta pelo painel não os toca.
  Apague-os manualmente depois de confirmar o novo login Sony.
- Conta sem nenhum login no arquivo PSN (`{}`) é exportada pelos scripts PowerShell como entrada vazia; o
  instalador Python a ignora. Os dois efeitos são equivalentes na restauração.
- Cofre antigo sem essas entradas restaura normalmente e avisa para refazer o login Sony.
- Arquivo PSN que não abre no usuário de origem fica fora do backup, com aviso no resumo.
- chiaki-ng, PS Remote Play e ViGEmBus são instalados pelo winget quando ausentes. Falha (por
  exemplo, falta de elevação ou reinício pendente) vira aviso no resumo e não interrompe.

## Evidência e limites

Os testes mockam cópia, ferramentas e ordem/repetição das etapas. Não chamam winget,
powercfg, registro de tarefa ou Iniciar-Tudo neste host. A suite do backend/frontend não
é executada porque nenhuma alteração sai de `installer/`. Validação completa em VM,
elevação, logon e hardware permanece pendente até QA independente.

Referências de implementação: [Qt: threads e sinais](https://doc.qt.io/qtforpython-6/examples/example_widgets_thread_signals.html)
e [PyInstaller: onefile e dados adicionais](https://www.pyinstaller.org/en/stable/usage.html).

![Modo Sistema](screenshots/janela-sistema.png)
![Modo Full](screenshots/janela-full.png)
