'use client';
import { useEffect, useState } from 'react';
import { Alert, ErrorBox, Field, Modal, Skeleton, StatusPill, Switch } from '@/components/ui';
import AdminHeader from './AdminHeader';
import { BusyButton } from '@/components/busy/Busy';
import { need, useAction } from './common';
import { api, put } from '@/lib/api';
import { useAuth } from '@/lib/auth';
import { useApi } from '@/lib/hooks';

type Provider = 'openai' | 'anthropic' | 'codex' | 'llama';

type AiConfigDoc = {
  provider: Provider;
  model: string;
  endpoint: string;
  system_prompt: string;
  enabled: boolean;
  api_key_configured: boolean;
  retention_days: number;
  daily_message_limit: number;
  updated_at: string | null;
  updated_by: string | null;
};

const PROVIDERS: { value: Provider; label: string }[] = [
  { value: 'openai', label: 'OpenAI' },
  { value: 'anthropic', label: 'Anthropic' },
  { value: 'codex', label: 'Codex' },
  { value: 'llama', label: 'Llama (endpoint HTTPS próprio)' },
];

// Preços de referência em US$ por 1 milhão de tokens (entrada / saída), conferidos em dezembro de 2026.
const OPENAI_MODELS = [
  { id: 'gpt-6-luna', cost: 'US$ 0,10 / 0,50 · mais barato' },
  { id: 'gpt-4o-mini', cost: 'US$ 0,15 / 0,60 · econômico' },
  { id: 'gpt-5.4-nano', cost: 'US$ 0,20 / 1,25 · econômico' },
  { id: 'gpt-4.1-mini', cost: 'US$ 0,40 / 1,60 · econômico' },
  { id: 'gpt-5.4-mini', cost: 'US$ 0,75 / 4,50 · intermediário' },
  { id: 'gpt-6.1-terra', cost: 'US$ 1 / 5 · intermediário' },
  { id: 'gpt-6.2-sol', cost: 'US$ 2 / 10 · avançado' },
  { id: 'gpt-6.2-astra', cost: 'US$ 8 / 40 · mais caro' },
];
const MODELS: Record<Provider, { id: string; cost: string }[]> = {
  openai: OPENAI_MODELS,
  codex: OPENAI_MODELS,
  anthropic: [
    { id: 'claude-haiku-5-5', cost: 'US$ 0,10 / 0,50 · mais barato' },
    { id: 'claude-haiku-4-5', cost: 'US$ 1 / 5 · intermediário' },
    { id: 'claude-sonnet-5-5', cost: 'US$ 2 / 10 · avançado' },
    { id: 'claude-opus-5-5', cost: 'US$ 4 / 20 · avançado' },
    { id: 'claude-fable-5-2', cost: 'US$ 8 / 40 · mais caro' },
  ],
  llama: [],
};
const OTHER_MODEL = '__other';

export default function AiConfig() {
  const { me } = useAuth();
  const isSuper = Boolean(me?.roles.includes('superadmin'));
  const cfg = useApi<AiConfigDoc>(isSuper ? '/admin/ai/config' : null);
  const { run, msg, busy } = useAction();

  const [provider, setProvider] = useState<Provider>('openai');
  const [model, setModel] = useState('');
  const [typing, setTyping] = useState(false);
  const [endpoint, setEndpoint] = useState('');
  const [systemPrompt, setSystemPrompt] = useState('');
  const [enabled, setEnabled] = useState(false);
  const [apiKey, setApiKey] = useState('');
  const [removeApiKey, setRemoveApiKey] = useState(false);
  const [retentionDays, setRetentionDays] = useState(5);
  const [dailyLimit, setDailyLimit] = useState(30);
  const [reason, setReason] = useState('');

  useEffect(() => {
    if (!cfg.data) return;
    setProvider(cfg.data.provider);
    setModel(cfg.data.model);
    setTyping(false);
    setEndpoint(cfg.data.endpoint);
    setSystemPrompt(cfg.data.system_prompt);
    setEnabled(cfg.data.enabled);
    setRetentionDays(cfg.data.retention_days);
    setDailyLimit(cfg.data.daily_message_limit);
    setApiKey('');
    setRemoveApiKey(false);
    setReason('');
  }, [cfg.data]);

  if (!isSuper) {
    return <Alert inline kind="error">Acesso restrito a superadministradores.</Alert>;
  }

  const destinationChanged = Boolean(
    cfg.data &&
      cfg.data.api_key_configured &&
      (provider !== cfg.data.provider || endpoint.trim() !== cfg.data.endpoint),
  );

  const models = MODELS[provider];
  const listed = models.some((m) => m.id === model);
  // Modelo salvo fora da lista (ou provedor sem lista) continua editável como texto.
  const freeModel = !models.length || typing || (model !== '' && !listed);

  return (
    <div className="stack">
      <AdminHeader
        eyebrow="Sistema"
        title="Assistente de IA"
        subtitle="Configuração do provedor, modelo, prompt de sistema e chave cifrada (somente superadministrador)."
      />
      <ErrorBox error={cfg.error} onRetry={cfg.reload} />
      {msg}
      {!cfg.data && !cfg.error && <Skeleton h={260} />}
      {cfg.data && (
        <form
          className="card stack"
          noValidate
          onSubmit={(e) => {
            e.preventDefault();
            void run(async () => {
              const cleanEndpoint = endpoint.trim();
              const cleanModel = model.trim();
              if (cleanEndpoint) {
                need(
                  cleanEndpoint.toLowerCase().startsWith('https://'),
                  'O endpoint deve começar com https://.',
                );
                let parsedUrl: URL | null = null;
                try {
                  parsedUrl = new URL(cleanEndpoint);
                } catch {
                  parsedUrl = null;
                }
                need(parsedUrl !== null && parsedUrl.protocol === 'https:', 'Informe um endpoint HTTPS válido.');
                need(!parsedUrl.username && !parsedUrl.password, 'O endpoint não pode conter usuário ou senha na URL.');
                need(!parsedUrl.search && !cleanEndpoint.includes('?') && !parsedUrl.hash && !cleanEndpoint.includes('#'),
                  'O endpoint não pode conter query string ou fragmento.');
              }
              if (provider === 'llama') {
                need(cleanEndpoint.length > 0, 'O endpoint HTTPS é obrigatório para o provedor Llama.');
              }
              if (destinationChanged && !removeApiKey) {
                need(
                  apiKey.trim().length > 0,
                  'Ao trocar o provedor ou o endpoint, informe a chave de API novamente (ou remova a chave atual).',
                );
              }
              if (enabled) {
                need(cleanModel.length > 0, 'Informe o modelo antes de ativar o assistente de IA.');
                if (provider !== 'llama') {
                  const hasKey = apiKey.trim().length > 0 || (cfg.data!.api_key_configured && !removeApiKey);
                  need(hasKey, 'Informe a chave de API antes de ativar o assistente de IA.');
                }
              }

              await put('/admin/ai/config', {
                provider,
                model: cleanModel,
                endpoint: cleanEndpoint,
                system_prompt: systemPrompt,
                enabled,
                api_key: apiKey.trim() ? apiKey.trim() : null,
                remove_api_key: removeApiKey,
                retention_days: Number(retentionDays),
                daily_message_limit: Number(dailyLimit),
                reason: reason.trim(),
              });
              setApiKey('');
              setRemoveApiKey(false);
              setReason('');
              await cfg.reload();
            }, 'Configuração do assistente de IA salva.');
          }}
        >
          <div className="spread">
            <Switch
              label="Assistente de IA habilitado"
              checked={enabled}
              onChange={setEnabled}
              help="Desligado por padrão. Na Fase 1 apenas armazena a configuração com segurança."
            />
            <StatusPill
              status={cfg.data.api_key_configured ? 'configured' : 'missing'}
              tone={cfg.data.api_key_configured ? 'green' : 'amber'}
              map={{ configured: 'Chave configurada', missing: 'Chave não configurada' }}
            />
          </div>

          <div className="grid2">
            <Field label="Provedor" required>
              <select
                value={provider}
                onChange={(e) => {
                  const next = e.target.value as Provider;
                  // Modelo de um provedor não serve para outro: volta para o salvo ou fica em branco.
                  setProvider(next);
                  setModel(next === cfg.data!.provider ? cfg.data!.model : '');
                  setTyping(false);
                }}
              >
                {PROVIDERS.map((p) => (
                  <option key={p.value} value={p.value}>{p.label}</option>
                ))}
              </select>
            </Field>
            <div className="stack ai-model" style={{ gap: 8 }}>
              {models.length > 0 && (
                <Field label="Modelo" required={enabled} hint="Custo em dólar por 1 milhão de tokens: entrada / saída.">
                  <select
                    value={freeModel ? OTHER_MODEL : model}
                    onChange={(e) => {
                      const other = e.target.value === OTHER_MODEL;
                      setTyping(other);
                      setModel(other ? '' : e.target.value);
                    }}
                  >
                    <option value="">Selecione um modelo</option>
                    {models.map((m) => (
                      <option key={m.id} value={m.id}>{m.id} — {m.cost}</option>
                    ))}
                    <option value={OTHER_MODEL}>Outro (digitar o nome)</option>
                  </select>
                </Field>
              )}
              {freeModel && (
                <Field label={models.length ? 'Nome do modelo' : 'Modelo'} required={enabled} hint="Como o provedor escreve, ex.: llama3.1">
                  <input
                    type="text"
                    maxLength={120}
                    value={model}
                    onChange={(e) => setModel(e.target.value)}
                  />
                </Field>
              )}
            </div>
          </div>

          <Field
            label="Endpoint HTTPS"
            required={provider === 'llama'}
            hint={provider === 'llama' ? 'Obrigatório para Llama. Somente https://.' : 'Opcional (somente https://).'}
          >
            <input
              type="url"
              maxLength={500}
              placeholder="https://api.exemplo.com/v1"
              value={endpoint}
              onChange={(e) => setEndpoint(e.target.value)}
            />
          </Field>

          {destinationChanged && (
            <Alert inline kind="warn">
              Você alterou o provedor ou o endpoint. Por segurança, informe a chave de API novamente (ou marque a opção para remover a chave atual).
            </Alert>
          )}

          <div className="stack">
            <Field
              label="Chave de API"
              hint={
                cfg.data.api_key_configured
                  ? 'Chave atual: configurada. Deixe em branco para manter a chave salva.'
                  : 'Nenhuma chave configurada. A chave é cifrada antes de ser gravada e nunca é exibida novamente.'
              }
            >
              <input
                type="password"
                maxLength={500}
                autoComplete="new-password"
                disabled={removeApiKey}
                placeholder={cfg.data.api_key_configured ? '•••••••••••••••• (mantida se vazio)' : 'Cole a chave de API'}
                value={apiKey}
                onChange={(e) => setApiKey(e.target.value)}
              />
            </Field>
            {cfg.data.api_key_configured && (
              <Switch
                label="Remover chave de API atual"
                checked={removeApiKey}
                onChange={(checked) => {
                  setRemoveApiKey(checked);
                  if (checked) setApiKey('');
                }}
              />
            )}
          </div>

          <Field
            label="Prompt de sistema"
            hint="Instruções de comportamento e limites do assistente (máximo de 8.000 caracteres)."
          >
            <textarea
              maxLength={8000}
              style={{ minHeight: 132 }}
              value={systemPrompt}
              onChange={(e) => setSystemPrompt(e.target.value)}
            />
          </Field>

          <div className="grid2">
            <Field label="Retenção de conversas (dias)" hint="Padrão: 5 dias (usado nas próximas fases).">
              <input
                type="number"
                min={1}
                max={365}
                required
                value={retentionDays}
                onChange={(e) => setRetentionDays(Number(e.target.value))}
              />
            </Field>
            <Field label="Limite diário por usuário (mensagens)" hint="Padrão: 30 mensagens/dia (usado nas próximas fases).">
              <input
                type="number"
                min={1}
                max={1000}
                required
                value={dailyLimit}
                onChange={(e) => setDailyLimit(Number(e.target.value))}
              />
            </Field>
          </div>

          <Field label="Justificativa da alteração (auditoria)" hint="Opcional. Fica registrada no histórico de auditoria.">
            <input
              type="text"
              maxLength={500}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </Field>

          <div className="row">
            <BusyButton busy={busy} busyLabel="Salvando…" type="submit" className="btn primary" disabled={busy}>
              Salvar configuração
            </BusyButton>
          </div>
        </form>
      )}
      {cfg.data && <AiHistory />}
    </div>
  );
}

type Conv = { id: string; username: string; created_at: string; last_message_at: string; messages: number };
type Msg = { role: string; content: string; created_at: string };

function AiHistory() {
  const list = useApi<Conv[]>('/admin/support/ai-conversations');
  const [open, setOpen] = useState<Conv | null>(null);
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [error, setError] = useState<string | null>(null);
  const view = async (conv: Conv) => {
    setError(null);
    try {
      setMsgs(await api<Msg[]>(`/admin/support/ai-conversations/${conv.id}`));
      setOpen(conv);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Não foi possível abrir a conversa.');
    }
  };
  return (
    <div className="card stack">
      <h3>Conversas recentes com a IA</h3>
      <p className="small muted">Mantidas por 5 dias e apagadas automaticamente. Cada consulta fica registrada na auditoria.</p>
      <ErrorBox error={list.error} onRetry={list.reload} />
      {list.data && !list.data.length && <p className="muted">Nenhuma conversa.</p>}
      {error && <Alert inline kind="error">{error}</Alert>}
      {Boolean(list.data?.length) && (
        <ul className="ai-conversations" aria-label="Conversas recentes">
          {list.data!.map((c) => (
            <li key={c.id}>
              <button type="button" className="btn sm" aria-haspopup="dialog" onClick={() => void view(c)}>
                {c.username} · {c.messages} mensagens · {new Date(c.last_message_at).toLocaleString('pt-BR')}
              </button>
            </li>
          ))}
        </ul>
      )}
      {open && (
        <Modal title={`Conversa de ${open.username}`} allowEscape onClose={() => setOpen(null)}>
          <div className="stack">
            {msgs.map((m, i) => (
              <div key={i} className="small" style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}><b>{m.role === 'user' ? 'Usuário' : 'IA'}:</b> {m.content}</div>
            ))}
          </div>
        </Modal>
      )}
    </div>
  );
}
