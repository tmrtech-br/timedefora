import LogoIcon from '@/components/LogoIcon';

export default function AuthCard({ title, subtitle, children, wide = false }: { title: React.ReactNode; subtitle?: string; children: React.ReactNode; wide?: boolean }) {
  return (
    <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', placeItems: 'center', minHeight: '60vh' }}>
      <div className="card" style={{ width: wide ? 'min(920px, 100%)' : 'min(460px, 100%)', padding: 28 }}>
        <div style={{ display: 'grid', placeItems: 'center', marginBottom: 10 }}>
          <span style={{ display: 'grid', placeItems: 'center', width: 60, height: 60, borderRadius: 16, border: '1px solid var(--line)', background: 'var(--bg2)', color: 'var(--purple)' }}><LogoIcon className="auth-logo" /></span>
        </div>
        <h1 style={{ textAlign: 'center', margin: '0 0 4px', fontSize: 24 }}>{title}</h1>
        {subtitle && <p className="muted" style={{ textAlign: 'center', marginTop: 0 }}>{subtitle}</p>}
        <div className="stack" style={{ marginTop: 16 }}>{children}</div>
      </div>
    </div>
  );
}
