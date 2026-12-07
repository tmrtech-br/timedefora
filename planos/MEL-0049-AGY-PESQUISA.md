# MEL-0049 — Pesquisa Técnica AGY: Multiplayer ("Convide um amigo": 2 controles no mesmo console)

> **Escopo:** Investigação **somente leitura** (bibliotecas, distribuição de mídia WebRTC/SFU, licenças, protocolo Remote Play / couch co-op e matriz de testes). Nenhum código, banco ou configuração foi alterado.
> **Convenção de confiança:** toda conclusão é marcada como `CONFIRMADO`, `PROVAVEL`, `NAO VALIDADO` ou `INVIAVEL`, com evidência (`arquivo:linha` ou documentação consultada). Estimativas não são apresentadas como medições.

---

## 1. Distribuição de Vídeo e Áudio para 2 Espectadores (WebRTC direto vs. SFU)

### 1.1 Estado atual do ConsoleAgent (evidência de código)

- **1 peer WebRTC por console (`CONFIRMADO`):** `WebRtcHub.peers` ([webrtc.py:509](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L509)) mapeia `console_id → dict` único. No início de `WebRtcHub._answer` ([webrtc.py:538](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L538)), o agente chama `await self.close(console_id)`, encerrando a conexão anterior antes de criar a nova `RTCPeerConnection`. Portanto, hoje o agente envia **1 stream de vídeo + 1 stream de áudio para no máximo 1 peer por console**.
- **Encoder NÃO é compartilhado entre conexões (`CONFIRMADO`):**
  - Em `WebRtcHub._answer` ([webrtc.py:640-678](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L640-L678)), cada negociação cria uma trilha (`decoded = make_link_video_track(...)` em `:640`, e opcionalmente `encoded = link.encoded_video_track(decoded)` em `:648`), adiciona ao `pc` via `video_sender = pc.addTrack(entry['video'])` (`:659`) e instala `observe_sender(video_sender, metrics, lambda codec: encoder_for(...))` (`:675-678`).
  - Em `observe_sender` ([media_telemetry.py:385-416](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/media_telemetry.py#L385-L416)), no primeiro quadro (`next_frame`, `:397-405`), o código chama `encoder_factory(codec)` e grava `ObservedEncoder(encoder, metrics)` no slot privado `sender._RTCRtpSender__encoder` (`:391, :405`).
  - Logo, no `aiortc`, **cada `RTCRtpSender` (ou seja, cada `RTCPeerConnection`) instancia seu próprio encoder** (`SessionH264`, `PresetH264`, `HardwareH264`, `MainH264` ou `SessionVP8` em [video_encoder.py:145-172](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/video_encoder.py#L145-L172)).
- **Passthrough H.264 atual também é de consumidor único (`CONFIRMADO`):** em `EncodedH264Buffer.make_track` ([encoded_h264.py:152-158](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/remoteplay/media/encoded_h264.py#L152-L158)), a criação da trilha chama `buffer.discontinuity()` e o método `_pop(last_counter)` ([encoded_h264.py:142-146](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/remoteplay/media/encoded_h264.py#L142-L146)) remove os quadros da `deque` (`self._frames.popleft()`). Um segundo peer chamando `make_track()` invalidaria a fila do primeiro e disputaria os quadros.
- **Áudio por conexão (`CONFIRMADO`):** `a = link.audio_track() or make_audio_track()` ([webrtc.py:721](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L721)). No `ChiakiLink` ([links.py:142-143](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/links.py#L142-L143)), `audio_track()` retorna `None` e `make_audio_track()` ([webrtc.py:320-386](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L320-L386)) abre uma thread `audio-loopback` própria por conexão; `pc.addTrack(a)` codifica Opus por sender.

### 1.2 O que mudaria para 2 peers

1. **WebRTC direto no agente (2 `RTCPeerConnection`s no `aiortc`):**
   - Sem compartilhamento de bitstream: **2× CPU/GPU de encode** (2 encoders independentes) e **2× banda de upload** no PC do agente (`PROVAVEL`, pois cada `RTCRtpSender` no `aiortc` mantém seu próprio `_RTCRtpSender__encoder`).
   - Com refactor para compartilhar bitstream já codificado (ex.: cursor não destrutivo em `EncodedH264Buffer` para passthrough ou fan-out após `encoder.encode()`): reduz CPU de encode para ~1× (desde que ambos os peers aceitem mesmo codec/perfil/resolução; se um cair em fallback/REMB menor, ainda exige 2º encoder ou rebaixamento comum), **mas mantém 2× banda de upload no PC do agente** (`CONFIRMADO` pela topologia ponto-a-ponto).
   - Exige refatorar `WebRtcHub.peers` para suportar múltiplas conexões por `console_id` (ex.: `host` + `guest`), `ControlChannel` por peer (ou roteamento por `player_slot`) e política de `close()` independente por jogador.
2. **Via SFU (Cloudflare Realtime, LiveKit, mediasoup):**
   - O agente mantém **1 única conexão WebRTC de subida (ingest)** para o SFU (`1× encode`, `1× upload` no PC do agente), e o SFU replica o stream para os 2 espectadores na nuvem/servidor (`CONFIRMADO` pela arquitetura SFU documentada).
   - **Atenção aos controles:** o SFU distribui **mídia** (vídeo/áudio). Os comandos de gamepad dos 2 jogadores ainda precisam chegar ao agente — via DataChannel do backend/SFU, WebSocket no backend ou DataChannel direto; se o agente só fala com o SFU, o DataChannel de controle do 2º jogador precisa ser encaminhado (ou via backend/WS ou via DataChannel publicado pelo SFU, se suportado).

### 1.3 Comparativo: WebRTC Direto vs. SFU (2 espectadores)

| Critério | WebRTC Direto (agente → 2 peers) | Cloudflare Realtime SFU | LiveKit (Cloud / Self-hosted) | mediasoup (Self-hosted) |
|---|---|---|---|---|
| **Banda de upload extra no agente** | **+100% (2×)** — envia 1 stream completo por peer (`CONFIRMADO`) | **0% extra (1×)** — 1 upload para o SFU (`CONFIRMADO` docs) | **0% extra (1×)** — 1 upload para o SFU (`CONFIRMADO` docs) | **0% extra (1×)** — 1 upload para o SFU (`CONFIRMADO` docs) |
| **Latência adicional** | Menor caminho teórico (direto P2P/STUN, ou 1 salto se TURN) (`PROVAVEL`) | +1 salto (Anycast Cloudflare na borda mais próxima; sub-segundo) (`PROVAVEL` docs) | +1 salto (Edge mesh LiveKit; docs citam sub-100ms típico entre edges) (`PROVAVEL` docs) | +1 salto (depende da região da VPS onde o mediasoup roda) (`PROVAVEL` docs) |
| **Custo e limites de plano** | R$ 0 de SFU; custo apenas de TURN quando necessário (`CONFIRMADO`) | **Grátis até 1 TB/mês** de egress (compartilhado SFU+TURN); excedente **$0,05/GB**; ingress grátis (`CONFIRMADO` docs) | **Build ($0):** 5.000 min WebRTC + limite ~5 sessões agente / 100 participantes; **Ship ($50/mês):** 5.000 min agente; **Scale ($500/mês)** (`CONFIRMADO` docs) | **Licença ISC (grátis/comercial)**; custo = infraestrutura (VPS/banda + coturn) (`CONFIRMADO` docs) |
| **TURN** | Necessário para NAT simétrico/firewall restrito (usa `ice_servers` da oferta em [webrtc.py:463-482](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L463-L482)) (`CONFIRMADO`) | **TURN incluso grátis** quando usado com o Realtime SFU ($0,05/GB se standalone) (`CONFIRMADO` docs) | **TURN gerenciado incluso** no LiveKit Cloud; no self-hosted exige `coturn` próprio (`CONFIRMADO` docs) | **Não inclui TURN** — exige `coturn` separado para clientes atrás de NAT restrito (`CONFIRMADO` docs) |
| **Complexidade de implementação** | **Média:** refatorar `WebRtcHub` + `EncodedH264Buffer` + 2 encoders/CPU no agente (`CONFIRMADO`) | **Média-Alta:** agente vira publisher WebRTC para API HTTP/REST do Cloudflare + cliente vira subscriber (`PROVAVEL`) | **Média-Alta:** SDK/cliente Python no agente (`livekit`) + tokens JWT no backend + SDK no frontend (`PROVAVEL`) | **Alta:** serviço Node.js/Rust separado com C++ Workers + sinalização + `coturn` (`CONFIRMADO` docs) |

*Nota sobre estimativa de tráfego (não é medição):* considerando um stream típico de 3 a 6 Mbps (`max_kbps = 6000` em [webrtc.py:488](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L488)), 1 hora para 2 espectadores consumiria em ordem de grandeza ~2,7 a 5,4 GB de egress no SFU (estimativa aritmética, `NAO VALIDADO` em bancada).

---

## 2. Licenças e Riscos Legais

### 2.1 `pyremoteplay` (incorporada em `agent/pyremoteplay`)

- **Licença:** **GNU General Public License v3.0 (GPL-3.0)** (`CONFIRMADO` em [agent/pyremoteplay/LICENSE:1-2](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/pyremoteplay/LICENSE#L1-L2) e [agent/requirements.txt:8](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/requirements.txt#L8)).
- **Observação de integridade documental (`CONFIRMADO`):** [agent/README.md:75](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/README.md#L75) referencia `NOTICE.md`, mas o arquivo `agent/NOTICE.md` não existe neste worktree.
- **Implicações (GPL-3.0):** permite uso comercial, porém se o `ConsoleAgent` (que importa `pyremoteplay` diretamente no mesmo processo Python em [links.py:176-180](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/links.py#L176-L180)) for **distribuído** a terceiros (ex.: executável/instalador), o código-fonte completo da obra combinada precisa ser disponibilizado sob GPL-3.0. Se rodar apenas em máquinas internas da locadora sem distribuição externa do binário/código, a GPL-3.0 clássica (diferente da AGPL) não exige publicação por uso interno (`PROVAVEL` — requer validação jurídica).

### 2.2 `agent/remoteplay/media/` e `chiaki` / `chiaki-ng` / `chiaki-ng-core`

- **Módulos `agent/remoteplay/` no próprio repo:** possuem cabeçalho explícito `# SPDX-License-Identifier: AGPL-3.0-only` ([agent/remoteplay/__init__.py:1](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/remoteplay/__init__.py#L1), [agent/remoteplay/media/__init__.py:1](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/remoteplay/media/__init__.py#L1), [encoded_h264.py:1](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/remoteplay/media/encoded_h264.py#L1), [webrtc_control.py:1](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/remoteplay/media/webrtc_control.py#L1)) (`CONFIRMADO`).
- **`chiaki` / `chiaki-ng` / `chiaki-ng-core`:** licenciados sob **AGPL-3.0** (com exceção OpenSSL e permissões para App Store) (`CONFIRMADO` via busca na documentação oficial do projeto).
- **Uso comercial e distribuição/rede:** a AGPL-3.0 permite uso comercial, mas **dispara obrigação de abertura do código-fonte correspondente sob AGPL-3.0** não apenas na distribuição, mas também quando usuários interagem com o software modificado através de uma **rede** (como SaaS / locadora online). Hoje o agente executa o `chiaki-ng` em **processo separado** justamente para não incorporar código AGPL no processo principal ([chiaki.py:1](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/chiaki.py#L1)), embora [README.md:104](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/README.md#L104) registre que a análise jurídica da licença AGPL-3.0 ainda está pendente. Além disso, `agent/consoleagent/webrtc.py` importa diretamente módulos `AGPL-3.0-only` de `remoteplay.media` (`webrtc.py:393, :568`), o que deve constar na revisão jurídica.

### 2.3 Termos de Serviço da Sony (registro de risco)

- **Risco registrado (`CONFIRMADO` em [README.md:112](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/README.md#L112)):** o uso comercial de consoles PlayStation, contas PSN e protocolo Remote Play (engenharia reversa / automação de login e sessão) pode violar os Termos de Serviço da Sony Interactive Entertainment (risco de suspensão de contas/consoles ou exigência contratual). *Registro meramente informativo de risco técnico/operacional; não constitui parecer jurídico.*

---

## 3. Couch Co-op no Protocolo Remote Play (estado no repositório)

- **Referências a `couch_pad_join_req` / `couch_leave_req` no repositório:** **inexistentes (`CONFIRMADO`)**. Nenhuma ocorrência foi encontrada em `agent/pyremoteplay/` (`session.py`, `stream.py`, `stream_packets.py`, `controller.py`, `protobuf.py`, `takion_pb2.py`, `device.py`) nem em `agent/consoleagent/`. Em busca web pública, essas strings exatas também não retornaram em repositórios públicos indexados (`NAO VALIDADO` fora do código local).
- **Limitação atual de um único controle no código (`CONFIRMADO`):**
  1. **`RPDevice` (`agent/pyremoteplay/device.py`):** `RPDevice.__init__` ([device.py:143](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/pyremoteplay/device.py#L143)) instancia um único `self._controller = Controller()`, e `RPDevice.create_session` ([device.py:258-259](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/pyremoteplay/device.py#L258-L259)) conecta esse único controle à sessão.
  2. **Pacotes de feedback sem ID de controle (`agent/pyremoteplay/stream_packets.py`):**
     - `FeedbackHeader` ([stream_packets.py:838-868](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/pyremoteplay/stream_packets.py#L838-L868)) empacota apenas `!BHxII` (`type`, `sequence`, `key_pos`, `gmac`), sem campo de slot/player.
     - `FeedbackState` ([stream_packets.py:871-956](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/pyremoteplay/stream_packets.py#L871-L956)) empacota apenas motion, sticks (`left`, `right`) e, no PS5, 1 byte fixo de tipo (`1` DS4 / `0` DualSense em `:951`).
     - `FeedbackEvent` ([stream_packets.py:959-1020](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/pyremoteplay/stream_packets.py#L959-L1020)) empacota apenas `!BBB` (`0x80`, `button_id`, `state`).
  3. **Protobuf Takion (`agent/pyremoteplay/takion_pb2.py` e `protobuf.py`):** `takion_pb2.py:16` define `ControllerConnectionPayload` (`controller_id`, `connected`, `controller_type`) e `XmbCommandPayload` (`player_id`), mas `ProtoHandler.handle` ([protobuf.py:138-202](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/pyremoteplay/protobuf.py#L138-L202)) não trata `CONTROLLERCONNECTION` (cai em `RECV Unhandled Payload Type` na linha `:202`).
  4. **Camada `ConsoleAgent`:** `DirectLink.new_pad` ([links.py:747-750](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/links.py#L747-L750)) e `ChiakiLink.new_pad` ([links.py:148-149](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/links.py#L148-L149)) criam apenas 1 pad por sessão, e `WebRtcHub._answer` ([webrtc.py:566-600](file:///E:/LocadoraOnline/_worktrees/AGY-MEL0049/agent/consoleagent/webrtc.py#L566-L600)) aceita apenas 1 `ControlChannel` (`locaplay-controls`).
- **Suporte a 2º controle no protocolo Remote Play ou via 2 `VirtualPad`s no `chiaki-ng`:** `NAO VALIDADO` (o protocolo oficial do PS4/PS5 Remote Play historicamente associa 1 usuário/controle por sessão; múltiplas contas/controles no mesmo console via Remote Play exigem validação prática no console real ou inspeção de fonte do `chiaki-ng`).

---

## 4. Cenários de Teste e Matriz Sugerida

### 4.1 Separação: Co-op Local (Couch Co-op) vs. Multiplayer Online

| Modalidade | Como funciona no console | Dependência técnica principal | Risco / Observação |
|---|---|---|---|
| **Co-op Local (Couch Co-op)** — foco do MEL-0049 | 2 jogadores na mesma tela do mesmo console, com **Controle 1** e **Controle 2** | Injeção de 2 controles independentes no console (via protocolo Remote Play, `chiaki-ng` com 2 gamepads virtuais ViGEmBus, ou dispositivo físico/USB/Bluetooth no console) | **Bloqueador atual:** `pyremoteplay` só envia 1 controle; 2º controle via Remote Play é `NAO VALIDADO` |
| **Multiplayer Online** | 1 jogador no console LocaPlay + amigo no próprio console/PC (cross-play) | 1 controle no console LocaPlay + conta PSN com PS Plus ativo (para jogos pagos) + convite in-game | Não resolve "2 controles no mesmo console"; foge do escopo de couch co-op |

### 4.2 Jogos candidatos (separados por suporte Local vs. Online)

- **EA Sports FC:** suporta **Co-op Local** (Kick-Off / Torneio até 4 controles no mesmo console) e **Online** (`PROVAVEL` — padrão da franquia, validar título exato instalado). Ideal para testar 2 analógicos contínuos simultâneos.
- **Mortal Kombat / Tekken:** suportam **Versus Local** (2 controles na mesma tela, sem split-screen) e **Online** (`PROVAVEL`). Excelentes para medir **latência de input** e conflito de botões simultâneos entre P1 e P2.
- **It Takes Two:** suporta **Co-op Local** (tela dividida obrigatória — exige 2 controles, não inicia com 1) e **Online** (Friend's Pass) (`PROVAVEL`). Ótimo para testar bitrate/encoder em **split-screen** (dobro de movimento na cena).
- **Overcooked (1 / 2 / All You Can Eat):** suporta **Co-op Local** (até 4 controles na mesma tela fixa) e **Online** (Overcooked 2 / AYCE) (`PROVAVEL`). Bom para testar inputs rápidos e desconexão/reconexão do P2 sem derrubar a sessão do P1.

### 4.3 Matriz de Testes Sugerida (`NAO VALIDADO` — para execução futura em bancada)

| ID | Console | Rota | Dispositivos (P1 / P2) | Vídeo | Transporte WebRTC | O que validar |
|---|---|---|---|---|---|---|
| T1 | PS4 | LAN | PC / PC | 720p30 | Direto vs. SFU | Entrada do P2 sem derrubar P1; isolamento de `ControlChannel` P1≠P2 |
| T2 | PS4 | LAN | PC / Celular (iOS/Android) | 720p60 | SFU (ou Direto) | Áudio/vídeo sincronizados em mobile + controle virtual touch no P2 |
| T3 | PS5 | LAN | PC / PC | 1080p60 (VP8/H.264) | SFU | CPU/GPU do agente com 1× encode vs. 2× encode; split-screen (*It Takes Two*) |
| T4 | PS5 | PSN (`internet_psn`) | PC / Celular | 720p30 / 1080p30 | SFU + TURN | Queda de rede / reconexão só do P2 (`cleanup` sem matar P1) |
| T5 | PS4/PS5 | LAN + NAT restrito | 4G/CGNAT | 720p30 | TURN (Cloudflare/coturn) | Latência fim-a-fim em jogo de luta (*Mortal Kombat* / *Tekken*) e consumo de egress |
