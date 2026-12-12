# CONF-05 — política de saída para endpoints configuráveis

IA exige HTTPS e IPs públicos. ConsoleAgent também é estrito por padrão,
inclusive em desenvolvimento. Cadastro resolve A/AAAA e rejeita todo o conjunto
se houver um destino proibido. Configurações antigas também passam pela política
no momento da conexão; salvar uma URL não cria autorização permanente.

O transporte resolve novamente no connect e entrega apenas um IP numérico aprovado
ao backend de socket. Host HTTP, SNI e verificação de certificado continuam usando
o hostname original. Não há proxy herdado do ambiente, redirecionamento, retry ou
reuso de conexão entre chamadas. Uma resposta 3xx é erro, inclusive entre destinos
públicos, antes de encaminhar qualquer credencial a outra origem.

## ConsoleAgent em rede interna

O uso local existe no contrato anterior e nos testes. `docs/NOVO_PC_AGENTE.md`
documenta um hostname HTTPS público por túnel Cloudflare, cujo destino local é
`http://127.0.0.1:8765`; o IP local do túnel não é o destino da API central.
Não foi consultada configuração de produção e não se afirma que todos os agentes
usam esse modelo.

Para um agente que precise de acesso privado direto, o operador pode definir
`AGENT_ENDPOINT_ALLOWLIST` no ambiente do backend como objeto JSON de origem
canônica para lista de CIDRs. A origem inclui esquema, host e porta explícita:

```json
{
  "http://127.0.0.1:8765": ["127.0.0.1/32"],
  "https://agente.interno.example:443": ["192.168.10.20/32"],
  "https://[fd00::20]:8765": ["fd00::20/128"]
}
```

Ausência significa `{}`. Não existe exceção implícita por APP_ENV, hostname ou
prefixo textual. HTTP só é aceito para uma origem explicitamente configurada e
seus IPs precisam ser autorizados. Prefira `/32` e `/128`; não use redes amplas.
A exceção não se aplica à IA e não dispensa certificado TLS válido. A origem
limita esquema/host/porta, mas permite os caminhos do protocolo do ConsoleAgent.
Não configure a exceção a partir de dados de usuário ou banco.

Link-local (incluindo metadata), multicast, unspecified, IPv4-mapped e endereços
IPv6 de transição são sempre rejeitados, mesmo com exceção. Endereços privados,
loopback, CGNAT, ULA e demais endereços não globais exigem exceção do agente.
Formas IPv4 decimal integral, octal, hexadecimal ou abreviada, userinfo, query,
fragmento, controles, barras invertidas e hostname malformado são rejeitados.

## Limites e operação

- DNS: até 3 segundos, quatro resoluções simultâneas, sem fila ilimitada.
- Tempo total: timeout do consumidor, limitado a 65 segundos, compartilhado por
  DNS/conexão/TLS/escrita/leitura. Sem repetição da requisição HTTP; fallback
  TCP entre A/AAAA já aprovados compartilha o mesmo prazo, preservando dual stack.
- Corpo de resposta: até 8 MiB. `Accept-Encoding: identity`; compressão não
  solicitada é rejeitada antes da descompressão para impedir bombas de memória.
- O resolvedor do sistema pode continuar ocupado após timeout; os quatro slots
  ficam ocupados até terminar, e chamadas adicionais falham de forma fechada.
  Os workers são threads daemon: um DNS do sistema travado não impede a saída
  do processo. Não há fila nem join de executor durante o encerramento.
- Dublês de DNS de endpoints devem substituir apenas `endpoint_http._lookup_dns`.
  Não substituir globalmente `socket.getaddrinfo` em suítes com PostgreSQL:
  isso também modifica a resolução de `localhost` de outros clientes e pode
  redirecionar a conexão do banco para o IP público sintético do teste.
- A adaptação HTTPX usa o atributo `_pool` do transporte com ConnectionPool e
  NetworkBackend do HTTPcore. Ao atualizar essas dependências, executar os testes
  de IP efetivo, Host/SNI e deadline. HTTPcore foi declarado como dependência direta.

Antes de publicar, o coordenador deve confirmar a topologia dos agentes sem
expor credenciais e providenciar exceções mínimas quando necessárias. Endpoints
que dependam de proxy, redirecionamento, compressão forçada ou respostas acima
do limite exigem avaliação explícita. Esta entrega não altera ambiente nem faz
deploy/reinício. Revisão independente e `thiago-aprovado` permanecem obrigatórios.

## Evidência e alcance

Fatos: os validadores anteriores aceitavam IPs internos; `_check_agent_endpoint`
usava prefixos e aceitava `http://127.0.0.1.evil.example` fora de produção.
Os consumidores faziam resolução normal do cliente HTTP sem vincular o IP
verificado à conexão. A suíte inicial isolada falhou em 22 de 24 casos; a falha
não depende de acesso a rede real.

Consumidores rastreados: `admin.create_agent` e `admin.patch_agent` gravam agentes;
`services.consoles.console_ref` e a reconexão do admin montam ConsoleRef;
`gamebridge.agent_client.AgentDelegatingAdapter` envia comandos/sondagens;
`services.ps5_discovery._agent_request` e `routers.psn_accounts._send_agent`
acessam os mesmos endpoints (PS App usa este último). IA passa por
`ai_config.prepare_config_update` e `ai_chat._call_provider`; `ai_assist._ask`
reutiliza `_call_provider`. OpenAI/Codex usam OpenAI por padrão, Anthropic seu
domínio público e Llama exige endpoint HTTPS configurado.

Hipótese: exploração em produção, alcance de serviços internos e vazamento de
credenciais dependeriam de controle de configuração, topologia e egress reais.
Não foram demonstrados. Mantida prioridade P2 para defesa em profundidade,
complexidade de segurança 🔴 e potencial impacto alto se as precondições forem
confirmadas. Não houve sondagem de DNS/HTTP de produção, hardware ou infraestrutura.

## Validação desta entrega

Reprodução inicial: 22 falhas e 2 aprovações em `test_endpoint_ssrf.py`, com DNS
privado mockado e sockets proibidos. Após a correção: **505 passed**, incluindo
75 casos do card e testes vizinhos de IA, configuração/admin, auditoria de agente,
descoberta PS5, vínculo PSN, contratos de pairing/perfil, concessões operacionais,
suspensão cloud, liberação PS5, diagnóstico de tela e manutenção.

Comando (Python do ambiente de QA existente; nenhum pacote instalado):

```powershell
& E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe backend/unit_tests/run_conf05_offline.py backend/unit_tests/test_endpoint_ssrf.py backend/unit_tests/test_ai_config.py backend/unit_tests/test_connection_config_unit.py backend/unit_tests/test_agent_audit.py backend/unit_tests/test_ps5_discovery.py backend/unit_tests/test_bug283_psn_link.py backend/unit_tests/test_pairing_contract.py backend/unit_tests/test_operational_lease_transport.py backend/unit_tests/test_cloud_suspension_service.py backend/unit_tests/test_ps5_psn_release.py backend/unit_tests/test_console_error_guard_unit.py backend/unit_tests/test_ps5_adapter_association.py backend/unit_tests/test_ps5_room_backend_f2e9.py backend/unit_tests/test_profile_guard_f3b_unit.py backend/unit_tests/test_bug0083_read_callers_unit.py backend/unit_tests/test_maintenance_probe.py -q --tb=short
```

O runner bloqueia DNS/socket por padrão. Os testes substituem essas fronteiras
por dublês; apenas o socketpair interno do asyncio no Windows usa loopback
controlado para acordar o event loop. Testes existentes tiveram exclusivamente
o alvo do mock adaptado ao transporte novo, DNS sintético e exceções locais
explícitas; as verificações de negócio foram preservadas. O contrato antigo de
HTTP implícito em dev foi substituído por verificações de recusa por padrão e
aceitação com exceção explícita, conforme o requisito do card.

As oito suítes de integração afetadas em `backend/tests` tiveram **105 testes
coletados** sob as mesmas guardas, sem execução das fixtures de banco. Sua
execução permanece pendente para QA em PostgreSQL descartável aprovado: o
conftest aplica migrations e apaga schema. Não foram iniciados banco, servidor,
ConsoleAgent, CI nem regressivo centralizado. Houve apenas um aviso de
depreciação preexistente do Starlette/TestClient com a versão instalada do HTTPX.
