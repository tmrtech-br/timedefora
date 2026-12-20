# Instalador Time de Fora — card #331

Assistente Windows 10/11 x64 em Python 3.11 + PySide6. Qt fornece controles nativos,
acesso por teclado, trabalho em segundo plano e um executável independente de Python
instalado. Paleta: fundo `#100d1c`, superfície `#20192e`, roxo `#8e42ce`, destaque
`#c9a6ff`, texto `#f3effa`, texto secundário `#b8adc9`; tipografia Segoe UI.
Navegação lateral acompanha a sequência e deixa a área principal para uma ação por tela.

## Gerar e abrir

Na raiz deste worktree, com Python 3.11 instalado e acesso à internet:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File installer/build.ps1
installer/dist/TimeDeFora-Instalar.exe
```

O build instala dependências apenas em `installer/.venv`, roda os testes e cria um único
EXE em `installer/dist`. O EXE inclui Python, Qt, criptografia e scripts auxiliares;
não inclui backups, senhas, banco, código do backend nem ferramentas de terceiros.
Sem assinatura digital: distribuição final e assinatura cabem ao coordenador.

Para desenvolvimento: `installer/.venv/Scripts/python.exe -m installer.app`.
Smoke do EXE: `TimeDeFora-Instalar.exe --self-test` (código de saída 0; sem instalar,
abrir janela ou iniciar serviços; confere Qt, recursos empacotados, cofre e DPAPI sintético).
Para testes: `installer/.venv/Scripts/python.exe -m pytest installer/tests -q`.
Para capturar telas: `installer/.venv/Scripts/python.exe -m installer.capture_screens`.
As capturas em `screenshots/` são da interface real com dados fictícios, sem instalação.

## Backup Sistema e Full (card #342)

| Modo | Entra |
|---|---|
| **Sistema** (padrão) | `%LOCALAPPDATA%\Timedefora` (com mídia e avatares; sem venvs e logs), `agent/config.json`, `agent/data`, `backend/.env`, `.ssh`, `.config`, `.cloudflared`, `.gitconfig`, bundle do código, versões dos venvs |
| **Full** | Sistema + Orca (`AppData\Roaming\orca`, `.orca`), perfis Claude/Codex/AGY e pastas da equipe na raiz. Exige o Orca fechado |

- Um arquivo `TimeDeFora-<modo>-<data>.tdfbackup`, **inteiro cifrado** (AES-256-GCM, PBKDF2-SHA256
  600 mil iterações). Só a senha abre; nada depende do Windows antigo. **Sem a senha não há recuperação.**
- Os `.dpapi` (inclusive PSN e credencial do PS4) são abertos em memória e recifrados para o usuário novo.
- A restauração confere o arquivo inteiro (senha, integridade, modo) antes de gravar, preserva arquivos
  mais novos e exige confirmação para substituir existentes. Sistema nunca grava dados do Orca.
- Somente destino local (rede é recusada). **O banco (Supabase) não entra.**
- Ao final, `relatorio-restauracao.txt` em `Timedefora` lista API, agente, versões dos venvs, tarefas,
  firewall, PSN, certificado COMODO e mídia, mais o que é manual (`gh auth login`, logins do Orca/AGY).
- Pastas do formato antigo (`Salvar-Tudo.ps1`, com `MANIFESTO.sha256`) continuam restauráveis.

## Usar em um PC limpo / VM

1. Criar VM Windows 10/11 x64 com usuário de nome diferente da origem. Instalar o
   Instalador de Aplicativo da Microsoft Store se `winget` não estiver disponível.
2. Copiar o EXE e uma pasta de backup íntegra para um disco separado. A pasta de backup
   deve ficar fora da raiz escolhida e fora do perfil do usuário. Fechar Orca por completo.
3. Abrir o EXE como o usuário que executará o Time de Fora. Não usar credenciais de outro
   administrador: o DPAPI e a tarefa ficam vinculados ao usuário que abre o assistente.
4. Escolher **Preparar um novo PC** ou **Restaurar um backup**. Ambos executam a preparação
   completa a partir do backup. Escolher uma raiz existente na VM (`E:\LocadoraOnline`
   é apenas o padrão), informar a pasta e a senha do cofre, conferir as substituições.
5. Acompanhar as etapas. Winget/powercfg podem exigir elevação; erros ficam na etapa e
   permitem repetir após corrigir permissões. O assistente não reinicia nem mata serviços.
6. Conferir `/health` local, abrir o painel em `http://127.0.0.1:8770/`, sair e entrar no
   Windows para validar a tarefa **Time de Fora - Iniciar**. Os serviços só são iniciados
   quando o fluxo chega à etapa de início; testes deste repositório nunca a executam.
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
- A pasta completa contém SSH, sessões e configurações de contas como no Salvar-Tudo.ps1:
  **o cofre protege os valores `.dpapi`, não cifra a pasta inteira**. Guarde-a em volume
  protegido. Não envie backups, manifesto real nem arquivos de contas para Git/PR.
- Manifesto obrigatório: rejeita diferenças, arquivos extras, duplicatas, caminhos que
  escapam da pasta, symlinks e junctions. SHA-256 detecta corrupção; não autentica um backup
  malicioso. Use somente cópias de origem confiável: scripts restaurados serão executados.
- O Salvar-Tudo.ps1 de referência adiciona a última linha de `salvar-tudo.log` depois de
  gerar o manifesto. Esses backups legados apresentam hash inconsistente e são recusados.
  Gere uma nova cópia íntegra na origem; o instalador não ignora nem corrige hashes sozinho.
- A restauração usa robocopy com `/XO`, sem `/MIR` nem exclusões de destino: arquivos
  mais novos no destino são preservados. Arquivos avulsos de perfil seguem a mesma regra
  por data de modificação; arquivos ausentes, iguais ou mais antigos podem ser copiados.
  O modo Salvar tudo mantém a cópia padrão, sem `/XO`. As etapas posteriores continuam
  recriando DPAPI do cofre e ajustando caminhos nas configurações. Prefira PC novo e
  mantenha cópia do destino.
- O ajuste de caminhos preserva BOM (ou sua ausência), UTF-16 LE/BE e quebras de linha
  originais por gravação em bytes; em JSON modifica somente os tokens de texto afetados,
  preservando a formatação e as linhas restantes.
- A tarefa equivale ao registro de Configurar-Inicio-Automatico.ps1, com identidade atual
  e nível limitado, sem invocar os prompts de substituição de segredos do script legado.
- O código é clonado do bundle quando presente, com origin corrigido para GitHub. Não faz
  pull/reset em repositório existente. Requirements ausentes ou painel ausente interrompem
  a preparação. Pip reexecuta instalações idempotentes; ferramentas já disponíveis são
  preservadas e winget aceita o código de pacote já instalado.

## Logins PSN e ferramentas de console (card #333)

- O agente cifra `agent/data/psn_accounts.json.dpapi` e `psn_app_accounts.json.dpapi` para o
  usuário do Windows. **Salvar tudo** decifra em memória e os grava dentro do `segredos.tdfvault`
  (entradas `psn-agent-accounts.dpapi` e `psn-agent-app-accounts.dpapi`, formato TDFV1 inalterado).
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

![Boas-vindas](screenshots/01-boas-vindas.png)
![Pastas](screenshots/02-restaurar.png)
![Salvar](screenshots/03-salvar.png)
![Progresso](screenshots/04-progresso.png)
![Resumo](screenshots/05-resumo.png)
