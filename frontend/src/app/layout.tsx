import type { Metadata, Viewport } from 'next';
import { headers } from 'next/headers';
import { connection } from 'next/server';
import '@fontsource/poppins/latin-400.css';
import '@fontsource/poppins/latin-500.css';
import '@fontsource/poppins/latin-600.css';
import '@fontsource/poppins/latin-700.css';
import '@fontsource/poppins/latin-700-italic.css';
import '@fontsource/poppins/latin-800-italic.css';
import './globals.css';
import './design.css';
import './admin.css';
import './public.css';
import './motion.css';
import MaintenanceGate from '@/components/MaintenanceGate';
import AppShell from '@/components/AppShell';
import ChunkRecovery from '@/components/ChunkRecovery';
import AiAssistantGate from '@/components/AiAssistantGate';
import { AuthProvider } from '@/lib/auth';
import { TEST_MODE_SCRIPT } from '@/lib/testMode';

const nonceEnabled = process.env.CSP_REPORT_ONLY_NONCE === '1';

export const metadata: Metadata = {
  metadataBase: new URL('https://timedefora.com.br'),
  title: { default: 'timedefora | Locadora de games na nuvem', template: '%s | timedefora' },
  description: 'Alugue tempo em consoles e jogue direto no navegador.',
  openGraph: {
    siteName: 'timedefora',
    locale: 'pt_BR',
    type: 'website',
  },
};
export const viewport: Viewport = { themeColor: '#101015', width: 'device-width', initialScale: 1 };

export default async function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  // Opt-in builds require per-request nonces; default builds stay cacheable.
  if (nonceEnabled) await connection();
  const nonce = nonceEnabled ? (await headers()).get('content-security-policy')?.match(/'nonce-([^']+)'/)?.[1] : undefined;
  return (
    <html lang="pt-BR" suppressHydrationWarning>
      <head><script nonce={nonce} dangerouslySetInnerHTML={{ __html: TEST_MODE_SCRIPT }} /></head>
      <body>
        <ChunkRecovery />
        <AuthProvider>
          <MaintenanceGate><AppShell>{children}</AppShell></MaintenanceGate>
          <AiAssistantGate />
        </AuthProvider>
      </body>
    </html>
  );
}
