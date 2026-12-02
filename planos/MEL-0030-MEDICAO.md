# MEL-0030 — Roteiro de medição de desempenho (antes e depois)

> **Estado:** **medição NÃO foi feita** nesta tarefa (ambiente sem console físico e sem execução de comandos). Este roteiro serve para o dono rodar no PC real antes e depois da mudança.

## Meta (referência: `planos/PROPOSTA_JANELAS_AGENTE.md`, seção 5)
- **CPU média do `python.exe`:** acréscimo <= 1%
- **RAM (`WorkingSet`) do `python.exe`:** acréscimo <= 20 MB
- **FPS entregue ao navegador (`hub.fps`):** manter ~30 fps sem quedas em 720p@30fps
- **Tempo até pronto:** sem piora até `heartbeat OK` e até `job.state == 'ok'`

## Cenários de teste (mesmo PC, mesma rede e mesmo console)
1. **Ocioso (5 min):** agente aberto sem reservas ativas.
2. **Preparação:** acordar/conectar e abrir o jogo até `job.state == 'ok'`.
3. **Sessão WebRTC (720p@30fps, 5 min):** jogador conectado recebendo vídeo e áudio.

## Como coletar

### 1. CPU e RAM do `python.exe`
Em um PowerShell separado, coletar a cada 5 s durante cada cenário:
```powershell
Get-Process python | Select-Object Id, CPU, @{Name='RAM_MB';Expression={[math]::Round($_.WorkingSet64/1MB,1)}}
```
Ou usar o Gerenciador de Tarefas → aba **Detalhes** (`python.exe`).

### 2. FPS entregue ao navegador
O endpoint local do agente (`POST /v1/consoles/{console_id}/metrics`, em `agent/consoleagent/server.py`) retorna `metrics.fps` lido de `hub.fps(console_id)`. Anotar a média e o mínimo durante os 5 min de sessão WebRTC.

### 3. Tempo até pronto
- **Até online:** segundos entre abrir `iniciar-agente.cmd` (ou `Iniciar-Tudo.ps1`) e aparecer `"Conectado ao LocaPlay. Tudo pronto para receber reservas."` na tela.
- **Até console pronto:** segundos entre o início da preparação e a conclusão (`job.state == 'ok'`).

## Tabela para preenchimento

| Cenário / Métrica | Antes (main) | Depois (MEL-0030) | Diferença | Meta |
|---|---|---|---|---|
| Ocioso — CPU média `python.exe` (%) | _não medido_ | _não medido_ | — | <= +1% |
| Ocioso — RAM `python.exe` (MB) | _não medido_ | _não medido_ | — | <= +20 MB |
| Preparação — Tempo até `heartbeat OK` (s) | _não medido_ | _não medido_ | — | sem piora |
| Preparação — Tempo até `job.state == 'ok'` (s) | _não medido_ | _não medido_ | — | sem piora |
| Sessão WebRTC — CPU média `python.exe` (%) | _não medido_ | _não medido_ | — | <= +1% |
| Sessão WebRTC — RAM `python.exe` (MB) | _não medido_ | _não medido_ | — | <= +20 MB |
| Sessão WebRTC — FPS médio (`hub.fps`) | _não medido_ | _não medido_ | — | ~30 fps |
