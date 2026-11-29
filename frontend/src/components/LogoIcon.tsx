/** Ícone próprio (cartucho de videogame), identidade timedefora. */
export default function LogoIcon({ className = 'logo-icon' }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 48 36" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinejoin="round" strokeLinecap="round" aria-hidden>
      <path d="M14 2h20a3 3 0 0 1 3 3v22h-3v5H14v-5h-3V5a3 3 0 0 1 3-3Z" />
      <path d="M16 6.5h16" strokeWidth="1.6" />
      <rect x="15" y="11" width="18" height="12" rx="1.5" strokeWidth="1.8" />
      <path d="M19.5 15v4M17.5 17h4" strokeWidth="1.6" />
      <circle cx="27" cy="16" r=".6" fill="currentColor" /><circle cx="29.5" cy="18.5" r=".6" fill="currentColor" />
    </svg>
  );
}
