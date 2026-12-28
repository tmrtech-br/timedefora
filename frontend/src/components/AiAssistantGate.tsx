'use client';
import { Component, type ComponentType, type ReactNode } from 'react';
import dynamic from 'next/dynamic';
import { useAuth } from '@/lib/auth';

const EmptyAssistant: ComponentType = () => null;

/**
 * Carrega módulo dinâmico com retentativa curta e fallback silencioso: falha de chunk (404 após deploy
 * ou rede instável) nunca pode derrubar o layout raiz nem a sessão de quem está logado (Card 564 / A1).
 */
export async function loadOptionalModule<T extends ComponentType>(
  loader: () => Promise<{ default: T }>,
  { retries = 1, delayMs = 600 }: { retries?: number; delayMs?: number } = {},
): Promise<{ default: ComponentType }> {
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      return await loader();
    } catch {
      if (attempt < retries && delayMs > 0) {
        await new Promise((resolve) => setTimeout(resolve, delayMs));
      }
    }
  }
  return { default: EmptyAssistant };
}

export class SilentErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch() {
    // Recurso acessório: nunca interrompe o restante da tela.
  }
  render() {
    return this.state.failed ? null : this.props.children;
  }
}

const AiAssistant = dynamic(() => loadOptionalModule(() => import('./AiAssistant')), { ssr: false });

/** Carrega o bundle do assistente de IA apenas quando há sessão autenticada (Card 564). */
export default function AiAssistantGate() {
  const { me } = useAuth();
  if (!me) return null;
  return (
    <SilentErrorBoundary>
      <AiAssistant />
    </SilentErrorBoundary>
  );
}
