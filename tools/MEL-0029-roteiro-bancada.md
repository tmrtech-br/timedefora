# MEL-0029 — roteiro da bancada (fase 2)

Objetivo: medir quanto CPU/rede o agente usa com 1 PS5 + 1 PS4 simultâneos e projetar quantos consoles cabem por PC. O resultado PS5+PS4 **não homologa** "2 PS5".

## Antes de começar

1. Sem sessão ativa nem reserva (`game_sessions.ended_at is null`).
2. Em `agent/config.json` (backup antes), habilitar `"performance_diagnostics_enabled": true`, `"video_diagnostics_enabled": true` e `"perf_summary_enabled": true`: o resumo é necessário para os CSVs e para `tools/analisar_bancada.py`. Um `config.json` existente com `"perf_summary_enabled": true` explícito continua ligado. Reiniciar o agente somente pelo responsável e sem sessão ativa.
3. Descobrir o PID **real** do agente (o venv cria um launcher; o filho é quem escuta a porta):
   `(Get-NetTCPConnection -LocalPort 8765 -State Listen).OwningProcess`
4. Fechar programas desnecessários (exceto AnyDesk). Pasta dos CSVs do host: `E:\LocadoraOnline\bancada\<data>\`. CSVs do agente: `agent\diagnostics\perf-*.csv`.

## Iniciar a medição do host (um por cenário)

```powershell
powershell -File tools\bancada_pc.ps1 -DuracaoSegundos 600 -IntervaloSegundos 5 `
  -Saida E:\LocadoraOnline\bancada\<data>\<CENARIO>.csv -Cenario <CENARIO> -AgentProcessId <PID>
```

Se o agente reiniciar, o PID muda: refazer o passo 3.

## Cenários

| Cenário | O que fazer | Duração |
|---|---|---|
| A-ocioso | Agente ligado, sem sessão | 10 min |
| B1-lan | 1 PS5 + 1 PS4 jogando ao mesmo tempo, mesma rede | 10 min |
| B2-wan | Igual ao B1, consoles em hotspots de iPhone separados | 10 min |
| C-latencia | 1 console, filmar tela + controle para medir atraso fim a fim | 3 repetições |
| A/B-overhead | B1 com a chave desligada e ligada (mesmo jogo/cena) | 10 min cada |

Em cada sessão: iniciar o bench, abrir a sessão no navegador, jogar com movimento constante, encerrar a sessão ao fim do bench.

## Analisar

```powershell
python tools\analisar_bancada.py --host E:\LocadoraOnline\bancada\<data>\B1-lan.csv `
  --perf agent\diagnostics\perf-*.csv --inicio 60 --fim 10
```

Critérios candidatos aprovados: CPU média ≤ 75 % e p95 ≤ 90 %; ≥ 28 FPS em 95 % das janelas de 1 s; atraso interno de controle p95 ≤ 10 ms; overhead da medição ≤ +2 pp (A/B).

## Depois dos testes

Desligar `performance_diagnostics_enabled` e `video_diagnostics_enabled`, reiniciar o agente (sem sessão ativa) e apagar/arquivar `agent\diagnostics\`.
