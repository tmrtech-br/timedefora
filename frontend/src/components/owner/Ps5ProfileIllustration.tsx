import { useId } from 'react';

/**
 * Ilustração original (SVG) da tela de Perfil do PS5 para o tutorial do card 387.
 * Não é foto nem captura: só nomes fictícios ("Nome Exemplo", "exemplo-0001") e jogos inventados.
 * Marca 1 (vermelha, contorno cheio) = nome na barra do console; marca 2 (amarela, tracejada) = Online ID da PSN.
 * Cor nunca é o único sinal: cada marca tem número e estilo de traço próprios.
 */
export const MARK_RED = '#ff4b5c';
export const MARK_AMBER = '#ffbf3c';

const TABS = [['Visão geral', 40, true], ['Jogos', 218, false], ['Amigos', 316, false], ['Compartilhados', 424, false]] as const;
const RECENT = [['Aventura Estelar', '41 horas', '#7045c2'], ['Corrida Neon', '20 horas', '#2f8dff'], ['Arena Pixel', '4 horas', '#e0457b']] as const;

export default function Ps5ProfileIllustration({ className }: { className?: string }) {
  const uid = useId().replace(/:/g, '');
  const title = `${uid}-t`; const desc = `${uid}-d`;
  return <svg className={className} viewBox="0 0 800 500" role="img" aria-labelledby={title} aria-describedby={desc} xmlns="http://www.w3.org/2000/svg">
    <title id={title}>Ilustração da tela de Perfil do PS5</title>
    <desc id={desc}>Exemplo fictício. A marca 1, vermelha, mostra o nome grande ao lado do avatar, que é o nome na barra do console. A marca 2, amarela e tracejada, mostra o Online ID da PSN, logo abaixo do nome.</desc>
    <defs>
      <linearGradient id={`${uid}-bg`} x1="0" y1="0" x2="1" y2="1"><stop offset="0" stopColor="#1c1838" /><stop offset="1" stopColor="#0b0918" /></linearGradient>
      <linearGradient id={`${uid}-av`} x1="0" y1="0" x2="1" y2="1"><stop offset="0" stopColor="#c45bff" /><stop offset="1" stopColor="#2f8dff" /></linearGradient>
      <linearGradient id={`${uid}-card`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#2a2450" /><stop offset="1" stopColor="#1a1631" /></linearGradient>
    </defs>
    <g aria-hidden="true" fontFamily="system-ui, sans-serif">
      <rect width="800" height="500" rx="18" fill={`url(#${uid}-bg)`} />
      {/* avatar fictício */}
      <circle cx="82" cy="92" r="46" fill={`url(#${uid}-av)`} />
      <circle cx="82" cy="78" r="15" fill="#f4f0ff" opacity=".85" />
      <path d="M52 124c4-20 18-28 30-28s26 8 30 28a46 46 0 0 1-60 0z" fill="#f4f0ff" opacity=".85" />
      <circle cx="116" cy="124" r="8" fill="#2fe07c" stroke="#0b0918" strokeWidth="3" />
      {/* nomes */}
      <text x="150" y="86" fontSize="40" fill="#f4f0ff">Nome Exemplo</text>
      <text x="150" y="124" fontSize="25" fontStyle="italic" fill="#f4f0ff">exemplo-0001</text>
      <rect x="330" y="104" width="14" height="24" rx="3" fill="#a9a2c3" />
      <text x="354" y="124" fontSize="17" fill="#d7d0ef">Aventura Estelar (jogo fictício)</text>
      <text x="640" y="150" fontSize="12" fill="#a9a2c3">Português (Brasil)</text>
      {/* abas */}
      {TABS.map(([label, x, active]) => <g key={label}>
        {active && <rect x={x - 12} y="164" width="150" height="42" rx="6" fill="none" stroke="#f4f0ff" strokeWidth="2" />}
        <text x={x + 6} y="192" fontSize="18" fill="#f4f0ff">{label}</text>
      </g>)}
      {[600, 645, 690, 735].map((x) => <circle key={x} cx={x} cy="186" r="9" fill="none" stroke="#f4f0ff" strokeWidth="2.5" />)}
      {/* cartões */}
      <rect x="40" y="232" width="170" height="214" rx="6" fill={`url(#${uid}-card)`} />
      <circle cx="78" cy="278" r="14" fill="#ff6a3c" /><text x="100" y="285" fontSize="20" fill="#f4f0ff">6</text>
      <rect x="140" y="282" width="52" height="3" fill="#a9a2c3" /><rect x="140" y="282" width="26" height="3" fill="#f4f0ff" /><text x="140" y="274" fontSize="13" fill="#f4f0ff">50%</text>
      {[['#6cc7ff', 0], ['#ffc24a', 1], ['#cfd3dc', 1], ['#d08a4e', 14]].map(([color, n], i) => <g key={i}>
        <path d={`M${64 + i * 38} 308h22l-3 14a8 8 0 0 1-16 0z`} fill={String(color)} /><text x={70 + i * 38} y="342" fontSize="12" fill="#f4f0ff">{n}</text>
      </g>)}
      <text x="56" y="404" fontSize="14" fill="#d7d0ef">Troféus conquistados:</text><text x="56" y="426" fontSize="16" fill="#f4f0ff">16</text>

      <rect x="226" y="232" width="190" height="214" rx="6" fill={`url(#${uid}-card)`} />
      {RECENT.map(([name, hours, color], i) => <g key={name}>
        <rect x="240" y={250 + i * 46} width="36" height="40" rx="3" fill={color} />
        <text x="284" y={266 + i * 46} fontSize="11" fill="#f4f0ff">{name}</text><text x="284" y={282 + i * 46} fontSize="10" fill="#a9a2c3">{hours}</text>
      </g>)}
      <text x="240" y="430" fontSize="15" fill="#f4f0ff">Mais jogado</text>

      <rect x="432" y="232" width="170" height="214" rx="6" fill={`url(#${uid}-card)`} />
      {RECENT.map(([name, , color], i) => <rect key={name} x={446 + i * 50} y="286" width="40" height="46" rx="3" fill={color} />)}
      <text x="446" y="410" fontSize="15" fill="#d7d0ef">Jogos:</text><text x="446" y="432" fontSize="16" fill="#f4f0ff">7</text>

      <rect x="618" y="232" width="142" height="214" rx="6" fill={`url(#${uid}-card)`} />
      <g fill="none" stroke="#f4f0ff" strokeWidth="3"><circle cx="689" cy="296" r="14" /><path d="M663 346a26 26 0 0 1 52 0z" />
        <circle cx="655" cy="310" r="10" /><circle cx="723" cy="310" r="10" /></g>
      <text x="632" y="420" fontSize="15" fill="#d7d0ef">Amigos:</text><text x="632" y="440" fontSize="16" fill="#f4f0ff">-</text>
      <text x="40" y="480" fontSize="12" fill="#a9a2c3">Ilustração fictícia — não é uma captura real</text>
    </g>
    {/* marcas (acima do conteúdo): 1 vermelha cheia, 2 amarela tracejada */}
    <g aria-hidden="true" fontFamily="system-ui, sans-serif" fontWeight="700">
      <rect x="142" y="42" width="290" height="56" rx="6" fill="none" stroke={MARK_RED} strokeWidth="5" />
      <circle cx="142" cy="44" r="21" fill={MARK_RED} stroke="#0b0918" strokeWidth="3" /><text x="142" y="52" fontSize="24" textAnchor="middle" fill="#0b0918">1</text>
      <rect x="142" y="102" width="178" height="30" rx="6" fill="none" stroke={MARK_AMBER} strokeWidth="5" strokeDasharray="12 7" />
      <circle cx="142" cy="132" r="21" fill={MARK_AMBER} stroke="#0b0918" strokeWidth="3" /><text x="142" y="140" fontSize="24" textAnchor="middle" fill="#0b0918">2</text>
    </g>
  </svg>;
}
