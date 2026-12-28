'use client';
import dynamic from 'next/dynamic';
import { useAuth } from '@/lib/auth';

const AiAssistant = dynamic(() => import('./AiAssistant'), { ssr: false });

/** Carrega o bundle do assistente de IA apenas quando há sessão autenticada (Card 564). */
export default function AiAssistantGate() {
  const { me } = useAuth();
  if (!me) return null;
  return <AiAssistant />;
}
