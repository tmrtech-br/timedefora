/** Ícone da marca timedefora (cartucho com controle, versão neon). */
export default function LogoIcon({ className = 'logo-icon' }: { className?: string }) {
  // eslint-disable-next-line @next/next/no-img-element
  return <img className={className} src="/assets/brand-icon.png" alt="" width={40} height={40} draggable={false} aria-hidden />;
}
