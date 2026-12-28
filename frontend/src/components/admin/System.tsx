import MaintenanceControls from './MaintenanceControls';
import DbConnectionControls from './DbConnectionControls';
import AdminHeader from './AdminHeader';
import DiagnosticsDownload from './DiagnosticsDownload';

/** Card 503 (A19): manutenção e conexões do banco em tela própria, no grupo Sistema (antes em Notificações). */
export default function System() {
  return <div className="stack">
    <AdminHeader eyebrow="Sistema" title="Manutenção e banco" subtitle="Modo de manutenção do site e conexões do banco de dados." />
    <MaintenanceControls />
    <DbConnectionControls />
    <DiagnosticsDownload />
  </div>;
}
