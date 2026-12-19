import { chromium, devices } from '@playwright/test';
import fs from 'node:fs';
const out = process.argv[2] || 'audit-out';
fs.mkdirSync(out, { recursive: true });
const VPS = [[360,800],[393,851],[412,915],[800,360],[915,412]];
const ROUTES = ['/','/jogos','/como-funciona','/alugue-seu-console','/suporte','/entrar','/cadastrar','/termos','/controles',
 '/minhas-filas','/sessoes','/sessoes/historico','/pagamentos','/perfil','/configuracoes','/notificacoes','/favoritos','/proprietario','/proprietario/termos',
 '/admin','/admin/consoles','/admin/contas-psn','/admin/cadastro-console','/admin/sessoes','/admin/usuarios','/admin/jogos'];
const USER = { id:'u1', full_name:'Jogadora Com Nome Completo Bem Comprido', username:'jogadora_teste', email:'jogadora.email.longo@exemplo.com.br', status:'active', avatar_url:null, email_verified:true, roles:['admin','superadmin','owner','user'], mfa_enabled:true, mfa_verified:true, has_password:true, terms_pending:false, unread_notifications:3, marketing_opt_in:false, created_at:'2026-01-01T00:00:00Z' };
const browser = await chromium.launch();
const res = [];
for (const [w,h] of VPS) {
  const ctx = await browser.newContext({ ...devices['Pixel 7'], viewport:{width:w,height:h}, screen:{width:w,height:h}, locale:'pt-BR' });
  const page = await ctx.newPage();
  await page.route('**/api/**', r => {
    const p = new URL(r.request().url()).pathname;
    if (r.request().method()!=='GET') return r.abort();
    if (p==='/api/me/session') return r.fulfill({json:{authenticated:true,user:USER}});
    if (p==='/api/features') return r.fulfill({json:{signup_enabled:true,queue_mode_enabled:true,keyboard_mouse_enabled:true,controls_menu_enabled:true,disabled_platforms:[]}});
    if (p==='/api/maintenance') return r.fulfill({json:{state:'off'}});
    if (p==='/api/health') return r.fulfill({json:{status:'ok',database:true,env:'test',payment_provider:'simulated',payments_simulated:true,email_provider:'dev',real_consoles_validated:false}});
    if (p==='/api/me/notifications') return r.fulfill({json:{items:[],unread:0}});
    return r.fulfill({json:[]});
  });
  for (const route of ROUTES) {
    try {
      await page.goto('http://127.0.0.1:3018'+route,{waitUntil:'networkidle',timeout:30000});
      await page.waitForTimeout(400);
    } catch(e) { res.push({w,h,route,err:String(e).slice(0,80)}); continue; }
    const r = await page.evaluate(() => {
      const cw = document.documentElement.clientWidth, ch = window.innerHeight;
      const vis = el => { const s=getComputedStyle(el); const b=el.getBoundingClientRect(); return s.display!=='none'&&s.visibility!=='hidden'&&b.width>0&&b.height>0; };
      const over=[]; const small=[]; 
      for (const el of document.querySelectorAll('body *')) {
        if (!vis(el)) continue;
        const b = el.getBoundingClientRect();
        if (b.right > cw+1 || b.left < -1) {
          let clipped=false;
          for (let a=el.parentElement;a&&a!==document.body;a=a.parentElement){const s=getComputedStyle(a); if(s.overflowX!=='visible'&&a.getBoundingClientRect().right<=cw+1){clipped=true;break;} if (s.position==='fixed') break;}
          if(!clipped && getComputedStyle(el).position!=='fixed') over.push(el.tagName.toLowerCase()+'.'+String(el.className).slice(0,30)+'→'+Math.round(b.left)+'..'+Math.round(b.right));
        }
      }
      for (const el of document.querySelectorAll('a,button,[role=button],input:not([type=hidden]),select,textarea,summary')) {
        if (!vis(el)) continue; const b=el.getBoundingClientRect();
        if ((b.height<44 || b.width<44) && b.bottom>0 && b.top<ch*6) {
          // inline text links inside paragraphs excluded
          if (el.tagName==='A' && el.closest('p,li') && getComputedStyle(el).display==='inline') continue;
          small.push((el.getAttribute('aria-label')||el.textContent||el.tagName).trim().slice(0,20)+' '+Math.round(b.width)+'x'+Math.round(b.height));
        }
      }
      const fixedCut=[]; for (const el of document.querySelectorAll('*')) { if(getComputedStyle(el).position==='fixed'&&vis(el)){const b=el.getBoundingClientRect(); if(b.bottom>ch+1||b.right>cw+1) fixedCut.push(el.tagName+'.'+String(el.className).slice(0,30)+' b'+Math.round(b.bottom)+'/'+ch+' r'+Math.round(b.right)+'/'+cw);} }
      return { sw:document.documentElement.scrollWidth, cw, over:over.slice(0,6), small:small.length, smallEx:small.slice(0,40), fixedCut:fixedCut.slice(0,4), url:location.pathname };
    });
    r.w=w;r.h=h;r.route=route; res.push(r);
    if (process.env.SHOTS) await page.screenshot({path:`${out}/${w}x${h}${route.replace(/\//g,'_')||'_home'}.png`,fullPage:false});
  }
  await ctx.close();
}
await browser.close();
fs.writeFileSync(`${out}/report.json`,JSON.stringify(res,null,1));
for (const r of res) { if (r.err||r.sw>r.cw||r.over?.length||r.fixedCut?.length||r.url!==r.route) console.log(`${r.w}x${r.h} ${r.route}`, r.err||'', r.sw>r.cw?`SCROLL ${r.sw}>${r.cw}`:'', r.url!==r.route?`->${r.url}`:'', r.over?.join(' | ')||'', r.fixedCut?.join(' | ')||''); }
console.log('small targets per route:'); const agg={}; for(const r of res) if(r.small) agg[r.route]=Math.max(agg[r.route]||0,r.small); console.log(JSON.stringify(agg));
