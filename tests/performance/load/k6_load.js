import http from 'k6/http';
import { check, sleep } from 'k6';

if (__ENV.PERF_QA_OPT_IN !== '1') {
  throw new Error('[BLOQUEADO POR SEGURANÇA] Defina PERF_QA_OPT_IN=1 para executar k6 em QA local.');
}

const PROXY_VARS = ['HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'];
for (const pv of PROXY_VARS) {
  if (__ENV[pv]) {
    throw new Error(`[BLOQUEADO POR SEGURANÇA] Proxy configurado em ${pv}; proxies são proibidos.`);
  }
}

const APP_ENV = (__ENV.APP_ENV || '').trim().toLowerCase();
if (!['development', 'test', 'qa', 'local'].includes(APP_ENV)) {
  throw new Error('[BLOQUEADO POR SEGURANÇA] APP_ENV ausente ou proibido (use development/test).');
}
if ((__ENV.PAYMENT_PROVIDER || '').trim().toLowerCase() !== 'simulated') {
  throw new Error('[BLOQUEADO POR SEGURANÇA] PAYMENT_PROVIDER deve ser explicitamente simulated.');
}
if ((__ENV.EMAIL_PROVIDER || '').trim().toLowerCase() !== 'dev') {
  throw new Error('[BLOQUEADO POR SEGURANÇA] EMAIL_PROVIDER deve ser explicitamente dev.');
}

const BASE_URL = (__ENV.PERF_BASE_URL || '').trim();
const FRONTEND_URL = (__ENV.PERF_FRONTEND_URL || __ENV.FRONTEND_URL || '').trim();
const DATABASE_URL = (__ENV.PERF_DATABASE_URL || '').trim();
const FORBIDDEN = ['timedefora.com.br', 'supabase.co', 'supabase.com', 'mercadopago.com', 'resend.com'];

function assertLocalUrl(url, label) {
  if (!url) {
    throw new Error(`[BLOQUEADO POR SEGURANÇA] URL de ${label} ausente.`);
  }
  const low = url.toLowerCase();
  if (FORBIDDEN.some((dom) => low.includes(dom))) {
    throw new Error(`[BLOQUEADO POR SEGURANÇA] Domínio proibido em ${label}.`);
  }
  if (!/^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:\d+)?(\/|$)/i.test(url)) {
    throw new Error(`[BLOQUEADO POR SEGURANÇA] ${label} não é estritamente local.`);
  }
}

assertLocalUrl(BASE_URL, 'PERF_BASE_URL');
assertLocalUrl(FRONTEND_URL, 'PERF_FRONTEND_URL');
if (!DATABASE_URL || FORBIDDEN.some((dom) => DATABASE_URL.toLowerCase().includes(dom))) {
  throw new Error('[BLOQUEADO POR SEGURANÇA] PERF_DATABASE_URL ausente ou proibido.');
}
if (!DATABASE_URL.toLowerCase().includes('test') && !DATABASE_URL.toLowerCase().includes('perf')) {
  throw new Error('[BLOQUEADO POR SEGURANÇA] PERF_DATABASE_URL deve apontar para banco test/perf.');
}

export const options = {
  maxRedirects: 0,
  stages: [
    { duration: '15s', target: 1 },
    { duration: '20s', target: 5 },
    { duration: '25s', target: 10 },
  ],
  thresholds: {
    http_req_duration: ['p(95)<500', 'p(99)<1000'],
    http_req_failed: ['rate<0.001'],
  },
};

export default function () {
  const params = { redirects: 0 };
  const resHome = http.get(`${BASE_URL}/catalog/home`, params);
  check(resHome, { 'home 200': (r) => r.status === 200 });

  const resGames = http.get(`${BASE_URL}/catalog/games`, params);
  check(resGames, { 'games 200': (r) => r.status === 200 });

  const resFilters = http.get(`${BASE_URL}/catalog/filters`, params);
  check(resFilters, { 'filters 200': (r) => r.status === 200 });

  sleep(0.3);
}
