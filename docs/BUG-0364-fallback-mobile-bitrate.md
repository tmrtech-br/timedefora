# #364 — fallback móvel e estabilidade do alvo experimental

O experimento continua desligado por padrão. `fast_start` e `stable_fps`
continuam `false`; não há flag nova. O painel segue soberano: painel em
6000 kbps limita o encoder e o piso a 6.000.000 bps.

## Oferta incompatível

`enable_quality_for_connection` exige o perfil solicitado e packetization-mode 1,
com nível 4.0 ou assimetria permitida. A rejeição anteriormente virava
`WebRtcUnavailable` antes da resposta SDP e o cliente repetia a oferta.
Agora essa conexão usa o encoder padrão, recodifica em até 720p30 e negocia
H.264 nível 3.1. Não muda o link Remote Play nem a configuração do console;
outras conexões compatíveis continuam experimentais. O fallback também vale
para `mode=passthrough`, sem repassar SPS Main para receptor Baseline.
O fallback trata incompatibilidade de perfil/nível e packetization-mode 0. Nesse
modo, usa libx264 com slices limitadas ao tamanho RTP e envia um NAL por pacote,
sem FU-A/STAP-A. Testes com vídeo ruidoso codificam/decodificam três quadros e
verificam tipo/tamanho de todos os payloads; NAL fora do limite causa erro explícito.
Configuração não suportada
(inclusive 1080p60), formato de oferta inválido, codec ausente ou negociador
indisponível são recusados com motivo explícito.
A decisão antecede a telemetria: fallback não inicia o coletor do experimento
nem marca hardware NVENC/QSV experimental.

Ofertas sintéticas Safari-like contêm `640c1f` e `42e01f`; Android-like contém
Baseline/Constrained Baseline, podendo também oferecer Main. Isso não determina
os codecs de todo dispositivo: o SDP efetivo decide. `4d001f` com assimetria
é aceito como Main; `4d801f` representa Constrained Baseline e não é promovido.
Constrained High não é tratado como Main ou High irrestrito.

Referências: [RFC 6184, seção 8.2.2](https://www.rfc-editor.org/rfc/rfc6184.html#section-8.2.2)
e [exemplo de SDP publicado no WebKit](https://bugs.webkit.org/show_bug.cgi?id=292858).

O log `quality_experiment_fallback` contém causa, família de dispositivo de uma
lista fixa e até 16 identificadores H.264 hexadecimais. Não grava SDP, IP, ICE,
user agent livre ou identificação do jogador. `device_family` é classificação
diagnóstica, nunca autorização. O endpoint registra a mensagem da exceção
`WebRtcUnavailable`, antes omitida do log técnico.

## Bitrate

Com `fast_start=true`, rota direta, RR recente sem perda e RTT válido baixo
mantêm o piso no teto efetivo, mesmo com dips de REMB. PLI/FIR solicita recuperação
do decodificador; isoladamente não comprova congestionamento e não remove esse
piso. O tratamento original de PLI/FIR continua chamando o sender para recuperar
o vídeo. RR com perda, NACK e RTT crescente ainda removem o piso; relay, ausência
de evidência e RR antigo continuam sem piso. Não se presume saúde na largada.

Um dip parcial sem evidência de dano exige alvo pelo menos 20% menor durante
**5 segundos contínuos** e intervalo de pelo menos 5 segundos desde a última
reconfiguração. Perda RR/NACK recente, RTT crescente ou colapso superior a 50%
permitem redução após **1 segundo** contínuo com delta mínimo de 10%. O primeiro
ajuste e colapsos >50% têm intervalo mínimo de 1 s; reduções seguintes exigem
intervalo mínimo de 5 s. Alterar um teto para baixo segue imediato.
O piso saudável ainda vence dips de REMB, inclusive fortes. Voltar ao alvo atual
cancela a janela. Recuperação do piso exige os 8 segundos limpos existentes;
subir a taxa exige delta mínimo de 10%, intervalo de 10 segundos, ausência de
congestionamento recente e degraus máximos de 25%. Diferenças menores são retidas
para evitar reconfigurações por ruído, inclusive perto do teto.
Reduzir um teto efetivo é imediato para respeitar o limite.
Com `fast_start=false`, os limiares anteriores permanecem.

O teste de 60 segundos alterna REMB de 2,5/3,2/5,6 Mbps, RR sem perda, RTT de 3 ms
e PLI: alvo de 6 Mbps e zero reconfigurações. São evidências de controle,
não medição de bitrate real do hardware. Alterar a taxa não chama `reset()` nem
solicita keyframe; pedidos reais de recuperação continuam atendidos. FFmpeg/driver
NVENC pode inserir IDR na reconfiguração, como já observado na bancada anterior;
este card reduz as reconfigurações, sem prometer eliminar o IDR interno do driver.

A oferta multiperfil Chrome desktop de `agent/tests/fixtures/` vem de inv_D e é
representativa/reconstruída, não capturada. Negocia Main no PT 127; os testes
também verificam rejeição explícita de 1080p60 e flags após fallback.

O transceiver de vídeo é criado antes do diagnóstico para decidir o fallback
antes da coleta. Risco: duplicar sender/m-line se `addTrack` criasse outro.
No aiortc 1.17.0 auditado, `addTrack` encontra transceiver do mesmo tipo, não parado
e sem track, chama `replaceTrack` e devolve o mesmo sender. Aqui o peer é novo e
o fluxo é serializado; testes verificam um transceiver, uma m-line e identidade
do track para ofertas mobile/desktop, experimento e fallback. A adaptação continua
restrita à versão auditada; atualização da biblioteca exige rever esse contrato.
Não há confirmação em bancada de navegador/console real.

## Mouse e validação manual pendente

`console_send_interval` mede envios de **estado**, não espera de fila ou latência
de cada comando. `Controller.update_sticks` suprime estado idêntico e o reenvia
após 200 ms (`STATE_INTERVAL_MAX_MS`, apesar do nome, está em segundos).
Portanto p50 de 218 ms durante estado constante pode ser keepalive normal.
Mudanças acordam o worker; o snapshot mais recente substitui estados intermediários.
`ControlChannel` também agrupa o último estado/eixo, limita filas e neutraliza
controles após 350 ms sem atualização. O teste novo verifica keepalive e soltura
mais recente sem reprodução dos estados intermediários; não houve alteração
especulativa no controle nem atribuição da falha ao PS5.

Sem bancada/autorização, continuam pendentes: iniciar em iPhone/Safari e Android
por Wi-Fi/5G, medir bitrate real/IDRs em PC e correlacionar movimento/soltura com
`receive_interval`, `input_lock_wait`, `control_dispatch`, `console_send_interval`
e pausas do loop. O p50 isolado não permite localizar o mouse preso no agente,
no navegador ou no Remote Play. Não foi aberta sessão em console real.
