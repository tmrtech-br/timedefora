# N10: sondagem parcial de codificação

Sondagem de 10 segundos por degrau, com processos independentes PyAV/NVENC,
ruído sintético e alvo de 8 Mbps. Não mede o agente, WebRTC, navegador,
rede, passthrough ou sessões de PS5; não permite definir capacidade de produto.

| Perfil | Processos | Resultado | FPS mínimo | p95 máximo de encode |
|---|---:|---|---:|---:|
| 720p30 | 1 | concluído | 30,1 | 1,47 ms |
| 720p30 | 2 | concluído | 30,1 | 1,54 ms |
| 720p30 | 3 | concluído | 30,1 | 2,18 ms |
| 720p30 | 4 | concluído | 30,1 | 1,62 ms |
| 720p30 | 5 | guard interrompeu | não avaliável | não avaliável |

No quinto degrau, o guard interrompeu; a causa específica não foi registrada.
Houve uma amostra de CPU total de 80,1% no início, insuficiente para provar
qual condição causou a parada. As demais combinações não foram executadas.
Não há base para recomendar limite para N11 ou a seleção N12. Os arquivos
CSV/JSON locais estão em `E:/LocadoraOnline/bancada/n10-escala/sondagem-v3/`.

A sondagem não é o harness WebRTC solicitado: falta coletar métricas do agente
e navegador, testar passthrough, executar as demais combinações e validar com
PS5 real sob autorização apropriada. A fonte de ruído também não é uma cena
representativa de jogo. Até completar essas etapas, não interpretar os quatro
processos concluídos como quatro sessões de produto.
