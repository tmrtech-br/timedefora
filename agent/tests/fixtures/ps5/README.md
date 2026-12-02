Recortes MEL-0051 derivados de seis capturas privadas 1280x720 em cinza.
Nenhuma captura integral deve ser adicionada ao Git.

- home_row_0..5.png: caixa PIL (0, 75, 850, 205), somente fileira de ícones
  e título público do ícone em foco. Sem foto, amigos ou painel inferior de atividade recente.
- tabs.png: caixa (45, 25, 265, 65) da primeira captura, somente Jogos/Mídia.

Os testes recompõem esses recortes em fundo vazio 1280x720. O deslocamento
é simulado: as seis fontes mostram a mesma seleção em repouso e não provam
um botão efetivamente enviado ao PS5. O OCR usa linhas públicas determinísticas
na CI Linux. Geometria e textura dos ícones são verificadas nos pixels reais.