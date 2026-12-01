-- M-003: consentimento e requisitos de conexão (aditiva e idempotente; preserva aceites anteriores e política vigente).
ALTER TABLE policy_acceptances
  ADD COLUMN IF NOT EXISTS connection_test_result jsonb;

WITH target AS (
  SELECT
    id AS old_id,
    title,
    CASE WHEN version = '1.0' THEN '1.1' ELSE version || '-conexao' END AS new_version,
    rtrim(
      replace(
        body,
        'Falhas da sua própria internet, navegador ou equipamento não geram reembolso; use o teste de conexão da sala de espera antes de começar.',
        'Quando ficar comprovado que a falha decorreu exclusivamente da internet, do navegador ou do equipamento do próprio jogador, não há reembolso pelo período afetado. O resultado de teste de conexão, sozinho, não comprova essa causa nem autoriza negar o pedido. Sem comprovação, ou havendo dúvida, o pedido passa por análise humana. Nada nesta cláusula limita os direitos previstos no Código de Defesa do Consumidor, inclusive o direito de arrependimento.'
      )
    ) || E'\n\n## 9. Requisitos de conexão\nRecomenda-se internet estável com velocidade mínima de download de {min_download_mbps}. Abaixo disso podem ocorrer travamentos ou perda de qualidade. O pagamento não é bloqueado por causa da conexão.' AS new_body
  FROM policy_documents
  WHERE kind = 'cancellation'
    AND is_current = true
    AND body NOT LIKE '%## 9. Requisitos de conexão%'
    AND version NOT LIKE '%-conexao'
    AND NOT EXISTS (
      SELECT 1
      FROM policy_documents existing
      WHERE existing.kind = 'cancellation'
        AND existing.version = CASE WHEN policy_documents.version = '1.0' THEN '1.1' ELSE policy_documents.version || '-conexao' END
    )
  LIMIT 1
),
superseded AS (
  UPDATE policy_documents
  SET is_current = false
  FROM target
  WHERE policy_documents.id = target.old_id
  RETURNING policy_documents.id
)
INSERT INTO policy_documents (kind, version, title, body, is_current, published_at, requires_legal_review)
SELECT
  'cancellation',
  target.new_version,
  target.title,
  target.new_body,
  true,
  now(),
  true
FROM target
JOIN superseded ON true
ON CONFLICT (kind, version) DO NOTHING;
