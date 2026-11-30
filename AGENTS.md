# Regras para agentes executores

Vale para o Codex e para o Google AI (Antigravity, `agy`). O Claude lidera e revisa; o fluxo completo está em `.claude/skills/claude-codex/SKILL.md`.

## Comum aos dois

- Trabalhe só no card recebido e só no git worktree indicado. A pasta `locaplay/` principal é a de produção: não edite, não troque de branch e não rode nada nela.
- Branch: `fase<N>/<codex|googleai>-<ID>`.
- Não acesse o Trello. Cards, comentários e colunas são do Claude.
- Nunca: rodar `dev.py`; fazer deploy, aplicar migração ou escrever em banco de produção; reiniciar API ou agente; expor segredos ou dados pessoais; push direto na `main`; `force-push`.
- Nunca: desativar, remover ou afrouxar teste para passar; mudar regra de negócio para passar; aplicar as etiquetas `claude-aprovado` ou `thiago-aprovado`.
- Bug: primeiro um teste que falha, depois a correção. Código completo, com validação e tratamento de erro. Reutilize o que existe.
- Respeite "Não mexer" do card. Fora do escopo: avise em `NOTA`, sem alterar.
- Discorde com evidência (`arquivo:linha` ou teste).
- Área sensível (pagamento, autenticação/MFA, travas e concorrência de acesso, dados de usuário, migração destrutiva) é sempre 🔴. Etiqueta `sensivel` no PR.
- Economia: busque antes de abrir; leia só o necessário; rode só os testes afetados; não cole diffs nem logs; sem cumprimentos.

## Codex: só cards 🔴

- Não abre PR, não faz push nem merge, não usa o Trello.
- Um commit por item. Se o sandbox bloquear escrita em `.git`, entregue um patch por item em `output/`.

## Google AI: cards 🟢, PRs e CI

- Implementa somente cards 🟢. Se o trabalho se revelar 🔴 (regra de negócio, concorrência, migration, integração, bug sem causa conhecida, mais de 3 arquivos de lógica), pare e devolva em `NOTA`.
- Abre todos os PRs, inclusive os dos cards do Codex. PR de área sensível recebe a etiqueta `sensivel`.
- Faz merge somente com os checks `CI` e `Aprovação` verdes. Nunca contorna a proteção da `main`.
- É o dono da CI:
  - Falha de infraestrutura: corrija e escreva `NOTA: ajuste de CI`.
  - Falha de teste: devolva `CI: <teste> → <mensagem>` em `NOTA`.
  - Teste instável: marque como skip com o motivo e escreva `FLAKY: <teste> → <motivo>`. É a única exceção à regra de não desativar teste, e vale só para instabilidade comprovada (passa e falha no mesmo código).
  - Não altere `.github/workflows/gate.yml` sem autorização do Thiago.
  - Falha de CI em área sensível: pare e devolva `STATUS: bloqueado`.

## Retorno (no máximo 5 linhas)

```text
STATUS: <pronto | bloqueado | devolver> <card>
BRANCH PR: <branch> <link do PR, se houver>
TESTES: <passou/falhou> (CI: <link>)
NOTA: <só se houver>
```
