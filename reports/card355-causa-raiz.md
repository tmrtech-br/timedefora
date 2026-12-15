# Card #355 — indicador de detecção e abertura do PS5

## Indicador verde sem detecção

`frontend/src/components/LaunchScripts.tsx:383`, função `GameOpening`, e
`backend/app/services/game_offerings.py:103`, função `publication_games`, usavam
somente `title_id` para dizer “Reconhecido” e contar os jogos reconhecidos.
O cadastro de instalado já grava `title_id`/`title_name`, sem `detected_at`
(`backend/app/services/psapp_inventory.py:686`). Portanto código do catálogo era
apresentado como detecção real.

SELECT de produção somente leitura executado pelo coordenador, arquivo
`E:\LocadoraOnline\_orchestrator\reports\select_launch_scripts_355.json`:
console atual criado em 15/12/2026 16:52:48 UTC; GTA VI/PPSA01547 com
`detected_at=null` e `detection_approved_at=null`. Registros de consoles antigos
soft deleted têm outras datas. Não foi necessário limpar persistência/cache
ou migrar dados: a linha nova não tinha detecção e a UI derivava o verde do código.

Agora o verde e a contagem exigem código e `detected_at` do script deste console.
Código sem detecção diz “Código cadastrado … falta detectar”, sem selo de
aprovação nem botão para aprovar reconhecimento inexistente. Salvar código
manual também informa que falta detectar. A política de oferta/reserva não mudou.

## Cloud sem envio e foco Fortnite

Logs somente leitura:
`E:\LocadoraOnline\locaplay\agent\logs\agent-tecnico.log:13222` e `:13231`
registram `ps5_cloud_sem_vinculo`, `fallback=navegacao_tela`; `:13238` registra
falha da classificação `tipo=other`, `foco='Fortnite'`, em 15/12 13:59:09.
`CloudLauncher.open` retorna sem POST quando não há vínculo cloud confirmado
(`agent/consoleagent/cloud_launch.py:215`). Agora essa razão aparece no progresso;
a falha final da navegação também orienta vincular o PS5 no PlayStation App
(`agent/consoleagent/runtime.py:1793`). Não alterei seleção de identidade,
autorização, envio, retry, confirmação de presença ou quarentena cloud.

A captura já existente
`agent/logs/flow-20261215-135834/22-135909-unrecognized.png` mostra a home de
Jogos com Fortnite selecionado. Reexecução offline do OCR nesse arquivo:
foco recortado **Fortnite**, OCR geral **Foftnite**. A assinatura de home rejeitava
divergências de títulos curtos antes mesmo de conferir a geometria.
Antes: `home=False, kind=other`; depois: `home=True, kind=home`.

`vision._ps5_home_title_agrees` (`agent/consoleagent/vision.py:224`) admite uma
única substituição alfabética interna em nomes de 8–15 caracteres, com duas
letras iniciais/finais iguais. Continuam obrigatórias abas, contorno da seleção,
fileira e ausência de avisos. Essa tolerância só classifica a home; o matcher
`ps5_title_matches` que autoriza abrir o alvo não mudou. O código percorre outros
ícones para procurar o alvo; a captura não prova abertura de Fortnite como GTA VI.
A falha passa a explicar que nenhum jogo foi aberto naquela etapa e orienta
deixar a aba Jogos visível, em vez de confundir foco lido com jogo reconhecido.

## Testes e reteste do owner

- `backend/unit_tests/test_recognized_offerings.py::test_card355_catalog_code_without_detection_is_not_recognized`:
  falhou no código original (contava 1 em vez de 0), passou após corrigir.
- `agent/tests/test_card355_home.py`: reproduziu a divergência OCR e passou após
  corrigir, mantendo recusa para outro título, ano diferente e aviso de confirmação.
- `agent/tests/test_cloud_launch.py`: nenhum POST sem vínculo; mensagem específica
  e falha de tela preservam a causa. Suíte cloud/controles existente aprovada.
- `frontend/tests/card355-games.test.cjs`: cadastro sem detecção não exibe verde
  nem aprovação; detecção real exibe reconhecimento e aprovação pendente.

Owner, após publicação pelo coordenador: conferir que console recriado/cadastro
novo não fica verde; detectar GTA VI e conferir código/print antes de salvar;
verificar a mudança do indicador somente após detecção salva; testar a abertura
com o vínculo cloud confirmado e a navegação por tela com Fortnite entre os
ícones. Sem vínculo cloud, conferir mensagem e orientação. Hardware real/QA
permanecem pendentes: nenhum comando foi enviado ao console por este executor.

Nota de escopo: além dos módulos citados no card, a investigação exigiu
`game_offerings.py`, router `launch_scripts.py` (somente leitura), `vision.py`,
`standard_flow.py`, `cloud_launch.py` e `runtime.py`. Não houve migração,
alteração de autenticação, dados de usuário, produção ou workflows de aprovação.
