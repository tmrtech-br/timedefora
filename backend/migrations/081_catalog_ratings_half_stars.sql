-- MEL-0084: notas com meia estrela (1,0 a 5,0 em passos de 0,5) e moderação de avaliações.
DO $$
DECLARE
  r record;
BEGIN
  FOR r IN
    SELECT c.conname
    FROM pg_constraint c
    JOIN pg_class t ON t.oid = c.conrelid
    JOIN pg_namespace n ON n.oid = t.relnamespace
    WHERE n.nspname = 'public'
      AND t.relname = 'session_feedback'
      AND c.contype = 'c'
      AND pg_get_constraintdef(c.oid) ILIKE '%rating%'
  LOOP
    EXECUTE format('ALTER TABLE public.session_feedback DROP CONSTRAINT IF EXISTS %I', r.conname);
  END LOOP;
END $$;

ALTER TABLE public.session_feedback
  ALTER COLUMN rating TYPE numeric(2,1) USING rating::numeric(2,1);

ALTER TABLE public.session_feedback
  ADD CONSTRAINT session_feedback_rating_half_check
  CHECK (rating >= 1.0 AND rating <= 5.0 AND (rating * 2) = trunc(rating * 2));

ALTER TABLE public.session_feedback
  ADD COLUMN IF NOT EXISTS hidden_at timestamptz,
  ADD COLUMN IF NOT EXISTS hidden_by uuid REFERENCES public.users(id),
  ADD COLUMN IF NOT EXISTS hidden_reason text NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_session_feedback_session_visible
  ON public.session_feedback (session_id)
  WHERE hidden_at IS NULL;
