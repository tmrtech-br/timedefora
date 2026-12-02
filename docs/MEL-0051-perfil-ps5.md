# MEL-0051 — contrato de tela e perfil PS5

As seis capturas privadas de 02/12/2026 mostram a tela inicial Jogos em
1280×720. A barra superior apresenta avatar e relógio, sem nome de usuário
legível. Avatar não identifica conta; título do ícone, amigos, atividade recente
e presença PSN também não provam o perfil ativo. Nenhum desses dados deve
alimentar `observed_profile` ou confirmar preparo no PS5.

O diagnóstico de controles retorna `observed_profile = null` no PS5. Isso
não impede provar controles: são duas mudanças do nome do ícone, com retorno
ao nome original, na região específica do PS5, acompanhadas de mudança dos
contornos do título. Ícones animam nas fontes reais: a fileira participa
somente do reconhecimento da home. Movimento de relógio ou fundo não é prova.
Ausência de abas Jogos/Mídia, contorno da seleção ampliada, fileira de ícones,
título legível ou presença de aviso mantém o resultado inconclusivo.
O classificador foi calibrado para o layout Jogos observado; layouts não
comprovados, inclusive outras disposições de Mídia, devem ser inconclusivos.

## Contrato proposto para MEL-0042/F3 e monitor de tela

`screen_guard.py` e F3/F4 não são alterados neste card. Antes de habilitar
confirmação de perfil no PS5, o responsável deve fornecer capturas próprias,
autorizadas e anonimizadas das seguintes fontes candidatas:

1. Tela de seleção/troca de usuário: ler o nome da opção efetivamente
   selecionada. Uma lista de nomes visíveis não prova qual conta está ativa;
   é necessária evidência da seleção e da conclusão da troca.
2. Centro de controle, área do perfil/usuário: ler nome textual vinculado
   explicitamente ao usuário atual, caso esse estado o exponha. Não ler
   texto genérico da barra superior nem inferir conta por avatar.

Essas fontes não aparecem nas capturas fornecidas. Não há região de OCR,
sequência de navegação ou garantia de identidade validada para elas neste
card. Não abrir essas telas automaticamente apenas para testar controles.

No futuro, a leitura deve receber plataforma e estado de tela explícitos.
Sem nome legível ligado ao usuário atual, OCR indisponível, múltiplos nomes,
nome parcial, exclusividade não atestada ou estado ambíguo => **inconclusivo,
nunca confirmado**. Comparação deve manter as regras conservadoras de
`profile_verdict`: uma linha, correspondência exata normalizada e unicidade
atestada. Nome legível comprovado e diferente => divergente.

O monitor deve tratar home/seleção de usuário/centro de controle reconhecidos
como tela de sistema, mesmo quando exibem o título esperado ao fundo;
assinatura parcial permanece desconhecida e segue o prazo de proteção já
existente. Reconhecer home no diagnóstico não autoriza reutilizar essa prova
como identidade, abertura de jogo ou liberação de sessão. São necessários
testes separados de sobreposição, retorno, nome ausente e conta divergente
antes de implementar este contrato em F3/F4.

## Limites da validação deste card

Os testes usam recortes de abas e fileira sem dados pessoais e deslocamentos
simulados. O OCR nativo foi conferido nas seis fontes privadas sem exportar
seus textos. Não houve conexão, envio de botão ou validação em console físico.
O ensaio direita/esquerda na bancada permanece com Claude/dono.
