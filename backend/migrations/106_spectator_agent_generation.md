# Card #349 — Geração confirmada da mídia do espectador

## O que muda

A época `console_video_generation` pertence ao ACK `video-ready` do jogador e à
contabilidade das quedas. No primeiro join ela passa a 1, enquanto o runtime sem
screen guard inicia `video_generation` em 0. Usar a primeira na oferta ao agente
causava `geracao_divergente` mesmo com preparo e sessão válidos.

A migração 106 adiciona `game_sessions.agent_video_generation` (bigint nullable)
e `agent_video_observed_at` (timestamptz nullable), sem valor padrão nem backfill.
O worker confirma esses campos sob o lock da sessão, exclusivamente com status
autenticado, mídia pronta, sessão exata e observação posterior à já registrada.
Contadores menores não substituem a geração confirmada. Mudança de geração
revoga os grants e utiliza a outbox de revogação já existente; a verificação
estrita no agente permanece intacta. As duas flags de screen guard não mudam.

## Plano de aplicação e sessões ativas

**Esta migração não foi aplicada em produção.** O CI aplica o arquivo somente
nos bancos descartáveis de integração e da suíte distribuída de espectadores.

1. Revisão independente do PR e autorização expressa do owner para aplicação.
2. Publicar o backend compatível: antes da 106, a leitura via `to_jsonb(s)` detecta
   coluna ausente e conserva o contrato legado; nenhuma escrita nos campos novos
   é emitida. Sessões, ACK e espectadores que já funcionam mantêm esse contrato.
   A divergência do card ainda não é resolvida enquanto o esquema for o antigo.
3. Em janela aprovada, aplicar a 106 pelo migrator padrão. A transação tem
   `lock_timeout=2s` e `statement_timeout=10s`; se não conseguir o lock, falha sem
   aguardar indefinidamente, e o coordenador agenda outra janela. Não reiniciar
   agentes, consoles ou sessões para esta mudança.
4. Conferir as duas colunas e o trigger `spectator_agent_generation_changed`.
   Aguardar a próxima consulta autenticada do worker à sessão ativa. Confirmar
   que a geração corresponde ao runtime e que a época do jogador não mudou.

Depois da migração, NULL nega novos grants e a revalidação de grants existentes
até chegar o primeiro status válido. Pode haver interrupção breve dos espectadores
durante essa confirmação; os peers antigos continuam sujeitos à lease de dois
segundos e à comparação de geração no agente. Jogadores e ACK não mudam. Agente
sem `media_readiness_v1`/geração confirmável permanece negado; não há fallback
para a época do jogador quando a coluna existe. Reinício que reduza o contador
da mesma sessão permanece bloqueado e exige nova sessão/preparo seguro.

## Rollback

Preferir retornar o código ao commit anterior e preservar as colunas para
diagnóstico. Os campos são aditivos e ignorados pelo código antigo. Os grants
emitidos com o contador real podem ser negados pelo código antigo se diferirem
da época do jogador; o rollback não promete continuidade desses espectadores.

Rollback estrutural somente depois de retirar todos os consumidores novos,
em janela autorizada pelo owner (não executar automaticamente):

```sql
BEGIN;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '10s';
DROP TRIGGER IF EXISTS spectator_agent_generation_changed ON public.game_sessions;
DROP FUNCTION IF EXISTS public.spectator_agent_generation_changed();
ALTER TABLE public.game_sessions
    DROP COLUMN IF EXISTS agent_video_generation,
    DROP COLUMN IF EXISTS agent_video_observed_at;
-- Remover o registro da 106 em schema_migrations apenas se for reaplicá-la depois.
COMMIT;
```
