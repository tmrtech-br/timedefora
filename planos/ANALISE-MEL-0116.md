# Análise Técnica — MEL-0116: L3/R3 e Analógico Direito (Mouse, Gamepad e Celular)

> **Escopo:** somente análise (sem alterações de código). Preserva integralmente o protocolo de entrada (`CONTROL_AXES`, `ALLOWED_COMMANDS`, pacotes `state`/`button`/`axis`) e os bloqueios de segurança (`PS`, `Touchpad` e `Share` conforme política; `Options` mantido).

---

## 1. Mapeamento do Fluxo Ponta a Ponta (`arquivo:função:linha`)

### 1.1 Navegador (PC — Teclado, Mouse e Controle USB/Bluetooth)
- **Captura de teclado/mouse/gamepad:** `frontend/src/app/jogar/[sessionId]/page.tsx` (`Player`, linhas `213-307`)
  - **Botões L3/R3:**
    - Teclado padrão em `frontend/src/lib/keymap.ts` (`DEFAULT_KEYS`, linha `35`): `l3: 'KeyC'`, `r3: 'KeyV'`.
    - Gamepad API em `frontend/src/app/jogar/[sessionId]/page.tsx` (`loop`, linhas `287-293`) usando `GAMEPAD_BUTTONS` (`frontend/src/components/InputTester.tsx:8-9`), onde índice `10` = `'l3'` e índice `11` = `'r3'`.
    - Bloqueio de botões: `BLOCKED_PAD` (`page.tsx:38`) e `isPlayerButtonBlocked` (`frontend/src/lib/input-state.ts:9-11`) bloqueiam `ps`, `home`, `guide`, `touchpad`, `touchpad_settings` e `share` (quando `shareOn` é falso).
  - **Eixo direito (`right_x`, `right_y`):**
    - Teclado (`STICK_KEYS`, `page.tsx:43-46`): `rs_left/rs_right/rs_up/rs_down` mapeados para `KeyJ/KeyL/KeyI/KeyK` (`keymap.ts:37`), enviando `-1`, `0` ou `1` via `applyKeySticks` (`page.tsx:224-225`).
    - Gamepad (`loop`, `page.tsx:282-286`): lê `pad.axes[2]` (`right_x`) e `pad.axes[3]` (`right_y`) via `requestAnimationFrame`.
    - Mouse (`mouseDown`/`mouseMove`, `page.tsx:236-252`): no 1º clique sobre o vídeo, chama `lockPointer(screen.current, currentTuning().rawMouse)` (`frontend/src/lib/tuning.ts:105-113`); com `pointerLockElement === screen.current`, `mouseMove` acumula `e.movementX` e `e.movementY` via `addWebRtcMouse(sessionId, e.movementX, e.movementY, bindings.mouse_sensitivity)` (`frontend/src/lib/webrtc-controls.ts:63-68`).
- **Configuração de sensibilidade:** `frontend/src/components/KeyBindings.tsx` (`KeyBindingsEditor`, linhas `132-137`) e `backend/app/routers/me.py` (`BindingsIn`, linha `301`): `mouse_sensitivity` em `[0.1, 3.0]` (passo `0.1`, padrão `1.0`).
- **Consolidação e envio WebRTC:**
  - `frontend/src/lib/input-state.ts`: `mouseAxis` (linhas `13-19`), `ControlState.addMouse` (linhas `35-39`), `ControlState.packet` (linhas `61-88`).
  - `frontend/src/lib/webrtc-controls.ts`: `registerWebRtcControls` (linhas `10-47`) cria o loop de envio; `sendWebRtcControl` (linhas `49-56`) envia bordas de botão imediatamente e consolida eixos no próximo tick.
  - `frontend/src/components/ConsoleVideo.tsx` (linhas `226, 243`): cria o `RTCDataChannel('locaplay-controls', { ordered: false, maxRetransmits: 0 })` e registra com `currentTuning().fastMouse`.

### 1.2 Controle Virtual do Celular (`TouchGamepad`)
- **Componente:** `frontend/src/components/TouchGamepad.tsx`
  - **L3/R3:** renderizados por `Btn` (linhas `12-35`) dentro de `.tg-bar` no topo central da tela (`TouchGamepad`, linhas `96-101`): `<Btn name="l3" label="L3" className="tg-small" ... />` e `<Btn name="r3" label="R3" className="tg-small" ... />`.
  - **Eixo direito (`right_x`, `right_y`):** `Stick` (`side="right"`, linhas `37-75` e `95`) calcula `dx, dy` normalizados pelo raio do elemento, limita ao círculo unitário (`len > 1`), arredonda para `0.01` e chama `send({ type: 'axis', name: 'right_x' | 'right_y', value })` em `onPointerDown` e `onPointerMove`, zerando em `release()` (`onPointerUp`/`onPointerCancel`/`onLostPointerCapture`).
- **Estilos:** `frontend/src/app/globals.css` (linhas `927-951`), especialmente `.tg-bar` (linha `948`) e `.tg-small` (linha `949`).

### 1.3 Backend e Transporte até o Agente
- **Sessão real (WebRTC direto navegador ↔ agente):** o tráfego de controle vai direto pelo DataChannel `locaplay-controls`, autorizado na oferta em `backend/app/routers/play.py` (`session_webrtc`, linhas `446-456`) → `backend/app/services/sessions.py` (`webrtc_offer`, linhas `244-279`) → `backend/app/gamebridge/agent_client.py` (`AgentDelegatingAdapter.webrtc_offer`, linhas `267-273`).
- **Sessão simulada / fallback HTTP:** `play.py:406-409` (`session_input`) → `sessions.py:282-312` (`send_input`, rate limit `3600/60s`) → `backend/app/gamebridge/contract.py:155-181` (`validate_command`) → `agent_client.py:259-263` → `agent/consoleagent/server.py:411-424`.

### 1.4 Agente e Tradução para Entrada do PS5
- **Recepção WebRTC:** `agent/consoleagent/webrtc.py` (`WebRtcHub._answer`, linhas `566-599`) encaminha mensagens do DataChannel para `ControlChannel.submit` (`agent/remoteplay/media/webrtc_control.py:105-154`).
- **Fila e cadência no agente:** `ControlChannel` (`webrtc_control.py:63-247`) valida via `validate_command` (linhas `36-60`), consolida estados em `pending`, aplica em lote via `_apply_batch`/`_write` (linhas `156-203`) respeitando `max_rate=120` Hz (`8,33 ms`), e expira comandos após `0.35 s` sem pacotes (`_expire`, linhas `205-210`).
- **Roteamento de sessão:** `agent/consoleagent/runtime.py` (`ConsoleRuntime.input`, linhas `1726-1775`) valida sessão/política e chama `pad.apply(...)`.
- **Tradução para o PS5:**
  - **Remote Play direto / PSN (`DirectLink` / `PsnLink`):** `agent/consoleagent/links.py` (`DirectPad.apply`, linhas `223-242`) mapeia `l3`/`r3` para `'L3'`/`'R3'` (`_BUTTONS`, linha `167`) e `right_x`/`right_y` para `('right', 'x' | 'y')` (`_AXES`, linha `170`), chamando `pyremoteplay.Controller.button` (`agent/pyremoteplay/controller.py:223-244`) e `Controller.stick` (linhas `267-307`).
    - Botões (`L3=0x8F`, `R3=0x90`, somando `+32` quando ativo) viram `FeedbackEvent` (`agent/pyremoteplay/stream_packets.py:959-1019`) enviados imediatamente via `RPStream.send_feedback` (`agent/pyremoteplay/stream.py:309-330`).
    - Analógicos escalam `[-1.0, 1.0]` para `[-32767, 32767]` (`StickState`, `stream_packets.py:128-171`), acordam a thread `Controller.__worker` (`controller.py:75-91`) e enviam `FeedbackState` (`stream_packets.py:871-956`; no PS5 adiciona `0, 1` indicando modo DS4 na linha `951`).
  - **Modo Chiaki (`ChiakiLink`):** `agent/consoleagent/gamepad.py` (`VirtualPad`, linhas `19-84`) emula um DS4 via ViGEmBus (`DS4_BUTTON_THUMB_LEFT`/`RIGHT` e `right_joystick_float`).

---

## 2. Medições Extraídas do Código Atual

| Parâmetro | Mouse (PC) | Gamepad USB/BT (PC) | TouchGamepad (Celular) | Agente / PS5 |
|---|---|---|---|---|
| **Ganho atual** | `movement = 0.768 * (|px|/ms) * clamp(sens, 0.1, 3.0)` (`input-state.ts:16-18`) | 1:1 linear (`page.tsx:283-284`) | 1:1 linear pelo raio (`TouchGamepad.tsx:47-53`) | Escala `[-1,1] → [-32767, 32767]` (`stream_packets.py:131-151`) |
| **Zona morta** | Piso mínimo `0.12` na saída (`input-state.ts:18`) | `DEADZONE = 0.12` por eixo (`page.tsx:42, 284`) | **Nenhuma (0.00)** | Sem zona morta adicional (usa a do jogo no PS5) |
| **Curva** | Saturante `1.25 * m / (1 + m)` com piso `0.12` (`input-state.ts:18`) | Linear, quantizado em `0.02` (`Math.round(raw * 50) / 50`) | Linear, quantizado em `0.01` (`TouchGamepad.tsx:52-53`) | Linear |
| **Taxa de envio** | `16 ms` (`62,5 Hz` com `fastMouse=true`, padrão em `tuning.ts:39`) ou `32 ms` (`31,25 Hz`); `MIN_MOUSE_WINDOW_MS = 8 ms` (`input-state.ts:6`) | `requestAnimationFrame` (só envia se `v !== padAxes[name]`) + heartbeat `32 ms` (`webrtc-controls.ts:35`) | `onPointerMove` (consolida em `32 ms` no `ControlState`, `webrtc-controls.ts:35, 53`) | `ControlChannel` até `120 Hz` (`8,33 ms`); `Controller` envia por evento (`_should_send`) com keepalive máx. `200 ms` (`controller.py:31, 159`) |
| **Pointer Lock** | Ativo (`lockPointer`, `tuning.ts:105-113`), com `unadjustedMovement: true` (`rawMouse` padrão `true`) | N/A | N/A | N/A |

---

## 3. Causas Raiz dos Problemas

### Problema 1 — L3/R3 difíceis de acionar no navegador e no celular
1. **Celular (`TouchGamepad`):** `L3` e `R3` ficam isolados na barra superior central `.tg-bar` (`TouchGamepad.tsx:96-101`, `globals.css:948`) com altura de apenas `24–30 px` (`.tg-small`, `globals.css:949`). Para acionar `L3` (correr/inclinar) ou `R3` (inclinar/corpo a corpo), o jogador precisa soltar os analógicos ou gatilhos e esticar o dedo até o topo da tela, inviabilizando uso simultâneo em jogos como Rainbow Six Siege.
2. **Navegador (Teclado/Mouse):** no padrão (`keymap.ts:35`), `l3` é `KeyC` e `r3` é `KeyV` (ambas disputam o polegar/indicador com `Space` e `WASD`), enquanto botões laterais do mouse (`Mouse3`/`Mouse4`) ou teclas de fácil alcance (`Shift`/`Q`/`E`) não vêm associados de forma ergonômica para FPS.
3. **Gamepad no navegador:** depende exclusivamente do *standard mapping* (índices `10` e `11` em `InputTester.tsx:8`); não há remapeamento nem atalho alternativo caso o controle físico no celular/navegador tenha clique duro ou mapeamento divergente.

### Problema 2 — Analógico direito: só gira ao arrastar, baixa sensibilidade no 3×, sem giro contínuo e sem ajuste de curva/zona morta
1. **Mouse só gira ao arrastar (sem giro contínuo):** `Pointer Lock` (`tuning.ts:105-113`) só entrega `e.movementX/Y` enquanto o mouse físico se desloca. Em `ControlState.packet` (`input-state.ts:78-86`), `this.mouse.dx/dy` são zerados a cada `16 ms`; no tick seguinte sem movimento físico, `mouseAxes.right_x/y` vira `null` e o eixo cai imediatamente para `0`. Ao atingir o limite do mousepad (ou na borda sem Pointer Lock), a câmera trava.
2. **Sensibilidade baixa mesmo em 3×:** em `mouseAxis` (`input-state.ts:16-18`), o fator `0.768` dividido por `duration` em milissegundos gera `movement = 0.768 * (|px|/16) * 3 = 0.144 * |px|`.
   - Um movimento rápido de `10 px` em `16 ms` (`625 px/s`) produz `movement = 1.44` → saída `0.12 + 0.88 * (1.25 * 1.44 / 2.44) = 0.769` (não satura em `1.0`).
   - Em `1.0×`, o mesmo movimento produz apenas `0.476`. Para atingir `1.0` em `1.0×`, seriam necessários `~83 px` em `16 ms` (`> 5.200 px/s`).
3. **Curva inadequada para FPS e zona morta rígida:**
   - A curva atual (`0.12 + 0.88 * ...`) impõe um salto mínimo fixo de `0.12` (insuficiente para vencer zonas mortas de `0.15–0.20` em alguns jogos de console, ou brusco quando o jogo tem zona morta menor) e achata movimentos rápidos assintoticamente antes de `1.0`.
   - Não há configuração de **curva** (linear/exponencial/S), **zona morta interna/externa** (antideadzone) nem **multiplicador maior** no perfil (`me.py:301` trava `le=3.0`).
4. **Celular (`TouchGamepad`):** `Stick` (`TouchGamepad.tsx:37-75`) já mantém o valor enquanto o dedo permanece segurado na borda (só zera em `release()`, linhas `55-60`), mas usa curva puramente linear `1:1` e sem zona morta/antideadzone, dificultando microajustes de mira no centro e giros rápidos na borda.

---

## 4. Opções de Solução, Trade-offs, Latência e Riscos

### 4.1 Analógico Direito (Mouse no PC e Stick no Celular)

| Opção | Prós | Contras | Impacto na Latência | Riscos |
|---|---|---|---|---|
| **A. Calibração de Ganho, Curva e Antideadzone** (elevar teto de sensibilidade ou ganho base de `mouseAxis`, adicionar curva exponencial/potência configurável e antideadzone configurável para vencer a zona morta do jogo) | Resolve a baixa sensibilidade no 3×; permite mira precisa no centro e giro rápido; 100% no frontend (`input-state.ts`, `keymap.ts`) sem mudar protocolo | Requer ajuste fino por jogo (alguns jogos têm deadzone `0.10`, outros `0.20`) | **0 ms** (cálculo local síncrono em `packet()`) | Antideadzone muito alta causa *drift* ou tremor na mira parada |
| **B. Modo Contínuo / "Borda Virtual" no Mouse** (manter um vetor de deflexão integrado com decaimento/retorno configurável ou ativar modo joystick virtual onde deslocar o mouse posiciona o stick até retornar ao centro, ou segurar tecla/botão mantém giro) | Permite girar 360° continuamente sem levantar o mouse; atende diretamente "manter câmera girando até soltar" | Em *joystick virtual* sem retorno automático, o jogador precisa centralizar o mouse para parar a câmera (sensação diferente de FPS nativo) | **0 ms** adicionais no transporte; mantém envio em `16 ms` | Sem botão de recentralização rápida ou zona de retorno, a câmera pode continuar girando após parar a mão |
| **C. Pointer Lock + Híbrido (Pointer Lock padrão para FPS + modo Joystick Virtual opcional)** | Mantém `Pointer Lock` (`unadjustedMovement: true`) como padrão para resposta 1:1 de mira, e oferece opção "Giro contínuo (joystick virtual)" para quem prefere arrastar até a borda e segurar | Dois modos para explicar na UI de `/controles` | **0 ms** (usa o mesmo `ControlState`) | Complexidade moderada de UX; precisa de indicador claro na tela quando em modo contínuo |
| **D. Curva e Zona Morta no `TouchGamepad` (Stick Direito)** | Melhora drasticamente mira fina no celular sem alterar a retenção contínua já existente em `Stick` | Precisa de preset ou slider simples para não poluir a tela | **0 ms** (cálculo em `TouchGamepad.tsx:move`) | Curva muito agressiva dificulta controle de recuo |

### 4.2 Acionamento de L3 e R3 (Celular e Navegador)

| Opção | Prós | Contras | Impacto na Latência | Riscos |
|---|---|---|---|---|
| **E. Botões dedicados ergonômicos L3/R3 próximos aos analógicos (Celular)** (ex.: botões flutuantes ao lado/acima de `tg-stick-left` e `tg-stick-right`, tamanho ≥ `44×44 px`, com opção de *toggle* ou *hold* para corrida/inclinação) | Acionamento imediato com o polegar sem soltar o stick por muito tempo; suporte a *hold* e *toggle* (essencial para R6 lean e corrida) | Ocupa um pouco mais de área útil na metade inferior da tela | **0 ms** (disparo imediato em `onPointerDown` via `sendWebRtcControl`) | Toques acidentais se colados demais à borda do `Stick` |
| **F. Toque duplo no `Stick` (Celular)** (duplo toque rápido no analógico esquerdo = L3; no direito = R3; manter pressionado após o 2º toque = segurar L3/R3) | Zero botões extras na tela; preserva visão limpa do jogo | Difícil de executar sob pressão em tiroteio; conflita com reposicionamento rápido do polegar na mira | **+150 a 250 ms** de ambiguidade se esperar janela de detecção, ou falso positivo ao reposicionar o dedo | Acionamentos involuntários ao corrigir a posição do dedo no stick direito |
| **G. Pressão longa no `Stick` (Celular)** (segurar o stick parado ou com força por `X ms` ativa L3/R3) | Não adiciona botões visuais | **Incompatível com jogos de tiro:** atrasa corrida/lean e dispara L3/R3 acidentalmente quando o jogador apenas segura a mira ou anda devagar | **+250 a 400 ms** (inaceitável para lean em R6 ou sprint reativo) | Altíssima taxa de falso positivo e sensação de controle travado |
| **H. Atalhos ergonômicos no PC (Navegador)** | Facilita L3/R3 sem sair de WASD/Mouse (ex.: permitir/sugerir `Mouse3`/`Mouse4` ou `ShiftLeft`/`KeyF` no perfil) | Depende de mouse com botões laterais para `Mouse3`/`Mouse4` | **0 ms** | Conflito com mapeamentos existentes se alterar o padrão global sem opção de escolha |

---

## 5. Recomendação

1. **Analógico Direito (PC — Mouse):**
   - **Corrigir o ganho e a curva de `mouseAxis` (`frontend/src/lib/input-state.ts:13-19`):** recalibrar o ganho base para que movimentos médios em `1.0×` atinjam ~`0.65–0.80` e em `3.0×` saturem facilmente em `1.0`, substituir o piso fixo `0.12` por **antideadzone configurável** (padrão `0.12`, faixa `0.00–0.25`) + **curva de resposta** (linear / precisão FPS / rápida) + ampliar limite de `mouse_sensitivity` até `5.0` ou `6.0` (em `KeyBindings.tsx` e `me.py`, mantendo retrocompatibilidade).
   - **Manter `Pointer Lock` (`unadjustedMovement: true`) como padrão** e adicionar um **modo opcional "Giro contínuo (Joystick virtual)"** no mouse (ou "Segurar giro na borda"): quando ativado, o deslocamento do mouse move um cursor virtual dentro de um círculo normalizado `[-1, 1]`, mantendo a câmera girando continuamente enquanto o cursor estiver deslocado (inclusive preso na borda), com tecla/botão ou retorno suave ao soltar.
2. **Analógico Direito (Celular — `TouchGamepad`):**
   - Manter a retenção contínua já existente em `Stick` e aplicar **zona morta de `0.06` + curva suavizada (ex.: potência `1.5`)** no stick direito para dar precisão de mira no centro sem perder velocidade máxima na borda.
3. **L3 e R3 (Celular — `TouchGamepad`):**
   - **Adotar Botões Dedicados Ergonômicos (Opção E)** posicionados próximos aos respectivos analógicos (`L3` perto de `tg-stick-left`, `R3` perto de `tg-stick-right`), com área de toque ≥ `44×44 px` e opção de comportamento **Segurar (Hold)** ou **Alternar (Toggle)** (ideal para inclinar no Rainbow Six e correr sem cansar o dedo).
   - **Descartar Pressão Longa (Opção G)** pelo atraso incompatível com FPS e **deixar Toque Duplo (Opção F) apenas como opção secundária** (desligada por padrão).
   - Manter `Options` e `Share` na barra superior `.tg-bar`, sem alterar bloqueios.
4. **L3 e R3 (PC — Navegador):**
   - Manter o remapeamento livre em `/controles` (incluindo `Mouse3`/`Mouse4` já suportados por `KEY_CODE` em `me.py:295`) e documentar preset sugerido para FPS.

---

## 6. Plano de Teste com Jogo de Tiro (ex.: Rainbow Six Siege / Call of Duty no PS5)

1. **Pré-condições:**
   - Sessão real no PS5 via WebRTC (`fastMouse=true`, `rawMouse=true`), sem alterar protocolo `state`/`button`/`axis` e verificando que `PS`, `Touchpad` e `Share` (quando desabilitado) continuam bloqueados e `Options` funcional.
2. **Caso 1 — L3/R3 no Celular (`TouchGamepad`):**
   - Em partida/campo de tiro do R6 Siege: acionar `L3` para correr e `L3`/`R3` mirando (`L2` + `L3`/`R3`) para inclinar esquerda/direita enquanto move os dois analógicos simultaneamente.
   - Critério de aceite: resposta imediata (`< 1 tick` no cliente, envio na borda via `sendWebRtcControl`), zero perda de captura do `Stick` ao tocar `L3`/`R3`, e funcionamento correto em modo *Hold* e *Toggle*.
3. **Caso 2 — L3/R3 no PC (Teclado/Mouse e Gamepad):**
   - Testar `L3`/`R3` remapeados (ex.: `Mouse3`/`Mouse4` e `KeyC`/`KeyV`) e via controle USB/Bluetooth (índices `10`/`11`).
   - Critério de aceite: sem teclas presas ao sair de `Pointer Lock` (`Esc` ou `blur`), e zero envio de botões bloqueados.
4. **Caso 3 — Analógico Direito com Mouse (PC):**
   - **Teste de giro 360° e sensibilidade:** medir distância física no mousepad para giro de 180°/360° em `1.0×` e `3.0×+`, validando que `3.0×` atinge saturação (`±1.0`) sem esforço excessivo.
   - **Teste de microajuste (mira fina):** movimentos lentos de `1–3 px` sobre alvo a média distância sem saltos bruscos (validando antideadzone + curva).
   - **Teste de giro contínuo (modo joystick virtual / borda):** deslocar até o limite e manter imóvel por `2 s`; câmera deve girar continuamente até recentralizar/soltar, e neutralizar em `< 350 ms` ao soltar/desfocar.
5. **Caso 4 — Analógico Direito no Celular (`TouchGamepad`):**
   - Segurar o stick direito na borda por `3 s` (giro contínuo estável até soltar) e fazer microajustes próximos ao centro (sem *drift* ao soltar).
