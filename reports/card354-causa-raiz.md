# Card #354 — nomes dos quatro jogos instalados

Investigação em 15/12/2026, worktree isolado. Nenhuma alteração em produção,
migração aplicada, comando enviado ao console ou teste em hardware real.

## Causa raiz e evidência

- `title_catalog._lookup_sony_store_code` (`backend/app/services/title_catalog.py:1141`)
  usava `container/{região}/{idioma}/99/{PPSA}`. As 24 consultas reais aos três
  códigos originalmente informados retornaram 404 nas oito regiões configuradas.
  O contrato que retornou os quatro títulos foi
  `https://store.playstation.com/store/api/chihiro/00_09_000/container/BR/pt/999/PPSA01922_00`
  (mesmo formato para os demais códigos). `titlecontainer` não é substituto
  suficiente: Gran Turismo retornou 404 e Hogwarts retornou 204 sem JSON.
- A resposta de `container/.../999/PPSA..._00` contém `links` com vários produtos
  do mesmo código, inclusive créditos, upgrades e edições. O parser antigo pegava
  o primeiro: Gran Turismo apareceria como “750.000 Créditos (Cr.)”. Agora ignora
  categorias que não sejam jogo e prefere o nome mais curto entre jogos do mesmo
  código; não corta ou inventa o título retornado pela Sony.
- `psapp_inventory.name_unknown` (`backend/app/services/psapp_inventory.py:168`)
  ignora consoles excluídos; `title_catalog.fetch_metadata_by_code`
  (`backend/app/services/title_catalog.py:1425`) permite fallback de reconhecimento
  aprovado sem filtrar soft delete. Essa diferença explica por que nomes antigos
  podem preencher o cadastro e não a lista. Não alterei essa política: a correção
  resolve os nomes diretamente na Sony. A listagem já agenda fora da transação e
  relê o cache; o 404 ficava no cache negativo por 30 minutos.
- A releitura da UI agora mantém o timer quando o formulário pai recria seu
  callback, usa a função mais recente e apresenta consulta pendente/falha com
  orientação para cadastro manual (`InstalledGames.tsx:142`).

## Resultado real por código e região

Fonte do inventário: SELECT somente leitura executado pelo coordenador,
`E:\LocadoraOnline\_orchestrator\reports\inventario_ps5_snapshot_354.json`.
Snapshot de 15/12/2026 16:53 UTC: `success`, quatro códigos abaixo.
Tabela obtida com o parser corrigido e consultas HTTP reais ao endpoint público;
200 significa nome resolvido, 404 significa ausência naquele código/região.
Não se conclui ausência global a partir de 404 regional.

| Código | BR/pt | US/en | GB/en | JP/ja | PT/pt | ES/es | DE/de | HK/en |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| PPSA01317 | 200 | 200 | 404 | 404 | 404 | 404 | 404 | 404 |
| PPSA01547 | 200 | 200 | 200 | 404 | 200 | 200 | 200 | 200 |
| PPSA01593 | 200 | 200 | 404 | 200 | 404 | 404 | 404 | 200 |
| PPSA01922 | 200 | 200 | 404 | 200 | 404 | 404 | 404 | 404 |

Nomes BR/pt: **Gran Turismo® 7**, **Grand Theft Auto VI**,
**Hogwarts Legacy Versão PS5**, **Fortnite**, respectivamente.
US/en usa “Hogwarts Legacy PS5 Version”; JP/ja usa “『ホグワーツ・レガシー』PS5版”;
HK/en usa “Hogwarts Legacy PS5 Version”. Os outros nomes resolvidos coincidem
com os do BR. Os quatro responderam em BR em cerca de 0,4–0,5 segundo cada.

## Testes e reteste

`backend/unit_tests/test_card354_names.py`: três falhas reproduzidas antes da
correção (URL, créditos como nome, DLC sozinho), aprovadas depois.
`backend/unit_tests/test_card351_names.py`: fila deduplicada, quatro códigos,
cache e limite de tempo. `frontend/tests/card351-games.test.cjs`: cadastro manual
com resposta tardia, releitura e mudança de callback sem adiar o timer.

Owner: após publicação autorizada pelo coordenador, abrir Vínculo de jogos do
PS5-TDF-0001 e aguardar a resolução dos quatro nomes, inclusive o quarto na
rolagem; abrir Cadastrar jogo para cada um e conferir nome/código e edição.
Falha da Sony deve manter o código e permitir cadastro manual. Esse reteste na
interface publicada permanece pendente; consultas públicas não simulam hardware.
