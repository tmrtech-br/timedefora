# N10: sondagem parcial de codificação e decodificação

Medição isolada em GTX 1650: processos PyAV com H.264 NVENC a 8 Mbps, decodificação H.264 por CPU, ruído sintético quase estático e alvo de dez segundos por degrau. Os limites abaixo são apenas desta sondagem; não são limites de sessões de produto nem demonstram estabilidade prolongada.

| Perfil NVENC | Maior número que completou 10 s | Primeiro degrau interrompido | Sinal registrado |
|---|---:|---:|---|
| 720p30 | 4 | 5 | NVENC 61%, limite de pressão 60% |
| 720p60 | 2 | 3 | FPS médio NVENC 20, limite mínimo da telemetria 28 |
| 1080p30 | 2 | 3 | NVENC 66%, limite de pressão 60% |
| 1080p60 | 1 | 2 | NVENC 67%, limite de pressão 60% |

Os dois primeiros sinais foram registrados como abortos pelo instrumento anterior; seus valores são reproduzidos sem reclassificar retroativamente os arquivos. Os dois últimos foram registrados como saturação. Uma amostra instantânea de FPS médio NVENC pode refletir inicialização; não prova saturação sustentada. Os CSV/JSON locais estão em `E:/LocadoraOnline/bancada/n10-escala/sondagem-v4/`, `sondagem-v5/` e `sondagem-v6/`. A sondagem não mede perda, jitter, freezes, WebRTC, navegador, rede, passthrough ou o caminho de vídeo do agente.

Para N11, manter 1080p60 condicionado a medições completas de sessões reais: um processo sintético completou dez segundos, evidência insuficiente para definir capacidade. Para N12, não selecionar automaticamente um modo com base nesta sondagem; comparar NVENC e passthrough no caminho completo antes de definir limites. A validação de PS5 real depende de execução pelo owner ou coordenador autorizado, com o roteiro completo ainda pendente.
