# #284 — diagnóstico UDP PS5 PSN

O agente compara respostas STUN de destinos distintos usando a mesma porta local.
Mudança no endereço ou porta externa indica mapeamento dependente do destino
(indício de NAT simétrico). Um único destino, ou portas locais diferentes,
é inconclusivo. Mapeamento estável não prova NAT aberto nem ausência de CGNAT.
R3: no PS5 o campo `natType` anunciado é 3 para simétrico, 2 para estável e
0 para inconclusivo. PS4 mantém `natType=2` em todos os casos, como antes.

R2: cada sessão PS5 começa pela origem escolhida pelo SO para internet
(consulta UDP connect sem enviar datagrama). Se o resultado for estável/cone
ou inconclusivo e sem endereço RFC 6598, conserva somente essa rota, sem
enumerar/provar outras interfaces. Na ausência de rota detectável usa bind
0.0.0.0, conservando a decisão de roteamento do sistema.
Somente quando há indício de NAT simétrico/endereço compartilhado, ou quando
a rota padrão não responde STUN, enumera IPv4 das interfaces ativas, exclui
loopback/link-local e testa até 16 alternativas, no máximo quatro simultâneas.
Não altera rotas. Uma alternativa só precede a rota padrão quando tem STUN
estável e risco inferior de NAT simétrico/endereço compartilhado RFC 6598
(100.64.0.0/10). Em empate mantém a rota padrão primeiro.
Não existe detecção universal de CGNAT apenas pelo STUN: o endereço WAN do
roteador pode estar oculto ao agente. Não se promete identificar esse caso.

Se o desafio UDP não recebe resposta válida, anuncia a próxima rede disponível,
inclusive as simétricas/compartilhadas. Uma oferta com candidatos inválidos não
justifica trocar de rede. O prazo global existente da conexão continua valendo;
ele pode limitar o número de tentativas. Após validar controle, a mídia usa a
mesma interface para manter o caminho autenticado. Não migra uma sessão ativa
entre redes. Os sockets pertencem à sessão, são conservados durante negociação
e fechados inclusive em falha/cancelamento. PS4 conserva a seleção de rede atual.

A UI recebe somente etapas, categorias, contagens e mensagens fixas. Não recebe
IPs, nomes de interfaces, candidatos brutos, portas, caminhos, IDs ou tokens.
O diagnóstico seguro usa `consoleagent.psn_network` e o callback de progresso,
sem abrir exceções à supressão dos logs privados das bibliotecas.

No Windows, a consulta de firewall roda sem janela, em thread, com limite de
seis segundos. R1: executa uma única vez por sessão, em paralelo à conexão;
o resultado é compartilhado entre controle e mídia, e não bloqueia o STUN.
Consulta em lote filtros por programa e protocolo, cruza InstanceID em memória
e busca somente as regras correspondentes, sem consultas CIM por regra.
Consulta perfis ativos Private/Public/Domain e regras efetivas
de entrada UDP potencialmente aplicáveis ao executável em `sys.executable`
(Python no modo script, binário no modo empacotado). Não cria, modifica nem
remove regras. Uma regra encontrada não garante acesso: porta, endereço,
serviço, política de domínio e outros filtros podem restringi-la. Erro de
consulta produz alerta inconclusivo; não impede a tentativa P2P.

Limite físico: P2P UDP não é garantido. Dois NATs simétricos sem porta aberta
ou UPnP podem exigir relay/túnel. Implementar relay, túnel, UPnP ou alterar o
firewall está fora do escopo. CGNAT é hipótese de diagnóstico, não conclusão
baseada somente em ausência de resposta UDP.

## Evidência e validação pendente

`agent/tests/test_bug0284_network.py` reproduziu `etapa=- motivo=-` antes da
correção (5 falhas: uma de diagnóstico e quatro da classificação ausente).
Após a correção original: 98 testes passaram em 2,87 segundos.
Após R1/R2/R3: 109 testes passaram em 1,87 segundo; `git diff --check` limpo.
Antes de cada correção das ressalvas: R1 teve três falhas; R2 teve três falhas;
R3 teve duas falhas (oferta PS4 simétrica/inconclusiva).
Comando (PowerShell, ambiente isolado existente, sem instalar dependências):

```powershell
$env:PYTHONPATH='agent'
& E:/LocadoraOnline/_envs/agent-win313/Scripts/python.exe -m pytest -q agent/tests/test_bug0284_review.py agent/tests/test_bug0284_network.py agent/tests/test_ps5_native_pipeline.py agent/tests/test_identity_guard.py agent/tests/test_bug0084_psn_stage_log.py agent/tests/test_protocol_components.py agent/tests/test_ps5_native_logging.py --tb=short
```

Os testes usam sockets/consultas simulados ou loopback, sem console
físico, PSN real ou produção. Cobrem classificação, preferência, fallback,
cancelamento, encerramento de sockets, oferta e privacidade dos diagnósticos.

A consulta somente leitura do firewall foi medida localmente nesta sessão:
retornou inconclusiva em aproximadamente 1,3 segundo, por acesso negado pelo
Windows ao consultar filtros de porta. Não houve elevação, alteração de regras
ou tentativa de contornar essa restrição. Isso não valida o resultado em um
host com permissões suficientes; o timeout do subprocesso continua seis segundos
e é independente do progresso da conexão. Os testes verificam consulta única,
fluxo não bloqueante e ausência de publicação tardia após fim da sessão.

QA manual pendente (somente com autorização do owner): Windows com perfis
Private e Public, duas interfaces de saídas distintas, NAT simétrico/CGNAT
real e PS5 físico. Verificar fallback Sony após nova oferta e fluxo de mídia.
Nenhum resultado real desses cenários foi presumido.
