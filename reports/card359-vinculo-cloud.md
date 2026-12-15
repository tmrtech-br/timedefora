# Card #359 — vínculo Cloud e seleção Remote Play

## Causa e evidência

- `Ps5CloudBinding` reabria o formulário separado quando a conexão já estava salva, inclusive por banner/Publicação. Esse endpoint permitia gravar Cloud com a seleção Remote Play vazia. O inventário exige uma seleção Remote Play válida; o DUID Cloud não a substitui.
- SELECTs do coordenador em `_orchestrator/reports/select_card359_cleanup.md` e `select_card359_inventario.md`: sessão encerrada às 18:31 UTC, limpeza retentada até 23:11 UTC, nenhuma lease aberta; configuração PSN com Cloud confirmado, mas `ps5_selection_id=NULL` e nenhuma seleção gravada.
- Leitura autorizada do log do agente, linhas 375–382: pedido de parada às 15:31:12 locais; `connection.stop_finished=failed` e `stop.finished=refused` às 15:31:20. Em `agent/consoleagent/runtime.py:675`, `_stop_link` registra esse evento quando `link.stop()` lança exceção. `links.py:1088` usa prazo de 8 s para fechamento PSN. O log comprova falha de fechamento, mas não registra a exceção específica; não comprova reinício como causa.
- `sessions._cleanup_agent` preserva a pendência se o adaptador não confirma; `psapp_flow.guard_console_change` antes bloqueava qualquer pendência, sem limite de idade. A limpeza da linha em produção foi feita pelo coordenador com autorização do owner, nunca por este executor.

## Alteração

- Admin e proprietário usam a apresentação de estado do Cloud, sem formulário separado. Os atalhos levam ao seletor de conexão. A escolha explícita declara autorização para o vínculo correspondente no salvamento da configuração, reaproveitando a consulta conjunta e a transação existentes.
- `_prepare_ps5` rejeita confirmação Cloud unificada sem opção/seleção Remote Play. `ps5_cloud._require_remote_selection` protege também a persistência separada na rota PSN e valida conta, cadastro, hardware, titular e seleção não invalidada. Não converte identidades Cloud em Remote Play.
- A lista de jogos recarrega quando a versão da conexão ou revisão Cloud muda. Reabrir o modal busca novamente o contexto persistido.
- Uma limpeza de sessão terminal com `ended_at` conhecido deixa de bloquear somente esta configuração após 15 minutos, desde que nenhuma tentativa esteja em andamento. Sessões ativas, preparações, diagnósticos e leases operacionais continuam bloqueando. Não limpa flags, não confirma ACK, não libera recursos nem altera a política do runtime. Tentativa em andamento mantém o bloqueio e a mensagem orienta aguardar até 60 s ou chamar a equipe.
- Nenhuma migração, alteração de produção, reinício ou teste em hardware real.

## Validação local

- Backend afetado: 236 aprovados; arquivos `test_card359_cleanup.py`, `test_connection_config_unit.py`, `test_psapp_flow_unit.py`, `test_ps5_cloud_unit.py`, `test_ps5_discovery.py`, `test_psapp_inventory_unit.py`, `test_lan_psn_connection_unit.py`.
- Frontend: `node --test tests/card350-cloud-unified.test.cjs tests/card356-cloud-new-console.test.cjs`: 13 aprovados. `npm run lint` e `npm run build`: aprovados.
- `pytest backend/unit_tests`: 1.624 aprovados, 31 skips, 46 erros por PostgreSQL descartável não configurado (`BUG261_TEST_DATABASE_URL` e equivalentes). Não há fallback para produção.
- `npm test`: 276 aprovados, 21 falhas em testes de vídeo com mock sem `videoOverlayText`; os componentes de vídeo e seus testes não foram alterados.
- Integração PostgreSQL ampliada em `test_ps5_cloud_bindings.py`: rejeição Cloud isolado sem seleção, seguida do salvamento conjunto e publicação existentes. Execução depende do CI com banco descartável; não foi executada localmente.
- Logs completos locais ignorados em `output/card359-*.log`. CI e revisão independente pendentes na abertura do PR.

## Reteste do owner após publicação pelo coordenador

1. Em um PS5 pela PSN, abrir Conexão e transmissão, escolher rede/conta, consultar consoles, selecionar explicitamente o PS5 correto e salvar a configuração uma vez. Conferir seleção Remote Play e Cloud persistidos.
2. Abrir Vínculo de jogos e reabrir o modal: o inventário deve usar o mesmo PS5, sem nova seleção. Erros Sony/agente continuam impedindo exibir inventário como válido.
3. Banner e Publicação devem apresentar estado/atalho, sem formulário Cloud repetido. Conferir nomes duplicados, troca de conta/agente e PS5 divergente: nenhuma confirmação automática ambígua.
4. Em ambiente de teste, verificar limpeza terminal antiga sem tentativa/lease ativa; repetir com tentativa ativa, sessão ativa e lease aberta para confirmar bloqueios. Console físico e produção exigem autorização do owner.

Área sensível: revisão independente de Claude e aprovação humana continuam pendentes. Executor não aplica etiquetas nem mescla.
