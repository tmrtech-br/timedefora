/** Ilustrações próprias (SVG) dos dispositivos em que se joga: PC/notebook, controle e celular. */

// As tres ilustracoes usam o mesmo quadro (220 x 160) e sao simetricas em torno de x = 110.
export function PcArt() {
  // Notebook de frente. Cada fileira de teclas acompanha a largura da base naquela altura.
  const keys = [112, 117.5, 123].flatMap((y, row) => {
    const left = 58 - (22 * (y - 108)) / 26;
    const width = (220 - 2 * left - 11 * 1.6) / 12;
    return Array.from({ length: 12 }, (_, col) => {
      const wasd = (row === 0 && col === 2) || (row === 1 && col >= 1 && col <= 3);
      return <rect key={`${row}-${col}`} x={left + col * (width + 1.6)} y={y} width={width} height="4" rx="1" fill={wasd ? '#c790fc' : '#2b2446'} />;
    });
  });
  return <svg viewBox="0 0 220 160" className="device-art" role="img" aria-label="Notebook com jogo na tela">
    <defs><linearGradient id="pc-sky" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#1d0b40" /><stop offset="1" stopColor="#7a2bd0" /></linearGradient></defs>
    <rect x="48" y="24" width="124" height="84" rx="7" fill="#1d1235" stroke="#a66ae6" strokeWidth="2" />
    <rect x="54" y="30" width="112" height="72" rx="3" fill="url(#pc-sky)" />
    <circle cx="142" cy="50" r="8" fill="#ffd98a" />
    <path d="M54 86 L80 68 L98 78 L116 64 L138 78 L152 70 L166 80 V99 a3 3 0 0 1 -3 3 H57 a3 3 0 0 1 -3 -3 Z" fill="#2a1150" />
    <g className="device-anim-car"><rect x="103.5" y="89" width="13" height="7" rx="2" fill="#29d6f0" /><rect x="105.5" y="86" width="9" height="4" rx="1.5" fill="#9ff3ff" /></g>
    <rect x="60" y="36" width="30" height="4" rx="2" fill="#ffffff" opacity=".25" /><rect x="60" y="36" width="20" height="4" rx="2" fill="#2fe07c" />
    <path d="M48 108 H172 L194 134 H26 Z" fill="#2f2850" stroke="#a66ae6" strokeWidth="2" strokeLinejoin="round" />
    {keys}
    <rect x="96" y="128.5" width="28" height="3.5" rx="1.5" fill="#1d1235" />
    <path d="M26 134 H194 V136 a4 4 0 0 1 -4 4 H30 a4 4 0 0 1 -4 -4 Z" fill="#1d1235" stroke="#a66ae6" strokeWidth="2" strokeLinejoin="round" />
  </svg>;
}

const FACE = ['#29d6f0', '#ff4b5c', '#7aa2ff', '#ff7bd0'];
/** Quatro botoes em losango em volta de (x, y): cima, direita, baixo, esquerda. */
const diamond = (x: number, y: number, d: number) => [[x, y - d], [x + d, y], [x, y + d], [x - d, y]];

export function GamepadArt() {
  return <svg viewBox="0 0 220 160" className="device-art" role="img" aria-label="Controle de videogame conectado">
    <defs><linearGradient id="gp-body" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#3a2367" /><stop offset="1" stopColor="#1d1235" /></linearGradient></defs>
    <g className="device-anim-wave" stroke="#29d6f0" strokeWidth="2.4" fill="none" strokeLinecap="round">
      <path d="M101 31 Q110 24 119 31" /><path d="M95 25 Q110 13 125 25" opacity=".6" /><path d="M89 19 Q110 2 131 19" opacity=".35" />
    </g>
    <path d="M70 42 C84 38 136 38 150 42 C172 48 188 80 192 112 C195 134 182 145 170 137 C160 131 154 118 142 112 H78 C66 118 60 131 50 137 C38 145 25 134 28 112 C32 80 48 48 70 42 Z"
      fill="url(#gp-body)" stroke="#a66ae6" strokeWidth="2.4" />
    <path d="M62 57 h8 v9 h9 v8 h-9 v9 h-8 v-9 h-9 v-8 h9 Z" fill="#c790fc" stroke="#c790fc" strokeWidth="2" strokeLinejoin="round" />
    {diamond(154, 70, 12).map(([x, y], i) => <circle key={i} cx={x} cy={y} r="6" fill={FACE[i]} />)}
    <rect x="94" y="48" width="32" height="18" rx="5" fill="#120c24" stroke="#5d3a92" strokeWidth="1.5" />
    <rect x="84.5" y="50" width="4" height="9" rx="2" fill="#8d6cc4" /><rect x="131.5" y="50" width="4" height="9" rx="2" fill="#8d6cc4" />
    {[90, 130].map((x) => <g key={x}><circle cx={x} cy="94" r="12" fill="#120c24" stroke="#5d3a92" strokeWidth="2" /><circle cx={x} cy="94" r="6.5" fill="#2b2446" /></g>)}
    <circle cx="110" cy="76" r="3" fill="#8d6cc4" />
  </svg>;
}

export function PhoneArt() {
  return <svg viewBox="0 0 220 160" className="device-art" role="img" aria-label="Celular na horizontal com controles na tela">
    <defs><linearGradient id="ph-sky" x1="0" x2="1"><stop offset="0" stopColor="#0f3a52" /><stop offset="1" stopColor="#5a1f9e" /></linearGradient></defs>
    <rect x="14" y="30" width="192" height="104" rx="18" fill="#1d1235" stroke="#a66ae6" strokeWidth="2.4" />
    <rect x="28" y="37" width="164" height="90" rx="8" fill="url(#ph-sky)" />
    <circle cx="21" cy="82" r="2.5" fill="#8d6cc4" />
    <path d="M28 98 L70 76 L110 92 L150 72 L192 94 V119 a8 8 0 0 1 -8 8 H36 a8 8 0 0 1 -8 -8 Z" fill="#2b1250" />
    <g className="device-anim-hero"><rect x="105" y="76" width="10" height="16" rx="3" fill="#ffbf3c" /><circle cx="110" cy="71" r="5" fill="#ffd98a" /></g>
    <circle cx="58" cy="103" r="17" fill="#ffffff" fillOpacity=".1" stroke="#ffffff" strokeOpacity=".45" strokeWidth="1.5" />
    <circle cx="58" cy="103" r="7.5" fill="#ffffff" fillOpacity=".7" />
    {diamond(162, 103, 11.5).map(([x, y], i) => <circle key={i} cx={x} cy={y} r="5.5" fill="#ffffff" fillOpacity=".12" stroke={FACE[i]} strokeWidth="1.6" />)}
  </svg>;
}
