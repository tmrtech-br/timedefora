/** Cabeçalho padrão das telas do painel (mesmo desenho do Financeiro). */
export default function AdminHeader({ eyebrow, title, subtitle, children }: {
  eyebrow: string; title: string; subtitle?: React.ReactNode; children?: React.ReactNode;
}) {
  return (
    <header className="viz-hero">
      <div>
        <span className="viz-hero-eyebrow"><i aria-hidden />{eyebrow}</span>
        <h1>{title}</h1>
        {subtitle && <p>{subtitle}</p>}
      </div>
      {children && <div className="viz-hero-actions">{children}</div>}
    </header>
  );
}

/** Botões de exportação com o mesmo texto, ordem e destaque em todo o painel. */
export function ExportButtons({ disabled, onPdf, onExcel }: { disabled?: boolean; onPdf: () => void; onExcel: () => void }) {
  return <>
    <button type="button" className="btn primary" disabled={disabled} onClick={onPdf}>Exportar PDF</button>
    <button type="button" className="btn" disabled={disabled} onClick={onExcel}>Exportar Excel</button>
  </>;
}
