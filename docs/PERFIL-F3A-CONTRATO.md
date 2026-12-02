# F3A — contrato experimental do agente

Somente protótipo para QA em simulação. Backend/API e telas não foram implementados.
`screen_guard_enabled: false` em `config.json` mantém o caminho anterior. Em `true`,
preparo, controle e mídia exigem prova; o agente não anuncia nova capacidade de produção.

Entrada de `console/prepare`: `target.expected_profile_name` (texto exato da barra),
`target.profile_version` (inteiro positivo), `target.profile_name_unique: true`
(atestação prévia da equipe, não inferida pelo OCR); `game.title_id` e
`game.title_name` ou `game.title` completos. Ausência/ambiguidade mantém fechado.
O nome esperado e a versão participam da identidade do trabalho; não reutilizar prova
de outra configuração. Roteiros livres, detecção administrativa e `force` são recusados.

Saída em `data.profile_check` do trabalho e em `stream/status`:

```json
{"status":"inconclusivo","generation":7,"at":"2026-12-02T03:00:00+00:00","profile_version":2}
```

`status`: `confirmado` (menu com nome exclusivo e abertura segura do título),
`divergente` (nome legível diferente), `inconclusivo` (demais dúvidas, inclusive
nomes repetidos/ilegíveis, aviso, jogo previamente aberto ou quadro sem frescor).
`at` é a hora UTC da decisão; `generation` é monotônica durante a vida do runtime.
Reinício do agente exige novo preparo; não há persistência da prova entre processos.
Nome observado aparece somente no evento interno `profile.observed`, nunca nesse contrato.

A futura API deve exigir `confirmado` para sessão, versão e geração atuais e descartar
respostas antigas; suporte de pareamento não equivale a suporte deste protótipo.
HTTP `input` exige `generation` inteiro no modo experimental. O canal WebRTC fica
preso à geração da negociação, tanto para controle quanto para áudio/vídeo/H.264.

Monitor: OCR a cada 1 s mais duração da leitura; sistema reconhecido interrompe na
primeira amostra, ausência do título por 3 s consecutivos também. Estado
`screen_state: interrompida`, controle neutralizado, áudio/vídeo bloqueados na origem,
incluindo pacotes codificados e retransmissões. Pacotes já enviados não são recuperáveis.
Voltar ao jogo não restaura acesso. Novo preparo explícito no menu correto, sem jogo
aberto, gera nova prova/geração e exige nova oferta WebRTC. Nenhuma aplicação é fechada.
Não há recuperação automática nem política de cobrança F4 nesta entrega.

Limites para bancada futura: recortes de nome são conservadores e específicos do PS4;
sem timestamp de vídeo recente (até 3 s), não confirma. O início deve ocorrer até 30 s
após concluir o preparo e relê o jogo antes de liberar. Chiaki sem timestamp, PS5/LAN,
OCR parcial, loading/cutscene sem título por mais de 3 s podem permanecer bloqueados.
Nome duplicado só é prevenido com atestação de exclusividade pela equipe.
Troca física que mantém jogo e controle do cliente não é observável e não é sinalizada.
Tela neutra no navegador depende da futura integração; esta parte corta a mídia.
Para retornar ao caminho anterior, encerrar a simulação e carregar a configuração com
`screen_guard_enabled: false`; não alterar o flag durante uma sessão.
