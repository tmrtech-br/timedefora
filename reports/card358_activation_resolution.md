# #358 — experimento não aplicado por chave de configuração

## Causa verificada

Sessão do owner `038eac28`, 15/12/2026, PS5-TDF-0001. Projeção não secreta do cadastro real,
confirmada pelo coordenador (não é captura do payload completo):

```json
{
  "console_id": "a857c715-2bf4-4806-a726-7e4c4efd3824",
  "console_name": "PS5-TDF-0001",
  "console_identifier": null,
  "method": "remote_play_native",
  "network_route": "internet_psn"
}
```

Os logs `session.started` às 20:25 e `video_metrics` às 20:29–20:32 locais mostram esse UUID,
`console_nome=null`, H.264 `42001f`, `encoder=h264_nvenc`, `preset=null`, 1280×720 e recriações por bitrate.
Leitura limitada da configuração local confirmou apenas estes fatos: existe a chave `PS5-TDF-0001`,
seu experimento está habilitado e não existe uma chave correspondente ao UUID acima. Nenhum valor de
conta, DUID, token, lease ou conteúdo completo do config foi impresso ou copiado.

O backend selecionava `console_connection_configs.console_identifier` e o colocava em
`target.console_identifier`. Não selecionava nem enviava `consoles.name`. Com identifier nulo,
`for_console` tentava somente o UUID da URL; nenhuma dessas chaves correspondia ao nome no config.
Reiniciar o agente apenas recarregava a mesma configuração sem fornecer o nome ausente no despacho.

## Correção

- `services/consoles.console_ref`: lê também `consoles.name` como `console_name`, mantendo esse metadado
  privado no `ConsoleRef`. Não altera vínculos, concessões, autenticação ou banco.
- `NativePsnOrLanRemotePlayAdapter._target`: inclui `target.console_name` nos despachos normais, inclusive PSN.
  Inclui também `console_name_unique`, apurado na mesma seleção SQL: nenhum outro console **não excluído**
  pode ter o mesmo nome (comparação case-sensitive, retirando espaços nas pontas).
- `resolve_for_console`/`for_console`: ordem **UUID da URL → console_identifier → console_name**.
  Identificador/nome aceitam envelopes `target`, `settings` e topo, nessa ordem. Uma configuração explícita
  desligada em chave de maior prioridade vence uma habilitada por alias. Entrada sem a chave experimental
  não esconde uma flag configurada em outro alias. Nada é lido da oferta WebRTC do jogador.
- A resolução por **nome exige `console_name_unique=true` literal** no mesmo envelope que fornece o nome.
  Nomes duplicados deixam ambos os consoles sem a flag por nome: `aplicado=false motivo=nome_ambiguo`.
  Campo ausente, nulo ou inválido: `motivo=unicidade_nao_confirmada`. Não aceitar outro envelope como
  confirmação alternativa de um nome rejeitado. Configuração por UUID ou identificador mantém precedência
  e funciona independentemente dessa unicidade. Em nomes duplicados, usar chave por UUID explícito.
- O link guarda a chave e a origem efetivamente usadas ao criar o runtime. `connect`/`console/prepare`
  registram `aplicado=true/false`, chave, origem, perfil e preset, inclusive ao reutilizar runtime.
  O log descreve a configuração aplicada ao link, não promete sucesso do encoder físico.
  Polling e input não geram esse log. Identidades opacas são omitidas; não há dump do corpo HTTP.

Exemplo esperado após atualização coordenada da API local e do agente, em um novo connect normal:

```text
video_quality_experiment aplicado=true console_id=a857c715-2bf4-4806-a726-7e4c4efd3824 chave_config=PS5-TDF-0001 origem=console_name perfil=main preset=p5
```

Sem correspondência/flag, registrar `aplicado=false`; os parâmetros de vídeo continuam no caminho legado.
**Runtime reutilizado não reavalia a flag.** Alterar flag/nome ou unicidade não muda o link existente:
o log conserva seu estado real. A alteração vale apenas na próxima sessão **com runtime novo**, ou depois
de reinício autorizado do agente pelo coordenador em janela sem jogadores. Encerrar/reabrir uma sessão
que reutilize o mesmo runtime não basta. Runtimes podem ser compartilhados pelo mesmo `physical_device_id`.
Este PR não muda a política de substituição de runtimes ativos.

## Reprodução e testes

`test_card358_identity.py` usa os campos reais acima e o mesmo nome/UUID do incidente, omitindo os campos
privados que não participam da resolução. Confirma que o envelope antigo não contém informação suficiente
para casar o nome; o despacho corrigido permite ativar apenas o console correspondente.
Antes da correção: **8 falhas, 2 aprovações**. Depois, os testes incluem a cadeia SQL/ConsoleRef/destino,
prioridade de desligamento, isolamento, nomes em envelopes legados, omissão de identidade opaca e dois
connects HTTP PSN simulados (criação/reutilização, flag ligada/desligada), sem abrir transporte físico.
Resultado da seleção completa de regressões afetadas: **320 aprovados**, nenhum teste removido ou afrouxado.
Revisão de unicidade: quatro falhas reproduzidas antes da correção. Testes adicionais executam a seleção SQL
real em SQLite exclusivamente em memória (adaptação de placeholders/btrim/bool), com nomes duplicados,
espaços nas pontas, nomes diferentes e duplicata excluída. Verificam o bloqueio nos dois consoles, a
precedência UUID/identificador e o motivo no log; o teste HTTP altera a flag entre connects e confirma que
o runtime reutilizado conserva o estado anterior. Nenhum banco real é acessado por esses testes.
Resultado após a revisão: **330 testes afetados aprovados**, incluindo transporte/autorização PSN e vídeo.

Comando executado com pytest em venv novo sob `%TEMP%`, reutilizando PyAV/aiortc do agente pelo PYTHONPATH:

```powershell
$env:PYTHONPATH = "agent;backend;$env:LOCALAPPDATA\Timedefora\agent-venv\Lib\site-packages"
& "$env:TEMP\card358-identity-tests\Scripts\python.exe" -m pytest -q agent/tests/test_card358_identity.py agent/tests/test_card358_quality.py agent/tests/test_ps5_h264_browser.py agent/tests/test_ps5_psn_1080p.py agent/tests/test_h264_main.py agent/tests/test_nvenc_levels.py agent/tests/test_encoder_framerate.py agent/tests/test_h264_repasse.py agent/tests/test_card353_agent_video_measurement.py agent/tests/test_card347_spectator.py agent/tests/test_ps5_native_server.py backend/unit_tests/test_card358_console_name.py backend/unit_tests/test_ps5_adapter_association.py backend/unit_tests/test_operational_lease_transport.py --tb=short --junitxml=output/card358-identity-affected.xml
```

## Validação do owner, após publicação pelo coordenador

Manter a configuração e iniciar **um console por vez** pelo fluxo normal. Confirmar primeiro o log
`aplicado=true` e a chave/origem; depois conferir perfil/preset e encoder **efetivos** no painel #353.
`enabled=true` com `source_resolution=inherit` não pede 1080p automaticamente: a escolha de resolução
continua a existente. Este ajuste não muda resolução, bitrate, histerese, fallback ou controles.

Nada foi editado/reiniciado em produção; nenhuma sessão física foi aberta, nenhum banco consultado pelo
executor ou alterado. A projeção do cadastro foi fornecida pelo coordenador. A flag continua opt-in.
API e agente precisam receber a correção: um agente isoladamente atualizado não adivinha o nome que
um backend antigo omite quando o config está indexado por nome. Nome sem confirmação de unicidade não
é suficiente. CI completa e revisão do PR pendentes; nenhuma etiqueta/merge pelo executor.
