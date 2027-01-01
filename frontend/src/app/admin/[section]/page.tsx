'use client';
import { useParams, useSearchParams } from 'next/navigation';
import Agenda from '@/components/admin/Agenda';
import Agents from '@/components/admin/Agents';
import ConsoleNow from '@/components/admin/ConsoleNow';
import Feedback from '@/components/admin/Feedback';
import Consoles from '@/components/admin/Consoles';
import Finance from '@/components/admin/Finance';
import Games from '@/components/admin/Games';
import { Channels, Queues, Reservations, Sessions } from '@/components/admin/Ops';
import { Audit, Lgpd, Notifications, Settings, Support, Users } from '@/components/admin/People';
import Params from '@/components/admin/Params';
import OwnerReviews from '@/components/admin/OwnerReviews';
import OwnerPayouts from '@/components/admin/OwnerPayouts';
import Pricing from '@/components/admin/Pricing';
import AdminScripts from '@/components/admin/AdminScripts';
import AiConfig from '@/components/admin/AiConfig';
import PaymentLab from '@/components/admin/PaymentLab';
import RejectionReasons from '@/components/admin/RejectionReasons';
import Streamers from '@/components/admin/Streamers';
import System from '@/components/admin/System';
import { Alert } from '@/components/ui';

const MAP: Record<string, React.ComponentType> = { agora: ConsoleNow, consoles: Consoles, jogos: Games, agenda: Agenda, agentes: Agents, precos: Pricing, filas: Queues,
  reservas: Reservations, sessoes: Sessions, transmissoes: Channels, financeiro: Finance, usuarios: Users, notificacoes: Notifications,
  suporte: Support, avaliacoes: Feedback, lgpd: Lgpd, auditoria: Audit, parametros: Params, aprovacoes: OwnerReviews, repasses: OwnerPayouts, configuracoes: Settings, roteiros: AdminScripts, 'simulador-pagamentos': PaymentLab, ia: AiConfig, streamers: Streamers, 'motivos-recusa': RejectionReasons, sistema: System };

export default function Section() {
  const { section } = useParams<{ section: string }>();
  const C = MAP[section];
  // Card 685: o aviso de candidatura pode ser clicado com Streamers já aberta. Cada aviso traz um endereço próprio,
  // e a chave com a consulta inteira remonta a tela: abre a aba pedida e recarrega a lista.
  const search = useSearchParams()?.toString();
  return C ? <C key={section === 'streamers' ? `streamers?${search}` : section} /> : <Alert inline kind="error">Seção não encontrada.</Alert>;
}
