# Card 347 — espectador

## Evidência e causa

- O trecho informado da API confirma `spectator-offer` 200 e `spectator-renew` 403; uma segunda tentativa teve renew 200 seguido de 403.
- Consulta Supabase **somente leitura**, limitada aos grants da reserva informada: ambos tinham TTL de 60 segundos, generation 1 e foram revogados por `viewer_closed` cerca de 5 e 7 segundos após a criação. A janela da fila começava depois dessas tentativas e o contrato do jogador terminava depois delas. Há auditoria de consentimento `2:unguarded`. O estado atual encerrado/cancelado não demonstra o estado durante cada pedido HTTP.
- Os logs antigos não distinguem negação da autoridade, resposta do agente e falha HTTP. Portanto, **não é possível atribuir com certeza o 403 histórico a uma dessas condições**. A hipótese de expiração antecipada do grant não é sustentada pelos registros consultados.
- Há um defeito reproduzível no orçamento da lease: validate fazia quatro consultas sequenciais (cinco no modo sem proteção), duas vezes por renew. O navegador ainda acrescentava 700 ms depois da resposta, embora a lease de mídia do agente dure apenas 2 segundos. O teste PostgreSQL usa latência virtual de 150 ms por ida ao banco, transações e referência do console para reproduzir a perda da lease sem rede externa ou console.
- Não existia instrumentação de eventos no endpoint/hub de espectadores. A ausência de mensagens em `agent-tecnico.log` não demonstra ausência de peer. Neste código, offer 200 exige que o hub tenha negociado um peer válido; a mídia só é autorizada pelo primeiro renew.
- A exclusão lógica de consoles não limpava `spectator_console_ids`, deixando referências antigas e sem aviso no cadastro novo.

## Alterações

- Uma consulta por validate, compartilhando as regras de elegibilidade da emissão, com vínculo de grant/sessão/generation, consentimento vigente e configurações bloqueadas. Conserva validação antes e depois da comunicação com o agente e lease de 2 segundos.
- Cadência de renew mede o tempo desde o início do pedido anterior, sem pedidos sobrepostos ou ressurreição de lease expirada.
- Diagnósticos de origem/etapa, latência, criação/encerramento de peers e motivos de renew recusado; nenhum token, SDP, endpoint ou credencial é registrado.
- O hub recusa uma geração da autoridade divergente da fonte de vídeo existente.
- Criar/excluir console limpa referências a PS5 excluídos na mesma transação. Cadastro novo não herda autorização pelo código/nome; o administrador recebe uma pergunta/aviso para obter liberação explícita de superadministrador nos Parâmetros.
- Cenários de PostgreSQL para consentimento atual, latência da renovação, exclusão/recriação e limpeza idempotente; cenário HTTP de ciclo de cadastro no conjunto de integração. O CI também executa a regressão da cadência do navegador.

## Validação local

Ambiente isolado `.venv`, `PYTHONPATH=backend;agent`; banco apontado apenas para endereço de QA em loopback, sem servidor local disponível.

- `python -m pytest -q backend/unit_tests/test_card347_authority.py`: falhou antes da correção, com quatro consultas por validate; passou depois.
- `python -m pytest -q backend/unit_tests/test_card347_authority.py backend/unit_tests/test_card325_consent.py agent/tests/test_spectator_lease.py agent/tests/test_card323_spectator_policy.py agent/tests/test_card347_spectator.py tests/test_mel0133_agent_http.py tests/test_mel0133.py`: **74 passaram**; inclui WebRTC sintético restrito a loopback.
- `python -m pytest -q tests/test_mel0133_transport.py backend/unit_tests/test_card330_spectator_settings.py`: **9 passaram**, com 2 subtests; mantém o fechamento após revogação durante a comunicação e ausência de locks de banco durante rede.
- `node --test frontend/tests/spectator-session.test.cjs`: **6 passaram**.
- `npm --prefix frontend run test:features`: **7 passaram**.
- `npm --prefix frontend run lint`: **passou**.
- `python -m unittest discover -s tests -p test_mel0133_database.py -v`: **18 ignorados**, pois não há DSN de PostgreSQL descartável local. Não contam como aprovação; execução real fica com o serviço PostgreSQL do CI.
- `git diff --check`: **passou**.

## Pendências e limites

CI PostgreSQL/integração e revisão independente/humana precisam aprovar o commit do PR. A tentativa histórica continua sem diagnóstico conclusivo; os novos eventos permitem distinguir a próxima negativa. Validação com console físico depende de autorização expressa do owner e não foi realizada. Não houve escrita em produção, deploy, migração aplicada ou alteração das opções de proteção definidas pelo owner. O limite existente de 60 segundos do grant foi preservado. Nenhuma etiqueta, merge ou alteração da migração 105/gate foi feita.
