# MEL-0130 — pendências (itens da imagem que dependem de backend/arte/decisão)

Escopo entregue: somente apresentação (admin + proprietário), componentes compartilhados em `frontend/src/components/console-edit/`.

| Item da imagem | Situação | Motivo / o que falta |
|---|---|---|
| Contadores `0/60`, `0/120`, `0/500` | Feito | Já gerados pelo `Field` a partir de `maxLength` existente |
| Contador de Modelo/Série `0/50` | Mantido `/120` | Backend aceita até 120 (`owner.py` `max_length=120`); reduzir para 50 muda contrato/dados existentes. Decidir se o limite deve cair |
| Descrição / observações | Feito (textarea) | Campo `description` já existe no backend; só mudou de input para textarea |
| Localização operacional `*` como lista ("Livres") | Mantido texto livre, sem `*` obrigatório | Backend não exige localização nem define lista de opções. Exigir/mudar para lista = regra de negócio + endpoint de opções |
| Foto real do console (PS5 com controle) | Ilustração SVG genérica | Não há asset/imagem por console. Falta arte (ou campo de imagem no console) |
| Selo "Online" | Derivado de `status` já existente | `online`/`maintenance`/`offline`/`disabled`/`unconfigured` |
| Marca verde nas etapas | Admin: mesma lógica de `consoleTabs` (`done`); proprietário: mesma lógica de etapas já existente | Etapas "Testes e diagnóstico" etc. dependem do que o backend já informa |
| "Nenhuma alteração pendente / Salvar alterações" | Feito na aba Dados do admin e no cadastro novo | No proprietário o fluxo é "Salvar e continuar" + "Salvar rascunho" (rascunho local); mantido para não alterar o fluxo |
| Botão "Salvar dados" (admin) | Renomeado "Salvar alterações" | Conforme imagem; `e2e/mel0068-registration.spec.ts` atualizado |
| Navegação por abas em desktop (proprietário) | Só o trilho lateral é exibido ≥901px | Abas viram a navegação em tablet/celular; testes e2e do proprietário passaram a usar "Etapas do cadastro" |
| Menu do proprietário nos 3 grupos | 2 grupos (Configuração/Operação) | "Gerenciamento" (publicação/exclusão) não existe como etapa no cadastro do proprietário; exclusão fica na listagem. Não expor ação exclusiva do admin |

## Testes
- `tsc --noEmit`: OK.
- Novo `e2e/mel0130-console-edit.spec.ts` (4 testes, mockados): passam.
- Falhas pré-existentes confirmadas em worktree limpo (HEAD sem alterações): `mel0068-registration` (botão "Editar" admin, seleção de plataforma), `minimum-duration`, `owner-registration-ps5`, `tests/consoleTabs.test.cjs` (stubs de import incompletos).

## Rodada 2 (revisão + decisões do owner)
- Limites 120 de Modelo/Série mantidos (decisão do owner).
- Ilustração SVG refeita (PS5 branco/preto + DualSense, arte original; não há imagem de PS5 em `frontend/public`).
- Rodapé fixo na base do modal desktop (superfície com altura própria, rolagem interna); estático em ≤900px.
- Hints restaurados (somente PS5 para novo console do proprietário; help de plataformas no admin); Plataforma somente leitura sem asterisco; Salvar/Cancelar com `aria-disabled`.
- Mobile 390/320: recuos reduzidos, sem overflow; capturas `mel0130-*-320.png`.
- `owner-validation.spec.ts:50` falha também no baseline (botão Salvar e continuar da etapa Conexão desabilitado), não relacionada.
