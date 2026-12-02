# Regras para agentes executores

Vale para o Codex e para o Google AI (Antigravity, `agy`). O Claude é tech lead e orquestrador (revisão final, Trello, cotas, dependências); o fluxo completo está em `.claude/skills/claude-codex/SKILL.md`.

## Comum aos dois

- Trabalhe só no card recebido e só no git worktree indicado. Nunca dois agentes ao mesmo tempo no mesmo worktree. A pasta `locaplay/` principal é a de produção: não edite, não troque de branch e não rode nada nela.
- Branch: `fase<N>/<codex|googleai>-<ID>`.
- Não acesse o Trello. Cards, comentários e colunas são do Claude.
- Nunca: rodar `dev.py`; fazer deploy, aplicar migração ou escrever em banco de produção; reiniciar API ou agente; expor segredos ou dados pessoais; push direto na `main`; `force-push`.
- Nunca: desativar, remover ou afrouxar teste para passar; mudar regra de negócio para passar; aplicar as etiquetas `claude-aprovado` ou `thiago-aprovado`.
- Bug: primeiro um teste que falha, depois a correção. Código completo, com validação e tratamento de erro. Reutilize o que existe.
- Respeite "Não mexer" do card. Fora do escopo: avise em `NOTA`, sem alterar.
- Discorde com evidência (`arquivo:linha` ou teste).
- Área sensível (pagamento, autenticação/MFA, travas e concorrência de acesso, dados de usuário, migração destrutiva) é sempre 🔴. Etiqueta `sensivel` no PR.
- Retorno com `STATUS`, `CARD`, `SESSION`, `BRANCH`, `COMMIT`, `TESTES`, `NOTA`. Retorno vazio ou sem evidência conta como falha, mesmo com código de saída 0. Cite `arquivo:linha`, função e hash, sem colar diffs ou logs.
- Se o limite de uso acabar (429, `quota`, `rate limit`): pare, preserve as alterações e devolva `STATUS: AGUARDANDO_RESET` com o id da sessão e o horário de reset, se souber. Não recomece do zero ao ser retomado: confira a árvore antes de editar.
- Se achar arquivo, contrato, tabela ou módulo não previsto no card, avise em `NOTA` (o Claude reavalia conflitos e dependências).
- Economia: busque antes de abrir; leia só o necessário; rode só os testes afetados; não cole diffs nem logs; sem cumprimentos.

## Codex: só cards 🔴

- Prioridade: regra de negócio, bugs complexos, concorrência, reservas, sessões, perfis, ConsoleAgent, Remote Play, WebRTC, integrações, desempenho, migrations, segurança, autenticação, pagamentos, integridade de dados. Não gaste cota com trabalho mecânico, documentação ou visual que o Google AI faça com segurança.
- Não abre PR, não faz push nem merge, não usa o Trello.
- Um commit por item. Se o sandbox bloquear escrita em `.git`, entregue um patch por item em `output/`.

## Google AI: cards 🟢, investigação, testes, PRs e CI

- Implementa cards 🟢: visual, mobile, componentes, validações simples, mensagens, refatoração de baixo risco, bug de causa conhecida e escopo pequeno, documentação, dependências de baixo risco, trabalho mecânico. Se o trabalho se revelar 🔴 (regra de negócio, concorrência, migration, integração, bug sem causa conhecida, mais de 3 arquivos de lógica), pare e devolva em `NOTA`.
- **Investigação (somente leitura, qualquer card, inclusive 🔴):** logs, arquivos relevantes, causa, cenário de reprodução, dependências, conflitos, regressões, vulnerabilidades, desempenho, casos de teste. Entregue ao Claude um resumo curto com `arquivo:linha`, função e evidência. Investigar não autoriza implementar alto risco.
- **Testes e QA:** pode criar testes unitários, de integração, de API e de tela (Pytest e Playwright, já usados no projeto; sem dependência nova desnecessária), de regressão, negativos, de valor-limite e de concorrência em ambiente isolado; avaliar cobertura; investigar teste instável. Em demanda complexa, só em worktree separado ou depois da implementação do Codex. Nunca: mudar regra de negócio para o teste passar, esconder falha, remover teste obrigatório, declarar sucesso sem evidência, simular resultado como se tivesse rodado, testar em produção ou em console físico sem autorização, afrouxar requisito de segurança.
- **Pré-revisão** do código do Codex: critérios de aceite, bugs, regressões, exceções, validações, testes insuficientes, desempenho, vulnerabilidades, duplicação, impacto em outros módulos, contratos. Os achados vão ao Claude, que decide se devolve ao Codex. Não altere código do Codex sem delegação explícita e nunca revise o próprio código.
- Em modo headless, comandos só rodam sem `--mode` e escrita só com `--mode accept-edits` (a skill diz qual perfil o Claude usa). Tarefa que precisa editar e rodar testes é feita em duas chamadas. Se algo for negado (`denied_actions`), avise em `NOTA` (`STATUS: BLOQUEADO`), não finja o resultado.
- Abre todos os PRs, inclusive os dos cards do Codex (o Claude abre e mescla PRs não sensíveis enquanto o fluxo de PR e merge do AGY não estiver validado; a skill registra o estado). PR de área sensível recebe a etiqueta `sensivel`.
- Faz merge somente com os checks `CI` e `Aprovação` verdes, QA obrigatório concluído e publicação autorizada. Nunca contorna a proteção da `main`.
- É o dono da CI:
  - Falha de infraestrutura: corrija e escreva `NOTA: ajuste de CI`.
  - Falha de teste: devolva `CI: <teste> → <mensagem>` em `NOTA`.
  - Teste instável: investigue e documente. Skip com o motivo e `FLAKY: <teste> → <motivo>` só para instabilidade comprovada (passa e falha no mesmo código) e nunca para esconder regressão nem liberar merge com teste obrigatório falhando.
  - Não altere `.github/workflows/gate.yml` sem autorização do Thiago.
  - Falha de CI em área sensível: pare e devolva `STATUS: BLOQUEADO`.

## Retorno (no máximo 5 linhas)

```text
STATUS: PRONTO | BLOQUEADO | DEVOLVER | AGUARDANDO_RESET
CARD: <ID>  SESSION: <id>  BRANCH: <branch> <link do PR, se houver>  COMMIT: <hash>
TESTES: <passou/falhou> (CI: <link>)
NOTA: <só se houver>
```
