# MEL-0133 — implementação parcial, bloqueada para liberação

Data: 12/12/2026. Base `c727b6aeb2336d68f9b734b982f616d97751f658`.
Branch `orca/mel133-impl`; sessão `orca_session_id:1b8725ff-317d-4bb0-af19-03ce15fbe96c`;
tarefa `task_f07a2b36576d`, despacho `ctx_c2b88d61d74c`.

## Regra atual (substitui a especificação inicial)

**FATO — decisão recebida do coordenador, mensagem `msg_744046f102cd`:** flag
configurada ligada por padrão; opção do jogador marcada por padrão, com opt-out
na sala de espera. Escolha por reserva e sessão, exclusiva do dono. Transmissão
pública cadastrada permanece como fallback, respeitando `public_streams_enabled`.
**PENDENTE:** validação jurídica de LGPD e termos PlayStation para opt-out.
Nada deste relatório constitui essa validação ou aprovação independente.

## Implementado (FATO de código, não demonstração em produção)

- `backend/migrations/099_spectator_preference.sql`: migração aditiva com preferência
  `true` em reservas e sessões. Somente escrita; **não aplicada em nenhum banco**.
- `backend/app/routers/play.py:447`, `spectator_preference`: autenticação existente,
  reserva bloqueada para escrita, propriedade revalidada, booleano estrito, auditoria.
  `services/spectators.py:set_preference` atualiza reserva e sessão pronta/ativa na
  mesma transação. Espectador diferente não pode alterar a opção do jogador.
- `services/sessions.py:prepare_session` copia a preferência; `join` revoga concessões
  locais do usuário antes de `ensure_now`; preparo revoga as do console. Não há
  alteração de cobrança, relógio, prioridade ou tokens de controle existentes.
- `services/settings_store.py`: flag configurada `spectator_mode_enabled=true`,
  allowlist vazia `spectator_console_ids`, cap inicial 1. Admin valida limites/UUIDs;
  desligar limpa o registro local. `/admin/settings` expõe contagem/rejeições e
  `production_block=privacy_not_proven`, sem token ou conteúdo.
- `services/spectators.py:SpectatorRegistry`: protótipo offline de concessões
  opacas, somente hash em memória, TTL máximo 60 s, vínculo imutável
  usuário/fila/console/sessão/geração, cap/intervalo de emissão e revogação atômica.
  Locks impedem duplicação de abas no processo. Reinício perde as concessões.
- `agent/consoleagent/spectators.py:LatestFrames`: fanout com um slot por leitor,
  descarte para leitor lento e fechamento separado. `SpectatorHub`: mapa separado,
  cap por console, vídeo gerado 320×180/10 fps, sem áudio, SDP apenas recvonly,
  rejeição de SCTP/application e fechamento de tracks/canais inesperados; usa
  `guard_track`/`guard_transport` existentes para lease/revogação e CPU desconhecida
  ou acima de 70% impede admissão. Não altera o hub ou a conexão do jogador.
- **Guard explícito e independente:** `/spectator-token` sempre nega e não emite
  credencial; o agente nega ações `spectator/*`; o hub recusa toda fonte que não
  seja exatamente `SyntheticSource`. Flag configurada true **não libera mídia**.
  O bloqueio vale também fora de produção; não existe env/config para contorná-lo.
- `frontend/src/components/SpectatorVideo.tsx`: seção de estado e checkbox
  persistido, marcado conforme a reserva. Integrado à sala de espera. Mantém o
  `PublicStreamCard` existente, inclusive quando o jogador desmarca. Sem mídia
  pública cadastrada, preserva o estado já apresentado pelo componente atual.
  Não cria DataChannel, player privado, gravação ou credencial em URL/storage.

## O que NÃO está concluído (FATO; impede considerar etapa 2 pronta)

1. O registro de tokens é **somente protótipo local**: não está conectado à
   autorização de fila no banco, suspensão/exclusão/cancelamento nem a um protocolo
   distribuído API→agente. Não há renovação, SDP/ICE ou emissão de tokens utilizáveis
   pela API; a rota fica fechada. Não é autorização completa de produção.
2. Não há fanout do fluxo Remote Play real nem integração do monitor de tela no
   ramo espectador. O hub só aceita pixels gerados. O OCR existente pode reconhecer
   título atrás de overlay e tem tolerância temporal: **não atesta privacidade**.
   Cortar sempre, com guard explícito, é a proteção demonstrável nesta entrega.
3. Não há player recvonly privado no frontend nem todos os estados operacionais de
   assistir/parar/renovar/vez. A seção atual comunica indisponibilidade e salva a
   preferência; não deve ser apresentada como funcionalidade de mídia concluída.
4. Allowlist/cap administrativos são parâmetros preparados; não governam tráfego
   real, pois não existe caminho de mídia privado liberado. Métricas locais não
   representam contadores distribuídos, TURN, NVENC ou sessões de clientes.
5. Necessários: revisão de desenho de persistência/revogação e ordem de locks,
   integração real protegida, testes DB/HTTP/UI e revisão independente/humana.

## Testes e desempenho: FATO x HIPÓTESE

**FATO — vermelho inicial:** `python -m unittest discover -s tests -p test_mel0133.py`
falhou por ausência do módulo novo antes da implementação. O teste integra emissão,
validação, revogação, concorrência entre abas e fanout; não substitui teste DB/HTTP.

**FATO — verde offline:** mesmo comando: **15 testes, 14 passaram, 1 pulado**
(sem aiortc no Python global). Casos: escopo, expiração, ausência de consentimento
efetivo, troca de sessão, kill switch, hash, múltiplas abas, proprietário, SDP,
buffer limitado, fonte real recusada, CPU desconhecida e contratos dos guards.
`python -m compileall -q` nos Python alterados e `git diff --check`: passaram.

**FATO — dependências de laboratório:** `.venv` exclusiva deste worktree, ignorada
pelo git, com aiortc 1.17.0, PyAV 18.1.1, numpy 2.4.6 e psutil 7.2.2. Nenhuma
instalação em produção ou mudança no pin do projeto.

**FATO — tentativa WebRTC:** primeira oferta recvonly gerada por aiortc revelou
rejeição indevida de declarações SSRC; corrigida preservando a proibição de
sendrecv/sendonly/audio/application. A tentativa seguinte foi interrompida sem
conclusão. Descoberta: aioice enumera interfaces locais por padrão; o teste foi
corrigido para vincular UDP exclusivamente a `127.0.0.1`, sem STUN/TURN. Não houve
acesso à API 8000, ConsoleAgent real, console físico ou sessões de clientes.

**FATO — guarda de CPU:** na execução posterior com `.venv`, a amostra inicial
ultrapassou **70%** e o teste WebRTC foi **pulado**. Não repeti carga após o corte.
Não há evidência verde de entrega de quadros WebRTC/revogação RTP nesta entrega.

**FATO — harness escrito:** `tests/mel0133_loopback.py`, matriz declarada
`1/0,1/1,1/3,1/5,2/0,2/6,2/10`; execução automática restrita a `1/0,1/1`, 1 s
por cenário, máximo 2 s, vídeo gerado e CPU amostrada a cada 100 ms; para >70%
encerra. Sem destinos/configurações de rede externos. Não executado após a guarda
acionar. Comando para futura janela autorizada e host sem pressão:

```
.venv/Scripts/python.exe tests/mel0133_loopback.py --seconds 1 --output output/mel0133_perf.json
```

**HIPÓTESE, não resultado:** o fanout limitado pode isolar leitores lentos; não
demonstra custo de encoders, atraso do jogador, upload, NVENC ou escala aprovada.
O baseline do harness e os espectadores usam fontes geradas independentes: ele
mede transporte/encode sintético, **não** reutilização de um fluxo privado real.
Não mede comando ponta a ponta ou latência óptica. Aceites de +5 ms p95 comandos
e +10 ms p95 vídeo **pendentes**. Matriz completa e PS5 real ficam com o owner.

**Não executados:** CI, testes DB/HTTP, tsc/build/e2e (sem node_modules no worktree),
matriz completa ou qualquer validação em produção. Não houve deploy, restart,
aplicação de migração, PR, merge, acesso Trello ou aprovação do próprio código.

## Handoff e decisões

Entregar como **DEVOLVER / implementação parcial**, não como etapa 2 concluída.
Preservar guard fechado; não ativar produção. Coordenador deve reservar continuidade
de integração e QA em janela de CPU segura, revisar migração 099 antes de qualquer
aplicação e obter revisão independente/humana e avaliação jurídica. Nenhuma
autorização de migração, deploy ou hardware real é inferida deste commit.

Arquivos/contratos adicionais: migração 099 e novos módulos/testes acima. Não há
alterações em gate.yml, regressivo centralizado, autenticação/pagamento ou termos.
Um commit local do item; push somente na branch despachada conforme autorização
expressa da tarefa. Hash e confirmação de push constam no retorno final.
