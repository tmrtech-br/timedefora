# Card #361 — estado Cloud e identificação das taxas

Base: `d75542ab` (main após PR #464). Escopo restrito ao frontend.

## Causa e correção

- `NativeConnection` já separava o ramo automático do manual, mas oferecia “Usar outro console Cloud” dentro do estado automático. Esse botão abria seletor e checkbox, contradizendo a confirmação já feita pela escolha Remote Play.
- O botão agora existe somente no ramo manual. Correspondência automática continua exigindo escolha explícita e correspondência inequívoca; exibe apenas estado. Nomes diferentes mantêm seleção e checkbox; duplicados continuam indisponíveis. Nenhuma validação do backend foi alterada.
- Depois de salvar, o pai limpa opções temporárias. A consulta anterior permanecia no componente, podendo reaparecer como formulário manual. A identidade da seleção persistida agora faz parte do contexto de descoberta: quando muda, resultados antigos são descartados e prevalece o resumo salvo.
- `video-quality.ts` apresentava `configured.console_request.bitrate_kbps` como “Taxa pedida” e o teto do jogador com rótulos diferentes entre sessão ativa e inativa. Agora identifica “Pedido ao PS5 (console para o agente)” e “Limite enviado ao jogador”, com uma frase explicativa no painel. O CSS permite quebra dos rótulos longos sem mudar a estrutura visual.
- O mapa `_PS5_QUALITY_KBPS` em `agent/consoleagent/server.py:68` permanece inalterado: high = 10.000 kbps. O teto do jogador continua vindo da configuração do painel, inclusive quando vale 6.000 kbps.

## Validação

- Antes: 5 falhas reproduzidas nos testes novos, para correspondência automática com controles redundantes e identificação das duas taxas.
- Depois: `node --test tests/card350-cloud-unified.test.cjs tests/card356-cloud-new-console.test.cjs tests/card353-video-measurement.test.cjs` — 26 aprovados.
- Casos: admin/proprietário, Cloud antes/depois da escolha Remote Play, mesmo nome, nome diferente, duplicados, confirmação/payload e descarte após salvar; taxas 10.000/6.000 preservadas com/sem sessão ativa.
- `npm run lint` e `npm run build` aprovados; `npm run test:features`: 7 aprovados. Logs locais ignorados: `output/card361-*.log`.
- Nenhuma produção, migração, hardware ou serviço foi alterado. CI e revisão independente pendentes na abertura do PR.

## Proposta para decisão futura — não implementada

Recomendo não fazer o pedido ao PS5 seguir automaticamente o teto atual enviado ao jogador: os parâmetros controlam trechos distintos e a saída pode ser recodificada/adaptada. Se o owner quiser controlar a entrada pelo painel, criar em outro card um parâmetro separado “Qualidade solicitada ao PS5”, preservando inicialmente o padrão high/10.000, com opções suportadas pelo agente e testes de qualidade/carga antes de mudar defaults. Não há mudança de configuração, protocolo ou taxa neste PR.

## Reteste do owner

1. Em Conexão e transmissão, consultar e escolher um PS5 com correspondência Cloud inequívoca: somente estado automático, sem botão de outro console, seletor Cloud ou checkbox duplicado.
2. Salvar uma vez e reabrir: estado persistido sem reaparecer formulário manual antigo. Conferir também a aba de jogos.
3. Usar nomes diferentes/duplicados: manter confirmação manual necessária e impedir vínculo automático ambíguo.
4. Em Qualidade de vídeo, conferir os dois rótulos e a explicação, com valores independentes; verificar legibilidade em tela estreita e com/sem sessão ativa.

Área sensível: revisão independente e aprovação humana seguem pendentes; executor não rotula nem mescla.

## Retorno da revisão independente

A ressalva de Claude foi reproduzida em cinco testes: mudanças externas de seleção persistida, console, conta, rota e agente preservavam no pai a opção Cloud antiga com confirmação verdadeira. O efeito de contexto agora aplica também o reset Cloud pelos callbacks do pai, além de descartar os resultados locais. A troca explícita Remote Play também começa revogando o vínculo temporário anterior; apenas uma nova correspondência segura pode confirmá-lo novamente.

Cobertura adicional em admin e proprietário: confirmar manualmente um Cloud, limpar a seleção Remote Play com múltiplas opções sem correspondência e verificar opção vazia e confirmação falsa. O payload deixa de conter campos de confirmação Cloud após qualquer mudança de contexto.

Validação do retorno: 31 testes afetados aprovados; lint e build aprovados. Suíte completa `npm test`: 289 aprovados, 21 falhas herdadas dos mocks de vídeo sem `videoOverlayText`, já documentadas no #359; os respectivos componentes e testes continuam inalterados. Logs em `output/card361-review-*.log`. CI do novo head e revisão final pendentes; nenhuma etiqueta ou merge pelo executor.
