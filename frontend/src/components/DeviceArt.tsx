/** Ilustrações próprias (SVG) dos dispositivos em que se joga: PC/notebook, controle e celular. */

export function PcArt() {
  return <svg viewBox="0 0 220 160" className="device-art" role="img" aria-label="Notebook com jogo na tela">
    <defs>
      <linearGradient id="pc-sky" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#2a0f55" /><stop offset="1" stopColor="#7d2bd9" /></linearGradient>
      <linearGradient id="pc-road" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#1b0d33" /><stop offset="1" stopColor="#3c1a6e" /></linearGradient>
    </defs>
    <rect x="34" y="12" width="152" height="100" rx="8" fill="#0d0a1c" stroke="#5d3a92" strokeWidth="2" />
    <rect x="41" y="19" width="138" height="86" rx="4" fill="url(#pc-sky)" />
    <circle cx="150" cy="40" r="11" fill="#ffbf3c" opacity=".9" />
    <path d="M41 78 L80 56 L104 70 L132 50 L179 76 L179 105 L41 105 Z" fill="#401a78" />
    <path d="M110 105 L104 78 L116 78 L122 105 Z" fill="url(#pc-road)" />
    <path d="M113 80v4M113 88v5M113 97v6" stroke="#ffd98a" strokeWidth="1.6" />
    <rect x="102" y="88" width="20" height="10" rx="3" fill="#29d6f0" className="device-anim-car" />
    <rect x="47" y="24" width="38" height="6" rx="3" fill="#ffffff" opacity=".25" />
    <rect x="47" y="24" width="26" height="6" rx="3" fill="#2fe07c" />
    <path d="M22 116 H198 L188 132 H32 Z" fill="#1d1533" stroke="#5d3a92" strokeWidth="2" strokeLinejoin="round" />
    <rect x="94" y="120" width="32" height="5" rx="2.5" fill="#3b3060" />
    <g className="device-anim-keys" fill="#c790fc">
      <rect x="58" y="138" width="16" height="12" rx="3" opacity=".9" /><rect x="40" y="138" width="16" height="12" rx="3" opacity=".5" />
      <rect x="76" y="138" width="16" height="12" rx="3" opacity=".5" /><rect x="58" y="124" width="0" height="0" />
    </g>
    <text x="50" y="158" fontSize="9" fill="#a9a2c3">W A S D</text>
    <path d="M150 140 c0-8 14-8 14 0 v6 c0 8-14 8-14 0z" fill="#2c1c47" stroke="#c790fc" strokeWidth="1.5" />
    <path d="M157 134v6" stroke="#c790fc" strokeWidth="1.5" />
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
  return <svg viewBox="0 0 260 190" className="device-art console-cash" role="img" aria-label="Console gerando dinheiro">
    <defs>
      <linearGradient id="cc-body" x1="0" x2="1"><stop offset="0" stopColor="#f4f0ff" /><stop offset="1" stopColor="#c9bfe6" /></linearGradient>
      <linearGradient id="cc-glow" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#b13cff" stopOpacity=".55" /><stop offset="1" stopColor="#b13cff" stopOpacity="0" /></linearGradient>
    </defs>
    <ellipse cx="130" cy="168" rx="92" ry="12" fill="#b13cff" opacity=".25" />
    <path d="M70 60 C80 40 100 34 112 40 L118 160 L76 160 C64 130 62 86 70 60 Z" fill="url(#cc-body)" />
    <path d="M190 60 C180 40 160 34 148 40 L142 160 L184 160 C196 130 198 86 190 60 Z" fill="url(#cc-body)" />
    <rect x="116" y="38" width="28" height="122" rx="6" fill="#120c24" />
    <rect x="124" y="50" width="12" height="3" rx="1.5" fill="#29d6f0" className="device-anim-btn" />
    <rect x="116" y="38" width="28" height="122" rx="6" fill="url(#cc-glow)" />
    <g className="device-anim-coins">
      <g transform="translate(40 50)"><g className="coin"><circle r="14" fill="#ffbf3c" stroke="#b9821c" strokeWidth="2" /><text y="5" textAnchor="middle" fontSize="13" fontWeight="700" fill="#6b4500">R$</text></g></g>
      <g transform="translate(220 34)"><g className="coin"><circle r="12" fill="#ffbf3c" stroke="#b9821c" strokeWidth="2" /><text y="4" textAnchor="middle" fontSize="11" fontWeight="700" fill="#6b4500">R$</text></g></g>
      <g transform="translate(214 104)"><g className="coin"><circle r="10" fill="#2fe07c" stroke="#178a4a" strokeWidth="2" /><text y="4" textAnchor="middle" fontSize="10" fontWeight="700" fill="#0c3a20">+</text></g></g>
    </g>
    <path d="M30 120 l14 -14 l12 10 l18 -22" fill="none" stroke="#2fe07c" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" />
  </svg>;
}
