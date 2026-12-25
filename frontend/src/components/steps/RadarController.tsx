import styles from './StepWindow.module.css';

/** Controle genérico (desenho próprio, sem marca) sobre um radar em CSS. */
export default function RadarController({ still }: { still?: boolean }) {
  return <div className={styles.radar} data-still={still || undefined}>
    <span className={styles.sweep} />
    <svg viewBox="0 0 200 140" focusable="false">
      <defs><linearGradient id="step-pad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0" stopColor="#4a3380" /><stop offset="1" stopColor="#1d1533" />
      </linearGradient></defs>
      <path fill="url(#step-pad)" stroke="#b58bff" strokeWidth="2" strokeLinejoin="round"
        d="M52 28h96c17 0 27 12 33 32l14 50c4 18-4 28-16 28-10 0-17-7-27-24l-7-11H55l-7 11c-10 17-17 24-27 24-12 0-20-10-16-28l14-50c6-20 16-32 33-32z" />
      <rect x="76" y="36" width="48" height="26" rx="7" fill="#120d22" stroke="#9ee3ee" strokeWidth="1.5" />
      <path fill="#cbb8ff" d="M46 50h9v9h9v9h-9v9h-9v-9h-9v-9h9z" />
      <g fill="none" stroke="#cbb8ff" strokeWidth="2"><circle cx="154" cy="51" r="5" /><circle cx="154" cy="75" r="5" /><circle cx="142" cy="63" r="5" /><circle cx="166" cy="63" r="5" /></g>
      <g fill="#120d22" stroke="#b58bff" strokeWidth="2"><circle cx="76" cy="84" r="13" /><circle cx="124" cy="84" r="13" /></g>
    </svg>
  </div>;
}
