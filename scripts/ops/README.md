# Supervisor da API — card #288

Pacote preparado para instalação manual pelo coordenador/owner. **Não executar
os launchers no worktree:** conservam os caminhos, porta e inicialização reais
dos scripts locais de origem. Nenhum arquivo de produção foi alterado.

## Instalação e rollback

1. Revisar os três arquivos PowerShell e comparar a configuração dos launchers
   com as versões locais atuais, pois podem ter mudado desde a cópia. Não copiar
   credenciais para o repositório. O helper não contém configuração de banco.
2. Obter autorização e janela sem sessões para interromper **os vigias legados
   e seus filhos identificados**. Eles desconhecem o mutex; a primeira instalação
   não pode adotar/substituir esses processos automaticamente. Não matar por nome
   ou apenas pelo número da porta. Não executar `Iniciar-Tudo.ps1` para instalar.
3. Fazer backup de `Iniciar-Api.ps1` e `Iniciar-Tudo.ps1` em
   `%LOCALAPPDATA%\Timedefora`. Compare antes de copiar cada arquivo. Não
   sobrescreva o `Iniciar-Api.ps1` instalado: isso removeria o mecanismo de
   chave de pagamento e impediria decifrar credenciais já salvas. Qualquer
   instalação autorizada do launcher precisa também de `uvicorn_egress.py`
   no mesmo diretório e de `Api-Supervisor.ps1`. Preservar arquivos DPAPI e as ACLs restritas ao
   usuário operacional; `logs` e `supervisor-state` devem ter a mesma proteção.
4. Iniciar uma única API pelo fluxo operacional autorizado. Conferir eventos
   JSON e prontidão pelo procedimento do owner. O pacote não faz deploy,
   migração, reinício de painel, ConsoleAgent ou túnel automaticamente.
5. Rollback: em outra janela autorizada, parar ordenadamente o supervisor novo
   e seu filho, restaurar os dois backups e iniciar um único vigia legado.
   Manter os logs para diagnóstico; remover o helper somente após restaurar os
   launchers. Não restaurar DPAPI nem banco.

## Comportamento

`Global\Timedefora.Api.8000` é mantido desde antes da configuração até o fim do
loop, inclusive nas esperas. Falta de permissão no namespace falha de modo
fechado. Todos os launchers da instância devem usar esse mesmo nome. Um
candidato duplicado encerra sem inicializar dependências ou matar processos.
O launcher geral consulta o mutex além do listener; o mutex no launcher da API
é a garantia contra a corrida entre consulta e lançamento.

`-ReplaceProcessId` aceita somente um filho atualmente publicado pelo supervisor
novo. O pedido contém PID e instante de criação; o proprietário valida ambos,
encerra seu próprio objeto Process, registra `replacement` e libera o mutex.
O candidato aguarda até 30 segundos pela posse antes de inicializar. PID
desconhecido, estado ausente, listener órfão ou mudança de identidade falham de
modo fechado. Não há fallback para matar listener externo. Se o supervisor
morrer abruptamente, o mutex pode ser recuperado, mas um filho órfão vivo
continua protegido pela verificação de porta e requer intervenção coordenada.

Esse parâmetro é de **uso manual**, somente em janela autorizada sem sessões;
não é uma troca sem indisponibilidade. O proprietário encerra a API antes que o
candidato execute `Initialize`: a porta fica sem dono durante leitura de
configuração/DPAPI e consulta de status de migrações (até aproximadamente cinco
minutos de tentativas com `-Watch`, além de outras esperas). Se a inicialização
falhar, a API anterior já terá parado e o novo vigia poderá encerrar sem API.
Confirmar previamente os requisitos e acompanhar a subida; em falha, executar a
recuperação/rollback autorizado acima. Não automatizar novas substituições em
sequência. A inicialização permanece após a aquisição exclusiva para impedir
candidatos concorrentes de inicializar dependências antes de obter a posse.

Porta ocupada gera `bind_occupied` e espera de 60 segundos. Saída 3 do Uvicorn
sem listener é `startup_failure` e usa o recuo curto de cinco segundos, sem
afirmar erro 10048 não observado. O recuo maior se aplica apenas ao conflito
confirmado com listener presente. Demais saídas usam cinco segundos. O supervisor não prova prontidão
pelo nascimento do processo e não corrige a causa original dos crashes.

Os eventos ficam em `logs/supervisor-<PID>.jsonl`: UTC, tipo, PID da API, PID pai
(supervisor), código decimal e hexadecimal, motivo de enumeração fixa. Não se
registram argumentos, mensagens de exceção, URLs ou conteúdo de requisição.
Cada escritor gira a 1 MiB, mantendo três arquivos anteriores (o último evento
pode ultrapassar ligeiramente o limite). Arquivos de PIDs antigos são preservados
para investigação: retenção global deve seguir a política operacional do owner.
Escrita e rotação são best-effort: qualquer falha é ignorada, sem tentativas
adicionais ou recursão, e não encerra a API nem altera o loop do supervisor.
Nesse caso podem faltar eventos; disponibilidade não comprova entrega de logs.
Os logs normais da aplicação continuam no fluxo existente e podem conter dados
restritos; não devem ser confundidos com esse JSON sanitizado.

## Testes locais

Windows PowerShell 5.1 e Python 3, sem pacotes extras:

```powershell
python -m unittest discover -s scripts/ops/tests -v
```

O harness chama apenas o helper com inicialização e API simuladas, diretórios
temporários, mutex exclusivo por teste e porta dinâmica diferente de 8000.
Não executa os launchers reais, Uvicorn, banco, migrações ou consoles.

# Reinício sem administrador

A tarefa do boot "Time de Fora - Iniciar" sobe a API e o ConsoleAgent em outra
sessão do Windows, e a sessão do usuário recebe "Acesso negado" ao encerrá-los.
`Vigia-Reinicio.ps1`, iniciado pelo `Iniciar-Tudo.ps1` dentro da própria tarefa,
faz o reinício a pedido.

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Timedefora\Pedir-Reinicio.ps1" -Alvo api     # ou agente
```

Saída 0: reiniciado e respondendo; 1: recusado ou falhou; 2: vigia parado.
**Reiniciar derruba as sessões em andamento**; o script não confere isso.

- Pedido: arquivo vazio `api.pedido` ou `agente.pedido` em
  `%LOCALAPPDATA%\Timedefora\pedidos-reinicio` (acesso só do próprio usuário).
  Qualquer outro nome ou arquivo com conteúdo é descartado; o conteúdo não é
  lido. Pedido com mais de 2 minutos, ou anterior ao vigia, é descartado.
- Um reinício por pedido, sem nova tentativa automática, e no mínimo 60 s entre
  reinícios do mesmo alvo.
- API: encerra o vigia `Iniciar-Api.ps1` e o processo dele (PIDs conferidos) e
  sobe um novo, que relê configuração e consulta as migrações. O agente é
  identificado pela porta/PID anotado e pela linha de comando. Painel e túnel
  não são tocados. Processos abertos pelo agente (chiaki-ng) não são encerrados.
- Porta do agente ocupada por processo desconhecido, ou outro processo de agente
  além do atual: o pedido é recusado sem encerrar nada. Registro:
  `logs\reinicio.log`.

## Instalação

1. Fazer backup de `Iniciar-Tudo.ps1` em `%LOCALAPPDATA%\Timedefora`.
2. Copiar para lá **somente** `Iniciar-Tudo.ps1`, `Servicos.ps1`,
   `Vigia-Reinicio.ps1` e `Pedir-Reinicio.ps1`.
3. **Não copiar `Iniciar-Api.ps1`.** O instalado contém mecanismo de pagamento não versionado.
   Este pacote não precisa mudá-lo, nem ao
   `Api-Supervisor.ps1`. Antes de copiar o `Iniciar-Tudo.ps1`, comparar com o
   instalado, que pode ter mudado.
4. Reiniciar o computador numa janela sem sessões. Os processos atuais são da
   tarefa antiga e só assim o vigia sobe com permissão sobre eles. Não rodar o
   `Iniciar-Tudo.ps1` à mão: o vigia ficaria na sessão errada.
5. Conferir `logs\reinicio.log` (`vigia de reinicio ativo`).

Rollback: restaurar o `Iniciar-Tudo.ps1` do backup, apagar os três arquivos
novos e reiniciar o computador.


## Sincronização do inicializador (card 546)

O repositório deve acompanhar o inicializador instalado. Antes de qualquer cópia
para produção, comparar os arquivos em leitura e revisar as diferenças sem
exibir valores sensíveis. O comando abaixo mostra apenas se são idênticos:

```powershell
foreach ($arquivo in @('Iniciar-Api.ps1', 'uvicorn_egress.py')) {
    $repo = Get-FileHash (Join-Path 'scripts/ops' $arquivo)
    $instalado = Get-FileHash (Join-Path "$env:LOCALAPPDATA/Timedefora" $arquivo)
    '{0}: iguais={1}' -f $arquivo, ($repo.Hash -eq $instalado.Hash)
}
```

A comparação de hash não identifica trechos e não autoriza instalação.
A diferença do mecanismo de pagamento é esperada; outras diferenças exigem
análise segura sem expor valores de configuração ou segredos. O
instalado também carrega `PAYMENT_SECRETS_KEYS` de fonte protegida; esse
mecanismo não integra este repositório. O provedor permanece simulado no script.
Os parâmetros de pool e TTL refletem o instalado na comparação do card 546;
alterações operacionais no ambiente instalado dependem de aprovação do dono.
O inicializador de métricas usa `uvicorn` e logging da biblioteca padrão; falhas
na criação do arquivo geram aviso e direcionam as métricas para stderr.
