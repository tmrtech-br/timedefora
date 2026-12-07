# MEL-0062 — registro temporário do analógico

Compara eixos aceitos em `ControlChannel.submit` com inteiros extraídos do offset
absoluto 29 em `FeedbackPacket.bytes`, antes da cifra. TX só é registrado em
`Protocol._sendto`, com metadados daquela operação. Não grava pacotes, botões,
identificadores, endereços, chaves, GMAC ou posição criptográfica. Sem upload.

## Ligar e coletar

Desligado por padrão. No ambiente **local do processo do agente**, antes da
próxima conexão WebRTC:

```powershell
$env:CONTROL_TRACE_ENABLED = 'true'
$env:CONTROL_TRACE_DIR = 'E:/coleta-local/analogico'
```

Só `true` habilita, sem distinguir maiúsculas. Não é configuração do navegador.
Não habilitar DEBUG global. Este card não autoriza reiniciar agente/API nem
testar console físico; a coleta real segue o procedimento autorizado pelo operador.

Cada conexão WebRTC com controle cria buffers próprios, ligados ao stream Remote
Play concreto (direto ou PSN). Chiaki sem esse stream não coleta. A janela começa
na criação e aceita registros por **menos de 120 s**. Depois, ignora novos registros.
Expiração não altera a sessão nem agenda timers: os dados aguardam o encerramento.

Fechar a sessão/canal WebRTC normalmente para exportar. Fechar o stream Remote
Play também interrompe a coleta. A exportação roda em thread no encerramento do
canal, fora dos hooks. Não há I/O nem espera nos hooks de entrada, pack e transporte.
Arquivo local `control-<nome aleatório>.bin`, sem ID de sessão no nome. Destino
padrão: `agent/output/control-traces/`, ignorado pelo Git. Não há retenção automática:
recolher e apagar os arquivos após análise. Encerramento abrupto perde o buffer.

Falha de escrita não interrompe o fechamento funcional:
`ControlChannel.trace_export_error` fica verdadeiro e o buffer permanece nessa
instância para nova tentativa de `control_trace.export(diretorio)`, em contexto
local fora dos hooks. Não há log de dados.

## Desligar

```powershell
$env:CONTROL_TRACE_ENABLED = 'false'
```

Vale para conexões futuras no processo que receber esse ambiente. Fechar o canal
WebRTC normalmente termina e exporta a coleta atual. Em inspeção local autorizada,
`control.control_trace.close()` interrompe registros imediatamente;
`await control.stop()` fecha o canal e exporta. Coleta fechada não reabre.
Metadados pendentes antigos continuam ligados à coleta fechada e não entram na nova.

## Formato e leitura offline

Registros de **36 bytes**, big endian, `struct.Struct("!QBQHffffB")`:

| Campo | Tipo | Significado |
| --- | --- | --- |
| t_ns | uint64 | Relógio monotônico local em nanossegundos |
| stage | uint8 | 1 RX aceito; 2 tentativa TX; 3 retorno normal; 4 exceção do transporte |
| seq_browser | uint64 | Sequência original RX, quando válida |
| seq_feedback | uint16 | Sequência do header TX, quando válida |
| left_x, left_y, right_x, right_y | 4 float32 | RX normalizado; TX em contagens int16 exatas |
| validade | uint8 | Bits 0–3: eixos presentes; bit 4: seq_browser; bit 5: seq_feedback |

Comando legado marca apenas seu eixo; zeros nos outros campos não significam
que receberam zero. RX sem sequência mantém bit 4 desligado. Botões, mensagens
inválidas e sequências rejeitadas não geram registro.

Os buffers RX e TX são separados e pré-alocados, dividindo **8 MiB**. Saturação
descarta o registro novo e conta perdas por produtor. Aquisição de trava própria
da telemetria é **sem espera**; contenção também descarta e conta. Não muda as
travas funcionais. O teto do arquivo inclui dois registros de estatística:
stage 9 (RX) e 10 (TX), perdas em `seq_browser`, `t_ns=0` e demais campos zero.
Expiração/encerramento não contam como saturação. Não há formatação nos hooks.

O arquivo agrupa RX e TX. Ordenar por tempo, excluindo estatísticas.
Leitura offline com Python padrão, sem importar o agente:

```python
from pathlib import Path
from struct import Struct

record = Struct("!QBQHffffB")
rows = list(record.iter_unpack(Path("control-arquivo.bin").read_bytes()))
print("perdas RX/TX:", [(r[1], r[2]) for r in rows if r[1] in (9, 10)])
for row in sorted((r for r in rows if r[1] < 9), key=lambda r: r[0]):
    print(*row)
```

Comparar transições zero→máximo, máximo→zero e reenvios. RX ±1 corresponde a
TX ±32767; intermediários seguem a conversão existente com truncamento.
Float32 pode arredondar RX. TX **não recebe a última sequência do navegador**:
origem desconhecida, bit 4 desligado. A comparação temporal pode ser ambígua com
mistura de eixos ou substituição de estados na fila.

Stage 2 prova tentativa local; stage 3 prova retorno da API, sem comprovar entrega
ou aceitação pelo console. Falha anterior à chamada do transporte não gera TX.
Saturação pode deixar tentativa sem retorno: verificar perdas. O erro na sequência
65536 e o layout PS5 permanecem. Não altera timers, neutralização, bloqueios,
buffer de vídeo, reserva criptográfica ou regras de controle.

A coleta ligada acrescenta custo de relógio, cópia e aquisição sem espera.
Medição offline em 04/12/2026, Windows/Python 3.13, 20.000 chamadas por hook,
sem transporte/rede e sem perdas: mediana/p95/p99 em microssegundos de RX
1,8/3,0/3,8 e TX 1,1/1,9/2,4; chamada vazia 0,2/0,2/0,3. São custos isolados
dependentes da máquina; não medem CPU, fluxo completo ou latência do console.
Saturação foi testada separadamente com buffer reduzido. Testes com relógio e
transporte fictícios validam invariantes on/off, sem provar a causa da câmera.
