/** Ilustrações próprias (SVG) dos dispositivos em que se joga: PC/notebook, controle e celular. */

export function PcArt() {
  // Notebook em 3/4: tampa com tela (jogo em andamento), dobradiça, base em perspectiva com teclado e touchpad.
  const keys = [];
  for (let row = 0; row < 4; row++) {
    for (let col = 0; col < 12; col++) {
      const x = 62 + col * 8.2 + row * 3.2, y = 128 + row * 6.2;
      const wasd = (row === 1 && col === 2) || (row === 2 && col >= 1 && col <= 3);
      keys.push(<rect key={`${row}-${col}`} x={x} y={y} width="6.6" height="4.6" rx="1.1" fill={wasd ? '#c790fc' : '#2b2446'} />);
    }
  }
  return <svg viewBox="0 0 220 175" className="device-art" role="img" aria-label="Notebook com jogo na tela">
    <defs>
      <linearGradient id="pc-lid" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#3a3550" /><stop offset="1" stopColor="#1c1830" /></linearGradient>
      <linearGradient id="pc-deck" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#4a4466" /><stop offset="1" stopColor="#262139" /></linearGradient>
      <linearGradient id="pc-sky" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#1d0b40" /><stop offset=".6" stopColor="#8a2fe0" /><stop offset="1" stopColor="#ff8a3d" /></linearGradient>
      <radialGradient id="pc-glow" cx=".5" cy=".5" r=".5"><stop offset="0" stopColor="#b13cff" stopOpacity=".45" /><stop offset="1" stopColor="#b13cff" stopOpacity="0" /></radialGradient>
    </defs>
    <ellipse cx="110" cy="160" rx="96" ry="12" fill="url(#pc-glow)" />
    <path d="M44 14 Q44 8 50 8 H170 Q176 8 176 14 V112 H44 Z" fill="url(#pc-lid)" stroke="#5d3a92" strokeWidth="1.5" />
    <rect x="51" y="15" width="118" height="91" rx="2.5" fill="#05040b" />
    <rect x="54" y="18" width="112" height="85" rx="1.5" fill="url(#pc-sky)" />
    <circle cx="136" cy="46" r="9" fill="#ffd27a" opacity=".95" />
    <path d="M54 82 L76 66 L92 74 L112 58 L132 70 L150 60 L166 72 V103 H54 Z" fill="#2a1150" />
    <path d="M54 92 L82 84 L110 90 L140 82 L166 88 V103 H54 Z" fill="#170a30" />
    <path d="M104 103 L109 84 L113 84 L120 103 Z" fill="#3a1f66" />
    <g className="device-anim-car"><rect x="104" y="88" width="13" height="7" rx="2" fill="#29d6f0" /><rect x="106" y="86" width="9" height="3" rx="1" fill="#9ff3ff" /></g>
    <rect x="58" y="22" width="30" height="4" rx="2" fill="#ffffff" opacity=".25" /><rect x="58" y="22" width="20" height="4" rx="2" fill="#2fe07c" />
    <circle cx="110" cy="11.5" r="1.2" fill="#6d6690" />
    <path d="M40 112 H180 L206 152 Q207 156 202 156 H18 Q13 156 14 152 Z" fill="url(#pc-deck)" stroke="#5d3a92" strokeWidth="1.5" />
    <path d="M40 112 H180 L182 116 H38 Z" fill="#14111f" />
    {keys}
    <rect x="89" y="152" width="46" height="3" rx="1.5" fill="#1e1a2e" />
    <path d="M14 152 Q13 156 18 156 H202 Q207 156 206 152 L207 158 Q207 160 203 160 H17 Q13 160 13 158 Z" fill="#17142a" />
  </svg>;
}

export function GamepadArt() {
  return <svg viewBox="0 0 220 160" className="device-art" role="img" aria-label="Controle de videogame conectado">
    <defs><linearGradient id="gp-body" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#3a2367" /><stop offset="1" stopColor="#1d1235" /></linearGradient></defs>
    <path d="M52 52 C70 40 150 40 168 52 C186 64 204 118 188 132 C176 142 160 132 150 118 C140 106 80 106 70 118 C60 132 44 142 32 132 C16 118 34 64 52 52 Z"
      fill="url(#gp-body)" stroke="#a66ae6" strokeWidth="2.4" />
    <rect x="62" y="70" width="10" height="30" rx="3" fill="#c790fc" />
    <rect x="52" y="80" width="30" height="10" rx="3" fill="#c790fc" />
    <circle cx="150" cy="72" r="7" fill="#29d6f0" className="device-anim-btn" />
    <circle cx="164" cy="85" r="7" fill="#ff4b5c" />
    <circle cx="136" cy="85" r="7" fill="#2fe07c" />
    <circle cx="150" cy="98" r="7" fill="#ffbf3c" />
    <circle cx="92" cy="108" r="10" fill="#120c24" stroke="#5d3a92" strokeWidth="2" />
    <circle cx="128" cy="108" r="10" fill="#120c24" stroke="#5d3a92" strokeWidth="2" />
    <rect x="100" y="66" width="20" height="10" rx="5" fill="#120c24" />
    <g className="device-anim-wave" stroke="#29d6f0" strokeWidth="2.4" fill="none" strokeLinecap="round">
      <path d="M100 30 q10 -10 20 0" /><path d="M92 22 q18 -18 36 0" opacity=".6" /><path d="M84 14 q26 -26 52 0" opacity=".35" />
    </g>
    <text x="110" y="152" textAnchor="middle" fontSize="10" fill="#a9a2c3">USB · Bluetooth</text>
  </svg>;
}

export function PhoneArt() {
  return <svg viewBox="0 0 220 160" className="device-art" role="img" aria-label="Celular na horizontal com controles na tela">
    <defs><linearGradient id="ph-sky" x1="0" x2="1"><stop offset="0" stopColor="#0f3a52" /><stop offset="1" stopColor="#5a1f9e" /></linearGradient></defs>
    <rect x="16" y="34" width="188" height="96" rx="16" fill="#0d0a1c" stroke="#5d3a92" strokeWidth="2.4" />
    <rect x="30" y="42" width="160" height="80" rx="8" fill="url(#ph-sky)" />
    <circle cx="23" cy="82" r="2.5" fill="#3b3060" />
    <path d="M30 110 L70 88 L98 100 L130 82 L190 104 L190 122 L30 122 Z" fill="#2b1250" />
    <g className="device-anim-hero"><rect x="102" y="86" width="10" height="16" rx="3" fill="#ffbf3c" /><circle cx="107" cy="82" r="5" fill="#ffd98a" /></g>
    <circle cx="56" cy="98" r="15" fill="#ffffff" opacity=".12" stroke="#ffffff" strokeOpacity=".4" />
    <circle cx="56" cy="98" r="6" fill="#ffffff" opacity=".55" className="device-anim-stick" />
    <circle cx="164" cy="90" r="7" fill="#ffffff" opacity=".18" stroke="#29d6f0" strokeOpacity=".7" />
    <circle cx="178" cy="104" r="7" fill="#ffffff" opacity=".18" stroke="#2fe07c" strokeOpacity=".7" className="device-anim-btn" />
    <circle cx="150" cy="104" r="7" fill="#ffffff" opacity=".18" stroke="#ff4b5c" strokeOpacity=".7" />
    <text x="110" y="152" textAnchor="middle" fontSize="10" fill="#a9a2c3">Controles na tela</text>
  </svg>;
}

export function ConsoleCashArt() {
  // Console de mesa em perspectiva (duas lâminas com fenda e barra de luz), sobre um anel de luz roxo — sem marcas de terceiros.
  return <svg viewBox="0 0 320 230" className="device-art console-cash" role="img" aria-label="Console de videogame gerando dinheiro">
    <defs>
      <linearGradient id="cc-top" x1="0" x2="1" y1="0" y2="1"><stop offset="0" stopColor="#3b3552" /><stop offset=".55" stopColor="#24203a" /><stop offset="1" stopColor="#15121f" /></linearGradient>
      <linearGradient id="cc-front" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#1f1b2e" /><stop offset="1" stopColor="#0c0a14" /></linearGradient>
      <linearGradient id="cc-side" x1="0" x2="1"><stop offset="0" stopColor="#16131f" /><stop offset="1" stopColor="#2a2540" /></linearGradient>
      <linearGradient id="cc-light" x1="0" x2="1"><stop offset="0" stopColor="#ff9a2f" stopOpacity="0" /><stop offset=".25" stopColor="#ffb347" /><stop offset=".75" stopColor="#ff8a1e" /><stop offset="1" stopColor="#ff9a2f" stopOpacity="0" /></linearGradient>
      <radialGradient id="cc-floor" cx=".5" cy=".5" r=".5"><stop offset="0" stopColor="#b13cff" stopOpacity=".5" /><stop offset=".7" stopColor="#7a22d6" stopOpacity=".12" /><stop offset="1" stopColor="#7a22d6" stopOpacity="0" /></radialGradient>
    </defs>
    <ellipse cx="160" cy="168" rx="150" ry="44" fill="url(#cc-floor)" />
    <ellipse cx="160" cy="168" rx="138" ry="38" fill="none" stroke="#c46bff" strokeWidth="2" opacity=".8" className="device-anim-ring" />
    {/* lâmina inferior */}
    <path d="M44 150 L196 178 L282 136 L130 112 Z" fill="url(#cc-top)" />
    <path d="M44 150 L196 178 L196 200 L44 172 Z" fill="url(#cc-front)" />
    <path d="M196 178 L282 136 L282 158 L196 200 Z" fill="url(#cc-side)" />
    {/* fenda com barra de luz */}
    {/* lâmina superior (mais curta à frente, característica do console) */}
    <path d="M58 122 L198 148 L276 110 L138 86 Z" fill="url(#cc-top)" stroke="#4a4266" strokeWidth=".8" />
    <path d="M58 122 L198 148 L198 168 L58 142 Z" fill="url(#cc-front)" />
    <path d="M198 148 L276 110 L276 130 L198 168 Z" fill="url(#cc-side)" />
    <path d="M64 143 L196 168 L196 172 L64 147 Z" fill="url(#cc-light)" className="device-anim-light" />
    <path d="M150 104 L228 118" stroke="#0e0c16" strokeWidth="2.2" />
    <path d="M150 104 L170 99" stroke="#4a4266" strokeWidth="1" />
    <path d="M62 124 L196 149" stroke="#5a5280" strokeWidth=".8" opacity=".7" />
    <g className="device-anim-coins">
      <g transform="translate(46 52)"><g className="coin"><circle r="17" fill="#ffbf3c" stroke="#b9821c" strokeWidth="2.5" /><text y="6" textAnchor="middle" fontSize="15" fontWeight="800" fill="#6b4500">R$</text></g></g>
      <g transform="translate(272 46)"><g className="coin"><circle r="14" fill="#ffbf3c" stroke="#b9821c" strokeWidth="2.5" /><text y="5" textAnchor="middle" fontSize="12" fontWeight="800" fill="#6b4500">R$</text></g></g>
      <g transform="translate(250 92)"><g className="coin"><circle r="11" fill="#2fe07c" stroke="#178a4a" strokeWidth="2" /><text y="5" textAnchor="middle" fontSize="13" fontWeight="800" fill="#0c3a20">+</text></g></g>
    </g>
    <path d="M24 108 l18 -16 l14 10 l22 -26" fill="none" stroke="#2fe07c" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round" />
    <path d="M70 70 l8 6 l-10 2" fill="none" stroke="#2fe07c" strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round" transform="translate(0 6)" />
  </svg>;
}
