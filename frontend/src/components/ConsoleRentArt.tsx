/** Ciclo do aluguel em três momentos: console livre, alugado por um jogador à distância e Pix voltando.
 *  Desenho próprio, no formato de um console de mesa atual, sem marcas de terceiros. Parado, mostra o momento "alugado". */
import s from './ConsoleRentArt.module.css';

export default function ConsoleRentArt() {
  return (
    <svg viewBox="0 0 400 300" className={s.art} role="img"
      aria-label="Seu console fica livre, um jogador aluga e joga à distância, e você recebe por Pix">
      <defs>
        <linearGradient id="cr-plate" x1="0" x2="1" y1="0" y2="1"><stop offset="0" stopColor="#ffffff" /><stop offset="1" stopColor="#b9b6cc" /></linearGradient>
        <linearGradient id="cr-sky" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="#1d0b40" /><stop offset="1" stopColor="#7a2bd0" /></linearGradient>
      </defs>

      {/* situação, no alto: as três se alternam no mesmo lugar */}
      <g className={s.status} textAnchor="middle" fontSize="13" fontWeight="600">
        <g className={s.stateFree}>
          <rect x="116" y="8" width="168" height="30" rx="15" fill="#10271d" stroke="#2fe07c" />
          <text x="200" y="28" fill="#8ff0b9">Livre para alugar</text>
        </g>
        <g className={s.stateRented}>
          <rect x="116" y="8" width="168" height="30" rx="15" fill="#25164a" stroke="#a66ae6" />
          <text x="200" y="28" fill="#e1d3ff">Alugado · jogando</text>
        </g>
        <g className={s.statePaid}>
          <rect x="116" y="8" width="168" height="30" rx="15" fill="#2e2208" stroke="#ffbf3c" />
          <text x="200" y="28" fill="#ffd98a">Sua parte via Pix</text>
        </g>
      </g>

      {/* ---------- console em pé: miolo escuro entre duas abas claras ---------- */}
      <ellipse cx="92" cy="252" rx="62" ry="6" fill="#000000" opacity=".45" />
      <rect x="76" y="68" width="32" height="172" rx="4" fill="#12101c" />
      <path d="M76 70 C70 68 56 58 50 62 C45 108 52 196 63 238 C66 244 74 242 78 236 Z" fill="url(#cr-plate)" />
      <path d="M108 70 C114 68 128 58 134 62 C139 108 132 196 121 238 C118 244 110 242 106 236 Z" fill="url(#cr-plate)" />
      <g className={s.light} strokeWidth="3" strokeLinecap="round">
        <path d="M78 76 V226" /><path d="M106 76 V226" />
      </g>
      <rect x="91" y="104" width="2" height="76" rx="1" fill="#3b3656" />
      <circle cx="92" cy="196" r="3.5" className={s.power} />
      <path d="M66 246 H118 L124 252 H60 Z" fill="#1d1a2b" stroke="#4a4466" />
      <text x="92" y="280" textAnchor="middle" fontSize="13" fill="#c0bece">Seu console</text>

      {/* ---------- ligação pela internet ---------- */}
      <path d="M148 150 H236" stroke="#4a4466" strokeWidth="2" strokeDasharray="3 7" strokeLinecap="round" fill="none" />
      <path d="M148 150 H236" className={s.stream} stroke="#9ee3ee" strokeWidth="3" strokeDasharray="10 12" strokeLinecap="round" fill="none" />

      {/* ---------- jogador à distância ---------- */}
      <rect x="248" y="94" width="130" height="86" rx="8" fill="#1d1235" stroke="#a66ae6" strokeWidth="2" />
      <rect x="255" y="101" width="116" height="72" rx="3" fill="#07060d" />
      <g className={s.game}>
        <rect x="255" y="101" width="116" height="72" rx="3" fill="url(#cr-sky)" />
        <circle cx="347" cy="121" r="8" fill="#ffd98a" />
        <path d="M255 156 L283 138 L302 149 L322 133 L346 148 L360 141 L371 149 V170 a3 3 0 0 1 -3 3 H258 a3 3 0 0 1 -3 -3 Z" fill="#2a1150" />
        <rect x="306" y="157" width="14" height="8" rx="2" fill="#29d6f0" /><rect x="308" y="153" width="10" height="5" rx="1.5" fill="#9ff3ff" />
      </g>
      <path d="M303 180 H323 L327 194 H299 Z" fill="#2f2850" /><rect x="283" y="193" width="60" height="5" rx="2.5" fill="#4a4466" />
      {/* controle do jogador */}
      <path d="M294 212 C300 209 326 209 332 212 C341 216 347 237 340 241 C334 245 328 232 320 232 H306 C298 232 292 245 286 241 C279 237 285 216 294 212 Z" fill="#2f2850" stroke="#a66ae6" strokeWidth="1.8" />
      <path d="M297 219 h4 v4 h4 v4 h-4 v4 h-4 v-4 h-4 v-4 h4 Z" fill="#c790fc" />
      {[[327, 220], [332, 225], [327, 230], [322, 225]].map(([x, y]) => <circle key={`${x}-${y}`} cx={x} cy={y} r="2.4" fill="#9ee3ee" />)}
      <text x="313" y="280" textAnchor="middle" fontSize="13" fill="#c0bece">Jogador</text>

      {/* ---------- Pix voltando para o dono ---------- */}
      <g className={s.pix}>
        <rect x="214" y="136" width="52" height="28" rx="14" fill="#ffbf3c" />
        <text x="240" y="155" textAnchor="middle" fontSize="13" fontWeight="700" fill="#2b1a00">Pix</text>
      </g>
    </svg>
  );
}
