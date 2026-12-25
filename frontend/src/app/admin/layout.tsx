import AdminLayout from './AdminLayout';

// Área autenticada (card 534): renderizada por requisição, o shell sai com Cache-Control privado e sem
// Access-Control-Allow-Origin. As páginas públicas continuam estáticas na CDN.
export const dynamic = 'force-dynamic';

export default function Layout({ children }: { children: React.ReactNode }) {
  return <AdminLayout>{children}</AdminLayout>;
}
