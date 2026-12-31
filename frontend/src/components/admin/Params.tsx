'use client';
import { useMemo, useState } from 'react';
import { Alert, Field, Modal, Skeleton } from '@/components/ui';
import AdminHeader from './AdminHeader';
import PaymentAccountSection, { type PaymentAccountData } from './PaymentAccountSection';
import SpectatorSettings, { SPECTATOR_FIELDS, type SpectatorConsole } from './SpectatorSettings';
import { useAuth } from '@/lib/auth';
import { ApiError, put, safeErrorMessage } from '@/lib/api';
import { invalidateFeatures } from '@/lib/features';
import { useApi } from '@/lib/hooks';
import { useSeesMoney } from '@/lib/useSeesMoney';
import { useAction } from './common';
import { BusyButton } from '@/components/busy/Busy';

type S = { values: Record<string, unknown>; defaults: Record<string, unknown>; critical: string[]; psapp_unlinked_ps5?: number; psapp_unlinked_reservations?: number; supplier_readiness?: { ready: boolean; missing: string[] }; stripe?: { configured: boolean; test_users: number }; streamer_readiness?: { ready: boolean; used: number; limit: number; full: boolean } };
type Platform = { code: string; name: string; family: string };

/** Parâmetros liga/desliga: cada um é aplicado no servidor (a interface apenas esconde o que estiver desligado). */
const TOGGLES: { key: string; title: string; desc: string; invert?: boolean }[] = [
  { key: 'sales_paused', invert: true, title: 'Vendas de tempo (fichas)', desc: 'Desligado: ninguém consegue comprar tempo novo. Reservas já pagas continuam valendo.' },
  { key: 'queue_mode_enabled', title: 'Compra em modo fila', desc: 'Cliente entra na fila do console e joga assim que chegar a vez.' },
  { key: 'scheduled_mode_enabled', title: 'Compra com horário marcado', desc: 'Cliente escolhe dia e hora exatos para jogar.' },
  { key: 'coupons_enabled', title: 'Cupons de desconto', desc: 'Desligado: o campo de cupom some e cupons são recusados.' },
  { key: 'signup_enabled', title: 'Novos cadastros', desc: 'Desligado: cadastro por e-mail e criação de conta pelo Google ficam bloqueados. Quem já tem conta continua entrando.' },
  { key: 'google_login_enabled', title: 'Entrar com Google', desc: 'Mostra/oculta e habilita o login com Google.' },
  { key: 'keyboard_mouse_enabled', title: 'Jogar com teclado e mouse', desc: 'Desligado: só é possível jogar com controle.' },
  { key: 'controls_menu_enabled', title: 'Menu Teclado e mouse', desc: 'Exibe o menu do jogador e permite personalizar o mapeamento de teclas e mouse.' },
  { key: 'public_streams_enabled', title: 'Transmissões ao vivo (Assistir ao vivo)', desc: 'Mostra/oculta os links para Twitch/Kick nas páginas dos jogos e na home.' },
  { key: 'admin_popup_sticky', title: 'Popup de avisos do admin fica até fechar', desc: 'Avisos para admin e superadmin (incidente, e console ou jogo enviado por proprietário para aprovação). Desligado (padrão): o aviso some sozinho em 5 segundos. Ligado: fica na tela até ser fechado.' },
  { key: 'streamer_applications_enabled', title: 'Candidatura pública de streamer', desc: 'Ligado: o formulário /parceiro-streamer aceita candidaturas. Desligado (padrão): fica fechado. Só liga com TDF_CLIENT_IP_SECRET igual na API e na Vercel.' },
  { key: 'support_tickets_enabled', title: 'Abertura de chamados no suporte', desc: 'Desligado: novos chamados bloqueados; respostas em chamados abertos continuam.' },
  { key: 'card_payments_enabled', title: 'Pagamento com cartão', desc: 'Desligado (padrão): o cliente paga só com Pix (estorno sem custo). Ligado: mostra "Pagar com cartão" no checkout; estornos de cartão seguem regras e verificações adicionais.' },
  { key: 'mp_account_money_enabled', title: 'Saldo do Mercado Pago', desc: 'Desligado (padrão): o checkout pede ao Mercado Pago somente Pix. Ligado: não pede a exclusão do saldo da conta Mercado Pago. Cartões, boleto e caixa eletrônico continuam bloqueados. O Mercado Pago pode mostrar o saldo mesmo desligado, se recusar a exclusão.' },
  { key: 'payments_live', title: 'Pagamentos reais', desc: 'Ligado: o checkout cobra de verdade pelo Mercado Pago. Desligado (padrão): pagamento simulado, só para administradores. Exige superadministrador, autenticação em dois fatores, motivo e verificação das pendências de teste.' },
  { key: 'checkout_connection_consent_enabled', title: 'Termo de sessão e conexão no checkout', desc: 'Ligado: exibe no checkout as regras da sessão (conta PSN do proprietário, saves e requisitos de conexão) e registra o aceite ao pagar. Desligado (padrão): checkout sem esse termo. Exige superadministrador, versão aprovada em Avançado e dados do fornecedor preenchidos.' },
  { key: 'psapp_link_enabled', title: 'Vínculo do PlayStation App', desc: 'Ligado: PS5 só recebe reservas com o PlayStation App vinculado, e a tela de contas PSN mostra o passo a passo. Desligado (padrão): a exigência e o passo a passo ficam ocultos.' },
  { key: 'ai_incident_analysis_enabled', title: 'Análise de incidentes pela IA', desc: 'Ligado: a equipe vê "Analisar com a IA" nos incidentes. A IA só recomenda e não recebe nome, e-mail nem senhas. Precisa do Assistente de IA ativo e com chave.' },
  { key: 'ai_send_ticket_attachments_enabled', title: 'Enviar anexos de chamados para a IA', desc: 'Desligado (padrão recomendado pela LGPD): a IA analisa apenas o texto do chamado, sem enviar imagens ou comprovantes ao provedor externo.' },
  { key: 'player_video_60fps_enabled', title: 'Vídeo a 60 FPS', desc: 'Desligado (recomendado): o vídeo recodificado na placa sai a 30 FPS; o vídeo direto do console segue a taxa do próprio console. Ligado: 60 só quando sobrar capacidade; faltando vaga, quem está a 60 passa a 30. Ligue apenas depois de medir 60 FPS contínuos no PC do console.' },
  { key: 'share_button_enabled', title: 'Botão Share do controle', desc: 'Desligado (recomendado): o cliente não abre o menu de compartilhar/transmitir nem publica capturas pela conta do console.' },
];

/** Energia do console: valem junto com "Hibernar ao fim" e "Manter acordado X min" do cadastro de cada console. */
const POWER: { key: string; title: string; desc: string }[] = [
  { key: 'console_standby_enabled', title: 'Hibernar o console quando ninguém for usar', desc: 'Ao fim da sessão (e quando uma reserva não paga expira), coloca o console em repouso. Respeita o "Hibernar ao fim da sessão" de cada console.' },
  { key: 'keep_awake_for_next_enabled', title: 'Manter ligado se houver próxima reserva', desc: 'Não hiberna se outra reserva começar dentro do "Manter acordado X minutos" do console: o próximo jogador não espera o console acordar.' },
  { key: 'prewake_enabled', title: 'Preparar o console antes do início', desc: 'Após a confirmação do pagamento, acorda o console e abre o jogo alguns minutos antes da sessão (antecedência abaixo). Desligado: usa o intervalo de preparação entre jogadores.' },
];

/** Cadastro de jogos. */
const GAMES: { key: string; title: string; desc: string }[] = [
  { key: 'catalog_ratings_enabled', title: 'Média de avaliações no catálogo',
    desc: 'Ligado (padrão): exibe a média de estrelas por jogo e proprietário nos cards do catálogo e na página do jogo (5 estrelas até 10 avaliações válidas; média real a partir da 11ª). Desligado: oculta as notas no catálogo.' },
  { key: 'game_image_rights_enabled', title: 'Direitos de imagem e licença comercial dos jogos',
    desc: 'Ligado: o cadastro de jogo (equipe e proprietário) exibe "Trailer licenciado", "Direitos de imagem / observações" e o licenciamento comercial, e a venda só é liberada com a licença autorizada. Desligado (padrão): esses campos ficam ocultos e a venda não exige licença.' },
  { key: 'owner_sale_email_enabled', title: 'E-mail ao proprietário a cada venda concluída',
    desc: 'Ligado (padrão): quando o repasse de uma sessão é enviado, o proprietário recebe e-mail com o valor, os dados da sessão e a confirmação do envio para a conta cadastrada. Desligado: só o aviso no site.' },
];

/** Ajustes avançados (antes em "Configurações avançadas"), cada um com explicação e exemplo. */
type Advanced = { key: string; title: string; desc: string; example?: string; kind: 'list' | 'text' | 'line' | 'select'; optional?: boolean; options?: [string, string][]; unit?: string };
const ADVANCED: Advanced[] = [
  { key: 'reminder_minutes', kind: 'list', unit: 'min', title: 'Lembretes antes da reserva',
    desc: 'Quantos minutos antes do início o cliente recebe um aviso (e-mail e notificação) de que a reserva vai começar. Informe um ou mais valores separados por vírgula.',
    example: 'Ex.: 15,10,5,1 → avisa 15, 10, 5 e 1 minuto antes.' },
  { key: 'session_end_warnings_seconds', kind: 'list', unit: 's', title: 'Avisos de fim da sessão',
    desc: 'Quantos segundos antes de acabar o tempo o jogador vê o aviso "seu tempo está acabando" na tela de jogo. Valores separados por vírgula.',
    example: 'Ex.: 600,300,60,30 → avisa com 10 min, 5 min, 1 min e 30 s restantes.' },
  { key: 'featured_metric', kind: 'select', title: 'Critério dos jogos em destaque ("mais jogados")',
    desc: 'Como a home escolhe os jogos em destaque no período definido em "Período para calcular o mais jogado".',
    options: [['minutes_played', 'Minutos jogados'], ['sessions_sold', 'Sessões vendidas'], ['revenue', 'Receita']] },
  { key: 'support_hours_text', kind: 'text', title: 'Texto do horário de atendimento',
    desc: 'Mensagem exibida na página de Suporte para informar quando a equipe responde os chamados.',
    example: 'Ex.: Atendimento por chamado no site. Resposta das 9h às 21h.' },
  { key: 'payout_provider', kind: 'select', title: 'Envio do repasse aos proprietários',
    desc: 'Como o valor dos proprietários é pago. "Manual": a equipe faz a transferência e marca o repasse como pago em Repasses a proprietários.',
    options: [['manual', 'Manual (equipe paga e marca como pago)'], ['sandbox', 'Sandbox — Pix simulado, confirma na hora (ambiente de testes)']] },
  { key: 'owner_payout_sla_text', kind: 'text', title: 'Prazo operacional de repasse aos proprietários',
    desc: 'Texto exibido nos Termos do Proprietário e no portal informando como e em que prazo real o repasse manual é pago.',
    example: 'Ex.: em até 2 dias úteis após o encerramento da sessão, por transferência Pix manual da equipe' },
  { key: 'checkout_connection_policy_version', kind: 'line', title: 'Versão ativa dos requisitos de conexão no checkout',
    desc: 'Versão do termo de sessão e conexão exibida no checkout quando o aceite está ligado. Altere para a versão aprovada (ex.: MEL-0015-v3) sem apagar aceites antigos.',
    example: 'Ex.: MEL-0015-v3' },
  { key: 'company_legal_name', kind: 'line', title: 'Nome civil ou razão social do fornecedor',
    desc: 'Identificação legal da operadora carregada automaticamente em todos os termos e na Política de Privacidade (obrigatória antes da publicação comercial).', example: 'Ex.: Razão Social Ltda. ou Nome Civil Completo' },
  { key: 'company_document', kind: 'line', optional: true, title: 'CNPJ ou CPF do fornecedor',
    desc: 'CPF (11 dígitos) ou CNPJ (14 dígitos) da operadora. Somente o CNPJ aparece nos documentos legais; o CPF não é exibido.', example: 'Ex.: 12.345.678/0001-90' },
  { key: 'company_address', kind: 'line', optional: true, title: 'Endereço completo do fornecedor',
    desc: 'Endereço completo da operadora carregado automaticamente nos termos e na Política de Privacidade (Decreto 7.962/2013).', example: 'Ex.: Rua Exemplo, 100, Bairro, Fortaleza/CE, CEP 60000-000' },
  { key: 'support_email', kind: 'line', optional: true, title: 'E-mail monitorado do suporte',
    desc: 'Canal efetivamente monitorado exibido nos termos, cancelamento e atendimento (não use nao-responda@). Alterações refletem nos documentos vigentes sem alterar aceites antigos.', example: 'Ex.: suporte@timedefora.com.br' },
  { key: 'privacy_email', kind: 'line', optional: true, title: 'E-mail de privacidade (LGPD)',
    desc: 'Canal monitorado para solicitações de titulares na Política de Privacidade. Se vazio, usa o e-mail do suporte (não use nao-responda@).', example: 'Ex.: privacidade@timedefora.com.br' },
  { key: 'dpo_contact', kind: 'line', optional: true, title: 'Encarregado de dados (DPO)',
    desc: 'Identificação e contato do encarregado pelo tratamento de dados pessoais exibidos na Política de Privacidade.', example: 'Ex.: Nome do Encarregado — privacidade@timedefora.com.br' },
  { key: 'instagram_handle', kind: 'line', optional: true, title: 'Instagram no rodapé',
    desc: 'Perfil exibido no rodapé do site, sem o @. Deixe vazio para ocultar.', example: 'Ex.: timedeforaof' },
];
const ADVANCED_LABEL = (a: Advanced, v: unknown) => a.kind === 'list' ? (Array.isArray(v) ? v.join(',') : String(v ?? ''))
  : a.kind === 'select' ? a.options?.find(([x]) => x === v)?.[1] ?? String(v) : String(v ?? '') || '(vazio)';

const NUMBERS: { key: string; title: string; unit: string; min: number; max: number }[] = [
  { key: 'ps5_screen_limit_per_outage', title: 'Leituras de tela do PS5 por queda (aumentar eleva o gasto com IA)', unit: 'leituras', min: 1, max: 10 },
  { key: 'ps5_screen_limit_per_day', title: 'Leituras de tela do PS5 por dia UTC (aumentar eleva o gasto com IA)', unit: 'leituras', min: 1, max: 1000 },
  { key: 'prep_lead_minutes', title: 'Antecedência da preparação do console (com "Preparar antes do início" ligado)', unit: 'min', min: 1, max: 60 },
  { key: 'game_detect_max_tiles', title: 'Abrir o jogo pelo menu do console: quantos ícones (últimos jogos usados) percorrer até achar o jogo', unit: 'ícones', min: 1, max: 15 },
  { key: 'booking_rate_cents_per_minute', title: 'Preço por minuto dos consoles da plataforma (0 mantém os pacotes)', unit: 'centavos', min: 0, max: 49000 },
  { key: 'hold_minutes', title: 'Tempo para pagar a reserva', unit: 'min', min: 1, max: 60 },
  { key: 'setup_minutes', title: 'Intervalo de preparação entre jogadores', unit: 'min', min: 0, max: 30 },
  { key: 'join_bonus_seconds', title: 'Tempo extra do jogador ao entrar (clique até a imagem aparecer; reservado na agenda e na fila)', unit: 's', min: 0, max: 300 },
  { key: 'scheduled_lead_minutes', title: 'Antecedência mínima do horário marcado', unit: 'min', min: 0, max: 1440 },
  { key: 'queue_lead_minutes', title: 'Antecedência mínima no modo fila', unit: 'min', min: 0, max: 120 },
  { key: 'booking_horizon_days', title: 'Reservar com até quantos dias de antecedência', unit: 'dias', min: 1, max: 90 },
  { key: 'max_pending_holds_per_user', title: 'Reservas aguardando pagamento por cliente', unit: 'reservas', min: 1, max: 10 },
  { key: 'max_future_reservations_per_user', title: 'Reservas futuras por cliente', unit: 'reservas', min: 1, max: 50 },
  { key: 'cancel_full_refund_min_minutes_before', title: 'Reembolso integral se cancelar com antecedência de', unit: 'min', min: 0, max: 10080 },
  { key: 'no_show_tolerance_minutes', title: 'Tolerância de ausência', unit: 'min', min: 0, max: 60 },
  { key: 'featured_window_days', title: 'Período para calcular o "mais jogado"', unit: 'dias', min: 1, max: 90 },
  { key: 'console_reconnect_timeout_seconds', title: 'Prazo para reconectar ao console durante uma sessão', unit: 's', min: 15, max: 300 },
  { key: 'agent_heartbeat_timeout_seconds', title: 'Tempo sem sinal do agente para marcar console offline', unit: 's', min: 30, max: 900 },
  { key: 'player_video_max_kbps', title: 'Qualidade máxima do vídeo para o jogador (720p30: 4000 · 720p60: 6000 · internet fraca: 2500)', unit: 'kbps', min: 1000, max: 15000 },
  { key: 'streamer_confirmation_daily_limit', title: 'E-mails de confirmação de candidatura de streamer por dia (cheio: o candidato é avisado para tentar amanhã)', unit: 'e-mails', min: 1, max: 200 },
  { key: 'streamer_digest_hour', title: 'Hora do resumo diário de candidaturas de streamer por e-mail (horário de Brasília; só superadministrador altera)', unit: 'h', min: 0, max: 23 },
  { key: 'support_attachment_retention_days', title: 'Prazo para apagar anexos de suporte após fechar o chamado', unit: 'dias', min: 1, max: 365 },
  { key: 'min_download_mbps', title: 'Download mínimo para jogar', unit: 'Mbps', min: 1, max: 1000 },
  { key: 'max_rtt_ms', title: 'Latência máxima para jogar (provisório)', unit: 'ms', min: 20, max: 500 },
  { key: 'max_jitter_ms', title: 'Variação (jitter) máxima para jogar (provisório)', unit: 'ms', min: 5, max: 200 },
  { key: 'max_packet_loss_pct', title: 'Perda máxima de pacotes para jogar (provisório — fase WebRTC)', unit: '%', min: 1, max: 20 },
  { key: 'owner_share_bps', title: 'Parcela do proprietário (3000 = 30%)', unit: 'pontos-base', min: 0, max: 10000 },
];

// Card 597: escolha única no servidor; marcar um desmarca o outro.
const GATEWAYS: [string, string][] = [['mercadopago', 'Mercado Pago'], ['stripe', 'Stripe (somente teste)']];

const WEEKDAYS = ['segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado', 'domingo'];

// Card 503 (A2): sem o Financeiro a API não envia estes valores e a tela não os mostra.
const MONEY_KEYS = ['booking_rate_cents_per_minute', 'owner_share_bps'];

const FAMILY: Record<string, string> = { playstation: 'PlayStation', xbox: 'Xbox', nintendo: 'Nintendo', other: 'Outros' };

type Pending = { key: string; value: unknown; label: string };
const linkWarning = (n: number, reservations: number) => (n
  ? `${n === 1 ? '1 console PS5 publicado ainda não tem' : `${n} consoles PS5 publicados ainda não têm`} o vínculo e ${n === 1 ? 'deixa' : 'deixam'} de receber reservas novas.`
  : 'Todos os consoles PS5 publicados já têm o vínculo.')
  + ' Sessões em andamento não mudam.'
  + (reservations
    ? ` Atenção: ${reservations === 1 ? '1 reserva já feita em console sem vínculo vai falhar' : `${reservations} reservas já feitas em consoles sem vínculo vão falhar`} no horário se o vínculo não for concluído antes. Nada é cancelado agora.`
    : ' Nenhuma reserva já feita é afetada.');

function GatewayBlock({ title, active, children }: { title: string; active: boolean; children: React.ReactNode }) {
  const [open, setOpen] = useState(false);
  if (active) return <>{children}</>;
  return <div className="stack">
    <button type="button" className="btn" style={{ minHeight: 44, alignSelf: 'flex-start' }} aria-expanded={open} onClick={() => setOpen(!open)}>
      {open ? '▾' : '▸'} {title} (inativo)
    </button>
    {open && children}
  </div>;
}

type Stripe = { secret_key: boolean; webhook_secret: boolean; test_users: string[]; webhook_lookup: 'found' | 'missing' | 'unavailable'; webhook_id: string | null };

/** Card 597: só o estado da configuração; nenhum valor de chave ou segredo chega à tela. */
function StripeStatus() {
  const { data, error } = useApi<Stripe>('/admin/settings/stripe-status');
  if (error) return <Alert inline kind="error">{error.message}</Alert>;
  if (!data) return <Skeleton h={90} />;
  const rows: [string, string][] = [
    ['Chave de teste no servidor', data.secret_key ? 'Configurada' : 'Não configurada'],
    ['Segredo do webhook no servidor', data.webhook_secret ? 'Configurado' : 'Não configurado'],
    ['Webhook no Stripe', data.webhook_lookup === 'found' ? data.webhook_id! : data.webhook_lookup === 'missing' ? 'Nenhum ativo para /webhooks/stripe' : 'Não foi possível consultar'],
    ['Usuários na lista de teste', data.test_users.length ? data.test_users.join(', ') : 'Nenhum'],
  ];
  return <div className="param param-advanced" aria-label="Configuração do Stripe">
    <div><h3>Stripe (somente teste)</h3>
      {rows.map(([label, value]) => <p key={label} style={{ overflowWrap: 'anywhere' }}><span className="dim">{label}:</span> <b>{value}</b></p>)}
    </div>
  </div>;
}

export default function Params() {
  const s = useApi<S>('/admin/settings');
  const seesMoney = useSeesMoney();
  const plats = useApi<Platform[]>('/admin/platforms').data;
  const consoleList = useApi<SpectatorConsole[]>('/admin/consoles');
  const consoles = consoleList.data;
  const { me } = useAuth();
  const isSuper = !!me?.roles.includes('superadmin');
  const isAdmin = !!me?.roles.some((role) => role === 'admin' || role === 'superadmin');
  const paymentAccount = useApi<PaymentAccountData>(isAdmin ? '/admin/settings/payment-account' : null);
  const { run, msg, busy } = useAction();
  const [pending, setPending] = useState<Pending | null>(null);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [reason, setReason] = useState('');
  const [payoutDraft, setPayoutDraft] = useState<string | null>(null);
  const [payoutError, setPayoutError] = useState('');
  const [cooldownDraft, setCooldownDraft] = useState<string | null>(null);
  const [cooldownError, setCooldownError] = useState('');
  const [noticeError, setNoticeError] = useState('');
  const [nums, setNums] = useState<Record<string, string>>({});
  const [pausedReason, setPausedReason] = useState<string | null>(null);
  // Filtros e seções recolhíveis com preferência do navegador.
  const [q, setQ] = useState('');
  const [kind, setKind] = useState<'all' | 'platforms' | 'features' | 'games' | 'power' | 'rules' | 'advanced' | 'spectator'>('all');
  const [adv, setAdv] = useState<Record<string, string>>({});
  const [state, setState] = useState<'all' | 'on' | 'off'>('all');
  const [filterClosed, setFilterClosed] = useState<Record<string, boolean>>({});
  const ALL_CLOSED: Record<string, boolean> = { platforms: true, features: true, games: true, power: true, rules: true, advanced: true, spectator: true, paymentAccount: true };
  function normalizeClosed(raw: unknown): Record<string, boolean> {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return ALL_CLOSED;
    const obj = raw as Record<string, unknown>;
    // Preserva o estado parcial (ex.: "Expandir tudo" e depois recolher uma); seção ausente começa recolhida.
    return Object.fromEntries(Object.keys(ALL_CLOSED).map((id) => [id, obj[id] !== false]));
  }
  const [closed, setClosed] = useState<Record<string, boolean>>(() => {
    try { const saved = localStorage.getItem('lp_params_closed_v2'); return saved ? normalizeClosed(JSON.parse(saved)) : ALL_CLOSED; } catch { return ALL_CLOSED; }
  });
  function saveClosed(next: Record<string, boolean>) {
    setClosed(next);
    try { localStorage.setItem('lp_params_closed_v2', JSON.stringify(next)); } catch { /* armazenamento indisponível */ }
  }
  // Com filtro ativo as seções com resultado abrem sozinhas (senão o resultado ficaria escondido).
  const filtering = Boolean(q.trim()) || kind !== 'all' || state !== 'all';
  const isClosed = (id: string) => filtering ? Boolean(filterClosed[id]) : Boolean(closed[id]);
  function toggleSection(id: string) {
    if (filtering) { setFilterClosed((current) => ({ ...current, [id]: !current[id] })); return; }
    // Recolher afeta só a seção clicada; abrir mantém o acordeão (fecha as outras).
    saveClosed(closed[id] === false ? { ...closed, [id]: true } : { ...ALL_CLOSED, [id]: false });
  }
  const norm = (x: string) => x.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase();
  const textOk = (...parts: string[]) => !q.trim() || norm(parts.join(' ')).includes(norm(q.trim()));
  const stateOk = (on: boolean) => state === 'all' || (state === 'on') === on;
  const v = s.data?.values || {};
  const off = (v.disabled_platforms as string[] | undefined) || [];
  const byFamily = useMemo(() => {
    const m: Record<string, Platform[]> = {};
    (plats || []).forEach((p) => { (m[p.family] ||= []).push(p); });
    return m;
  }, [plats]);
  const consoleCount = (code: string) => (consoles || []).filter((c) => c.platform_code === code).length;

  function ask(key: string, value: unknown, label: string) {
    if ((key.startsWith('spectator_') || key === 'screen_guard_enabled' || key === 'payment_gateway' || key === 'stripe_required_to_publish' || key.startsWith('stripe_payout_') || key.startsWith('streamer_retained_') || key === 'streamer_pix_mfa_cooldown_hours' || key === 'payments_live' || key === 'checkout_connection_consent_enabled' || key === 'checkout_connection_policy_version') && !isSuper) return;
    setConfirmError(null);
    setReason('');
    setPending({ key, value, label });
  }
  function closePending() {
    if (pending?.key === 'payout_delay_days') setPayoutDraft(null);
    if (pending?.key === 'streamer_pix_mfa_cooldown_hours') setCooldownDraft(null);
    setConfirmError(null);
    setPending(null);
  }
  async function confirm() {
    if (!pending) return;
    setConfirmError(null);
    const ok = await run(async () => {
      try {
        await put(`/admin/settings/${pending.key}`, { value: pending.value, reason });
      } catch (e) {
        const message = e instanceof ApiError && e.code === 'console_busy'
          ? 'Há sessões ou preparos em andamento; tente quando terminarem.'
          : safeErrorMessage(e);
        setConfirmError(message);
        throw new Error(message);
      }
      const reloaded = await s.refresh();
      if (!reloaded || !reloaded.ok) {
        const detail = reloaded && !reloaded.ok ? safeErrorMessage(reloaded.error) : '';
        const message = detail
          ? `Alteração salva no servidor, mas não foi possível recarregar os parâmetros atualizados (${detail}). Atualize a página para ver os valores salvos.`
          : 'Alteração salva no servidor, mas não foi possível recarregar os parâmetros atualizados. Atualize a página para ver os valores salvos.';
        setConfirmError(message);
        throw new Error(message);
      }
      void invalidateFeatures();
      return true;
    }, 'Parâmetro salvo.');
    if (ok) {
      if (pending.key === 'payout_delay_days') setPayoutDraft(null);
      if (pending.key === 'streamer_pix_mfa_cooldown_hours') setCooldownDraft(null);
      setConfirmError(null);
      setPending(null);
    }
  }
  const togglePlatforms = (codes: string[], turnOn: boolean, label: string) => {
    const next = turnOn ? off.filter((c) => !codes.includes(c)) : Array.from(new Set([...off, ...codes]));
    ask('disabled_platforms', next, `${turnOn ? 'Ligar' : 'Desligar'} ${label}`);
  };

  if (!s.data) return <div className="skeleton" style={{ height: 300 }} />;
  return (
    <div className="stack">
      <AdminHeader eyebrow="Sistema" title="Parâmetros do sistema" subtitle="Ligue e desligue funções. Cada alteração vale na hora, é aplicada no servidor e fica registrada na auditoria." />
      {v.payments_real_since ? <p>Pagamentos reais desde: {String(v.payments_real_since)}</p> : null}
      {!pending && msg}
      {s.error && <Alert inline kind="error">{safeErrorMessage(s.error)}</Alert>}
      {s.data.supplier_readiness && !s.data.supplier_readiness.ready && (
        <Alert inline kind="warn">
          Identificação legal incompleta nos Parâmetros (Avançado): preencha {s.data.supplier_readiness.missing.map((key) => ADVANCED.find((a) => a.key === key)?.title ?? key).join(', ')} antes de publicar os documentos revisados.
        </Alert>
      )}


      {s.data.streamer_readiness && !s.data.streamer_readiness.ready && (
        <Alert inline kind="warn">
          Candidatura de streamer não está pronta: o site não assina o IP do visitante. Crie TDF_CLIENT_IP_SECRET com o mesmo valor na API e na Vercel antes de ligar.
        </Alert>
      )}
      {s.data.streamer_readiness?.full && (
        <Alert inline kind="warn">
          Cota de e-mails de confirmação de streamer esgotada ({s.data.streamer_readiness.used} de {s.data.streamer_readiness.limit} em 24 h): novos candidatos são avisados para tentar amanhã.
        </Alert>
      )}
      <section className="card params-filters" aria-label="Filtrar parâmetros">
        <label className="field">Pesquisar<input placeholder="Nome ou descrição" value={q} onChange={(e) => { setFilterClosed({}); setQ(e.target.value.slice(0, 60)); }} /></label>
        <label className="field">Tipo<select value={kind} onChange={(e) => { setFilterClosed({}); setKind(e.target.value as typeof kind); }}>
          <option value="all">Todos</option><option value="platforms">Plataformas e consoles</option><option value="features">Funções</option><option value="games">Jogos e proprietários</option>
          <option value="spectator">Modo Espectador</option><option value="power">Console: ligar e hibernar</option><option value="rules">Regras de agenda e limites</option><option value="advanced">Avançado</option></select></label>
        <label className="field">Situação<select value={state} onChange={(e) => { setFilterClosed({}); setState(e.target.value as typeof state); }}>
          <option value="all">Todos</option><option value="on">Ativados</option><option value="off">Desativados</option></select></label>
        <div className="params-filters-actions">
          <button type="button" className="btn sm" onClick={() => { setFilterClosed(ALL_CLOSED); saveClosed(ALL_CLOSED); }}>Recolher tudo</button>
          <button type="button" className="btn sm" onClick={() => { setFilterClosed({}); saveClosed(Object.fromEntries(Object.keys(ALL_CLOSED).map((id) => [id, false]))); }}>Expandir tudo</button>
          {filtering && <button type="button" className="btn sm" onClick={() => { setFilterClosed({}); setQ(''); setKind('all'); setState('all'); }}>Limpar filtros</button>}
        </div>
      </section>

      {(() => {
        const families = Object.entries(byFamily).filter(([fam, list]) => {
          const codes = list.map((p) => p.code);
          const famOn = codes.some((c) => !off.includes(c));
          const any = list.some((p) => textOk(p.name, p.code) && stateOk(!off.includes(p.code)));
          return (textOk(FAMILY[fam] || fam, ...list.map((p) => p.name)) && stateOk(famOn)) || any;
        });
        const toggles = TOGGLES.filter((t) => { const raw = Boolean(v[t.key]); return textOk(t.title, t.desc) && stateOk(t.invert ? !raw : raw); });
        const power = POWER.filter((t) => textOk(t.title, t.desc) && stateOk(v[t.key] !== false));
        // Regras numéricas não têm liga/desliga: aparecem só com "Situação: Todos".
        const numbers = NUMBERS.filter((n) => n.key in v && (seesMoney || !MONEY_KEYS.includes(n.key)) && state === 'all' && textOk(n.title, n.unit));
        const gameToggles = GAMES.filter((t) => textOk(t.title, t.desc) && stateOk(Boolean(v[t.key])));
        const advanced = ADVANCED.filter((a) => a.key in v && state === 'all' && textOk(a.title, a.desc, a.example ?? ''));
        const show = (k: typeof kind, count: number) => (kind === 'all' || kind === k) && count > 0;
        const head = (id: string, title: string, count: number) => (
          <button type="button" className="params-section-head" aria-expanded={!isClosed(id)} onClick={() => toggleSection(id)}>
            <h2>{title}</h2><span className="pill">{count}</span><span className="params-chevron" aria-hidden>{isClosed(id) ? '▸' : '▾'}</span>
          </button>);
        const spectatorCount = textOk('Modo Espectador', ...SPECTATOR_FIELDS.flatMap((field) => [field.title, field.desc]), ...(consoles ?? []).filter((c) => c.platform_code === 'PS5').map((c) => c.name || c.code))
          && (state === 'all' || SPECTATOR_FIELDS.some((field) => typeof v[field.key] === 'boolean' && stateOk(v[field.key] === true))) ? SPECTATOR_FIELDS.length : 0;
        const showPaymentAccount = isAdmin && kind === 'all' && state === 'all' && textOk('Pagamentos e recebimentos', 'Provedor de pagamento', 'Mercado Pago', 'Stripe', 'Pix', 'webhook', ...(isSuper ? ['Carência do Pix após ativar o MFA'] : []));
        const nothing = !showPaymentAccount && !show('spectator', spectatorCount) && !show('platforms', families.length) && !show('features', toggles.length) && !show('power', power.length) && !show('rules', numbers.length)
          && !show('games', gameToggles.length) && !show('advanced', advanced.length);
        return <div className="parameter-cards">
      {showPaymentAccount && <section className="card stack" aria-label="Pagamentos e recebimentos" style={{ minWidth: 0 }}>
        {head('paymentAccount', 'Pagamentos e recebimentos', isSuper ? 10 : 9)}
        {!isClosed('paymentAccount') && (<>
          <fieldset className="param param-advanced param-gateway" disabled={busy || !isSuper}>
            <div className="param-gateway-copy"><h3>Provedor de pagamento<span className="pill amber" style={{ marginLeft: 8 }}>crítico</span></h3>
              <p>Gateway do Pix. Ativar um desativa o outro. O Stripe só funciona em teste, para os usuários da lista de teste do servidor, com os pagamentos reais desligados.</p></div>
            <div className="param-gateway-options" role="radiogroup" aria-label="Provedor de pagamento">
              {GATEWAYS.map(([id, label]) => {
                const on = String(v.payment_gateway ?? 'mercadopago') === id;
                return (
                  <label key={id} className="param-gateway-option">
                    <input type="radio" name="payment_gateway" checked={on}
                      onChange={() => ask('payment_gateway', id, `Provedor de pagamento: ${label}`)} />
                    <span>{label}</span>
                  </label>);
              })}
            </div>
          </fieldset>
          <fieldset className={`param ${v.stripe_required_to_publish === true ? '' : 'off'}`} style={{ margin: 0, minWidth: 0 }} disabled={busy || !isSuper}>
            <div><h3>Exigir Stripe para publicar console</h3>
              <p>Em teste, exige conta Stripe ativa para usuários da lista. A chave Pix continua obrigatória. Conta restrita bloqueia novas reservas.</p></div>
            <button type="button" className="switch" role="switch" aria-checked={v.stripe_required_to_publish === true}
              aria-label={`Exigir cadastro Stripe: ${v.stripe_required_to_publish === true ? 'ligado' : 'desligado'}`}
              onClick={() => ask('stripe_required_to_publish', v.stripe_required_to_publish !== true, 'Exigir Stripe para publicar console')} />
          </fieldset>
          <fieldset className="param param-advanced" style={{ margin: 0, minWidth: 0 }} disabled={busy || !isSuper}>
            <div><h3>Prazo dos repasses<span className="pill amber" style={{ marginLeft: 8 }}>crítico</span></h3>
              <p>Vale para novas vendas após o aceite dos termos, por Pix e Stripe. Vendas anteriores mantêm seu prazo. A sessão deve ter terminado sem incidente há pelo menos 24 horas.</p></div>
            <label className="field">Dias
              <input type="number" min={1} max={30} value={payoutDraft ?? String(v.payout_delay_days ?? 7)} aria-invalid={!!payoutError}
                onChange={(e) => { setPayoutDraft(e.target.value); setPayoutError(''); }}
                onBlur={(e) => { const days = Number(e.target.value);
                  if (e.target.value === '' || !Number.isInteger(days) || days < 1 || days > 30) {
                    setPayoutError('Informe um número inteiro de 1 a 30 dias.'); setPayoutDraft(null); return;
                  }
                  if (days !== Number(v.payout_delay_days ?? 7)) ask('payout_delay_days', days, `Prazo dos repasses: ${days} dias`);
                }} />
              {payoutError && <small role="alert">{payoutError}</small>}
            </label>
          </fieldset>
          {v.payment_gateway === 'stripe' && <fieldset className="param param-advanced" style={{ margin: 0, minWidth: 0 }} disabled={busy || !isSuper}>
            <div><h3>Repasse semanal no Stripe<span className="pill amber" style={{ marginLeft: 8 }}>crítico</span></h3>
              <p>Dia e hora (horário de Brasília) em que o lote sai. Só vendas com o prazo de repasse cumprido; só o superadministrador altera.</p></div>
            <div className="param-ctrl">
              <label className="field" style={{ flex: 1, minWidth: 0 }}>Dia<select value={Number(v.stripe_payout_weekday ?? 0)}
                onChange={(e) => ask('stripe_payout_weekday', Number(e.target.value), `Dia do repasse: ${WEEKDAYS[Number(e.target.value)]}`)}>
                {WEEKDAYS.map((day, i) => <option key={day} value={i}>{day}</option>)}
              </select></label>
              <label className="field" style={{ flex: 1, minWidth: 0 }}>Hora<select value={Number(v.stripe_payout_hour ?? 10)}
                onChange={(e) => ask('stripe_payout_hour', Number(e.target.value), `Hora do repasse: ${e.target.value}h`)}>
                {Array.from({ length: 24 }, (_, h) => <option key={h} value={h}>{h}h</option>)}
              </select></label>
            </div>
          </fieldset>}
          <fieldset className="param param-advanced" style={{ margin: 0, minWidth: 0 }} disabled={busy || !isSuper}>
            <div><h3>Comissão de streamer retida por cadastro incompleto<span className="pill amber" style={{ marginLeft: 8 }}>crítico</span></h3>
              <p>Sem chave Pix (ou conta Stripe ativa) no prazo, o valor deixa de ser devido e fica com a plataforma, com avisos antes. 0 desliga (padrão). Mudar o prazo agenda nova versão dos termos (aviso com a data e aceite a partir dela); nada conta antes da mudança e do aceite. Comissões de teste só expiram com a chave ao lado ligada.</p></div>
            <div className="param-ctrl">
              <label className="field" style={{ flex: 1, minWidth: 0 }}>Dias
                <input key={String(v.streamer_retained_expiry_days)} type="number" min={0} max={3650} defaultValue={Number(v.streamer_retained_expiry_days ?? 0)}
                  onBlur={(e) => { const days = Number(e.target.value); if (e.target.value !== '' && Number.isInteger(days) && days !== Number(v.streamer_retained_expiry_days ?? 0)) ask('streamer_retained_expiry_days', days, `Prazo da comissão retida: ${days} dias`); }} />
              </label>
              <button type="button" className="switch" role="switch" aria-checked={v.streamer_retained_expiry_test === true}
                aria-label={`Expirar também comissões de teste: ${v.streamer_retained_expiry_test === true ? 'ligado' : 'desligado'}`}
                onClick={() => ask('streamer_retained_expiry_test', v.streamer_retained_expiry_test !== true, 'Expirar também comissões de teste')} />
            </div>
          </fieldset>
          <fieldset className="param param-advanced" style={{ margin: 0, minWidth: 0 }} disabled={busy || !isSuper}>
            <div><h3>Aviso antes de novos Termos do Streamer<span className="pill amber" style={{ marginLeft: 8 }}>crítico</span></h3>
              <p>Dias entre a publicação de uma versão nova e o início da vigência (30 a 90; padrão 30, o mínimo prometido nos termos). Vale para as próximas publicações; o que já está agendado não muda.</p></div>
            <div className="param-ctrl">
              <label className="field" style={{ flex: 1, minWidth: 0 }}>Dias
                <input key={String(v.streamer_terms_notice_days)} type="number" min={30} max={90} aria-label="Aviso antes de novos Termos do Streamer (dias)" aria-invalid={!!noticeError} defaultValue={Number(v.streamer_terms_notice_days ?? 30)}
                  onChange={() => setNoticeError('')}
                  onBlur={(e) => { const days = Number(e.target.value); const saved = Number(v.streamer_terms_notice_days ?? 30);
                    if (!Number.isInteger(days) || days < 30 || days > 90) { setNoticeError('Informe de 30 a 90 dias.'); e.target.value = String(saved); return; }
                    if (days !== saved) ask('streamer_terms_notice_days', days, `Aviso dos Termos do Streamer: ${days} dias`);
                  }} />
                {noticeError && <small role="alert">{noticeError}</small>}
              </label>
            </div>
          </fieldset>
          {isSuper && <fieldset className="param param-advanced" style={{ margin: 0, minWidth: 0 }} disabled={busy}>
            <div><h3>Carência do Pix após ativar o MFA<span className="pill amber" style={{ marginLeft: 8 }}>crítico</span></h3>
              <p>Quanto tempo o streamer espera para alterar o Pix depois de ativar o MFA (1 a 720 horas; padrão 24). Reduzir a carência enfraquece a proteção do Pix contra contas invadidas.</p></div>
            <div className="param-ctrl">
              <label className="field" style={{ flex: 1, minWidth: 0 }}>Horas
                <input type="number" min={1} max={720} aria-label="Carência do Pix após ativar o MFA (horas)" value={cooldownDraft ?? String(v.streamer_pix_mfa_cooldown_hours ?? 24)} aria-invalid={!!cooldownError}
                  onChange={(e) => { setCooldownDraft(e.target.value); setCooldownError(''); }}
                  onBlur={(e) => { const hours = Number(e.target.value);
                    if (e.target.value === '' || !Number.isInteger(hours) || hours < 1 || hours > 720) {
                      setCooldownError('Informe um número inteiro de 1 a 720 horas.'); setCooldownDraft(null); return;
                    }
                    if (hours !== Number(v.streamer_pix_mfa_cooldown_hours ?? 24)) ask('streamer_pix_mfa_cooldown_hours', hours, `Carência do Pix após ativar o MFA: ${hours} ${hours === 1 ? 'hora' : 'horas'}`);
                  }} />
                {cooldownError && <small role="alert">{cooldownError}</small>}
              </label>
            </div>
          </fieldset>}
          {/* Card 597: o provedor em uso fica aberto; o outro, recolhido. */}
          <GatewayBlock title="Mercado Pago" active={v.payment_gateway !== 'stripe'}>
            <PaymentAccountSection
              data={paymentAccount.data}
              error={paymentAccount.error}
              me={me}
              onRefresh={paymentAccount.refresh}
            />
          </GatewayBlock>
          <GatewayBlock title="Stripe (teste)" active={v.payment_gateway === 'stripe'}>
            <StripeStatus />
          </GatewayBlock>
        </>)}
      </section>}

          {nothing && <section className="card"><p className="muted" style={{ margin: 0 }}>Nenhum parâmetro encontrado com esses filtros.</p></section>}

          {show('platforms', families.length) && <section className="card stack">{head('platforms', 'Plataformas e consoles', families.length)}
            {!isClosed('platforms') && <>
              <p className="small muted" style={{ margin: 0 }}>Desligar uma plataforma tira da venda todos os consoles dela e esconde do catálogo os jogos que só existem nela. Reservas já pagas continuam valendo.</p>
              <div className="params params-platforms">
                {families.map(([fam, list]) => {
                  const codes = list.map((p) => p.code);
                  const famOn = codes.some((c) => !off.includes(c));
                  return (
                    <div key={fam} className="param-group">
                      <div className={`param ${famOn ? '' : 'off'}`}>
                        <div><h3>{FAMILY[fam] || fam} (todas)</h3><p>{list.map((p) => p.name).join(', ')}</p></div>
                        <button className="switch" role="switch" aria-checked={famOn} aria-label={`${FAMILY[fam] || fam}: ${famOn ? 'ligado' : 'desligado'}`} disabled={busy}
                          onClick={() => togglePlatforms(codes, !famOn, `todas as plataformas ${FAMILY[fam] || fam}`)} />
                      </div>
                      {list.length > 1 && list.filter((p) => stateOk(!off.includes(p.code))).map((p) => {
                        const on = !off.includes(p.code);
                        return (
                          <div key={p.code} className={`param sub ${on ? '' : 'off'}`}>
                            <div><h3>{p.name}</h3><p>{consoleCount(p.code)} console(s) cadastrado(s)</p></div>
                            <button className="switch" role="switch" aria-checked={on} aria-label={`${p.name}: ${on ? 'ligado' : 'desligado'}`} disabled={busy}
                              onClick={() => togglePlatforms([p.code], !on, p.name)} />
                          </div>);
                      })}
                    </div>);
                })}
              </div>
            </>}
          </section>}

          {show('features', toggles.length) && <section className="card stack">{head('features', 'Funções', toggles.length)}
            {!isClosed('features') && <div className="params">
              {toggles.map((t) => {
                const raw = Boolean(v[t.key]);
                const on = t.invert ? !raw : raw;
                return (
                  <div key={t.key} className={`param ${on ? '' : 'off'}`}>
                    <div><h3>{t.title}{s.data!.critical.includes(t.key) && <span className="pill amber" style={{ marginLeft: 8 }}>crítico</span>}</h3><p>{t.desc}</p>
                      {t.key === 'sales_paused' && raw && <p style={{ marginTop: 4 }}>Mensagem aos clientes: <i>{String(v.sales_paused_reason || '(sem mensagem)')}</i>
                        <button className="btn sm" style={{ marginLeft: 8 }} onClick={() => setPausedReason(String(v.sales_paused_reason || ''))}>Editar</button></p>}</div>
                    <button className="switch" role="switch" aria-checked={on} aria-label={`${t.title}: ${on ? 'ligado' : 'desligado'}`} disabled={busy || ((t.key === 'payments_live' || t.key === 'checkout_connection_consent_enabled') && !isSuper)}
                      onClick={() => ask(t.key, t.invert ? on : !on, `${on ? 'Desligar' : 'Ligar'}: ${t.title}`
                        + (t.key === 'psapp_link_enabled' && !on ? `. ${linkWarning(s.data!.psapp_unlinked_ps5 ?? 0, s.data!.psapp_unlinked_reservations ?? 0)}` : ''))} />
                  </div>);
              })}
            </div>}
          </section>}

          {show('spectator', spectatorCount) && <section className="card stack">{head('spectator', 'Modo Espectador', spectatorCount)}
            {!isClosed('spectator') && <SpectatorSettings values={v} consoles={consoles} error={consoleList.error?.message} editable={isSuper} busy={busy} ask={ask} />}
          </section>}

          {show('games', gameToggles.length) && <section className="card stack">{head('games', 'Jogos e proprietários', gameToggles.length)}
            {!isClosed('games') && <div className="params">
              {gameToggles.map((t) => {
                const on = Boolean(v[t.key]);
                return (
                  <div key={t.key} className={`param ${on ? '' : 'off'}`}>
                    <div><h3>{t.title}</h3><p>{t.desc}</p></div>
                    <button className="switch" role="switch" aria-checked={on} aria-label={`${t.title}: ${on ? 'ligado' : 'desligado'}`} disabled={busy}
                      onClick={() => ask(t.key, !on, `${on ? 'Desligar' : 'Ligar'}: ${t.title}`)} />
                  </div>);
              })}
            </div>}
          </section>}

          {show('power', power.length) && <section className="card stack">{head('power', 'Console: ligar e hibernar', power.length)}
            {!isClosed('power') && <div className="params">
              {power.map((t) => {
                const on = v[t.key] !== false;
                return (
                  <div key={t.key} className={`param ${on ? '' : 'off'}`}>
                    <div><h3>{t.title}</h3><p>{t.desc}</p></div>
                    <button className="switch" role="switch" aria-checked={on} aria-label={`${t.title}: ${on ? 'ligado' : 'desligado'}`} disabled={busy}
                      onClick={() => ask(t.key, !on, `${on ? 'Desligar' : 'Ligar'}: ${t.title}`)} />
                  </div>);
              })}
            </div>}
          </section>}

          {show('rules', numbers.length) && <section className="card stack parameter-rules">{head('rules', 'Regras de agenda e limites', numbers.length)}
            {!isClosed('rules') && <div className="params">
              {numbers.map((n) => {
                const cur = String(v[n.key]);
                const val = nums[n.key] ?? cur;
                const num = Number(val);
                const invalid = val.trim() === '' || !Number.isInteger(num) || num < n.min || num > n.max;
                return (
                  <div key={n.key} className="param">
                    <div><h3>{n.title}{s.data!.critical.includes(n.key) && <span className="pill amber" style={{ marginLeft: 8 }}>crítico</span>}</h3><p>Atual: {cur} {n.unit} · padrão {String(s.data!.defaults[n.key])} · de {n.min} a {n.max}</p></div>
                    <div className="param-ctrl">
                      <input className="btn sm" type="number" min={n.min} max={n.max} value={val} aria-label={n.title} aria-invalid={invalid || undefined}
                        onChange={(e) => setNums({ ...nums, [n.key]: e.target.value })} />
                      <span className="small dim">{n.unit}</span>
                      <button className="btn sm" disabled={busy || invalid || val === cur} onClick={() => ask(n.key, num, `${n.title}: ${cur} → ${num} ${n.unit}`)}>Salvar</button>
                    </div>
                  </div>);
              })}
            </div>}
          </section>}
          {show('advanced', advanced.length) && <section className="card stack">{head('advanced', 'Avançado', advanced.length)}
            {!isClosed('advanced') && <div className="params">
              {advanced.map((a) => {
                const cur = a.kind === 'list' ? (v[a.key] as unknown[] | undefined ?? []).join(',') : String(v[a.key] ?? '');
                const val = adv[a.key] ?? cur;
                const list = val.split(',').map((x) => x.trim()).filter(Boolean);
                const invalid = a.kind === 'list' ? !list.length || list.some((x) => !/^\d+$/.test(x))
                  : a.kind === 'text' || a.kind === 'line' ? !a.optional && !val.trim() : !a.options?.some(([x]) => x === val);
                const value = a.kind === 'list' ? list.map(Number) : val.trim();
                return (
                  <div key={a.key} className="param param-advanced">
                    <div><h3>{a.title}</h3><p>{a.desc}</p>
                      {a.example && <span className="param-example">{a.example}</span>}
                      <p className="small dim" style={{ marginTop: 4 }}>Atual: {ADVANCED_LABEL(a, v[a.key])}{a.unit && a.kind === 'list' ? ` ${a.unit}` : ''} · padrão {ADVANCED_LABEL(a, s.data!.defaults[a.key])}</p></div>
                    <div className="param-ctrl">
                      {a.kind === 'select' ? <select aria-label={a.title} value={val} onChange={(e) => setAdv({ ...adv, [a.key]: e.target.value })}>
                        {a.options!.map(([x, label]) => <option key={x} value={x}>{label}</option>)}</select>
                        : a.kind === 'line' ? <input aria-label={a.title} maxLength={200} value={val} onChange={(e) => setAdv({ ...adv, [a.key]: e.target.value })} />
                        : a.kind === 'text' ? <textarea aria-label={a.title} maxLength={300} value={val} onChange={(e) => setAdv({ ...adv, [a.key]: e.target.value })} />
                        : <input aria-label={a.title} inputMode="numeric" maxLength={60} value={val} aria-invalid={invalid || undefined}
                          onChange={(e) => setAdv({ ...adv, [a.key]: e.target.value.replace(/[^\d,\s]/g, '') })} />}
                      <button className="btn sm" disabled={busy || invalid || val === cur || (a.key === 'checkout_connection_policy_version' && !isSuper)} onClick={() => ask(a.key, value, `${a.title}: ${ADVANCED_LABEL(a, v[a.key])} → ${ADVANCED_LABEL(a, value)}`)}>Salvar</button>
                    </div>
                  </div>);
              })}
            </div>}
          </section>}
        </div>;
      })()}

      {pausedReason !== null && (
        <Modal title="Mensagem de vendas pausadas" onClose={() => setPausedReason(null)}>
          <div className="stack">
            <Field label="Mensagem exibida aos clientes" hint="Ex.: Voltamos às 18h."><input maxLength={200} value={pausedReason} onChange={(e) => setPausedReason(e.target.value)} /></Field>
            <div className="row"><button className="btn primary" disabled={busy} onClick={() => { const val = pausedReason; setPausedReason(null); ask('sales_paused_reason', val, 'Alterar a mensagem de vendas pausadas'); }}>Continuar</button>
              <button className="btn" onClick={() => setPausedReason(null)}>Voltar</button></div>
          </div>
        </Modal>)}

      {pending && (
        <Modal title="Confirmar alteração" onClose={closePending}>
          <div className="stack">
            {confirmError ? <Alert inline kind="error">{confirmError}</Alert> : msg}
            <Alert inline kind="warn">{pending.label}</Alert>
            <Field label="Motivo (registrado na auditoria)" hint={['payments_live', 'payout_delay_days'].includes(pending.key) ? 'Obrigatório: pelo menos 5 caracteres.' : 'Opcional, mas recomendado.'}><input maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
            <div className="row"><BusyButton className="btn primary" busy={busy} busyLabel="Salvando…" disabled={busy} onClick={confirm}>Confirmar</BusyButton><button className="btn" onClick={closePending}>Cancelar</button></div>
          </div>
        </Modal>)}
    </div>
  );
}
