'use client';
import { Suspense } from 'react';
import { useSearchParams } from 'next/navigation';
import { PageHeader } from '@/components/ui';

function Receipt() {
  const protocol = useSearchParams().get('protocolo');
  const valid = protocol && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(protocol);
  return <div className="stack receipt">
    <PageHeader title="Solicitação de exclusão aceita" subtitle="Seu acesso foi encerrado e todas as sessões foram revogadas." />
    {valid && <p>Guarde seu protocolo para acompanhamento: <strong>{protocol}</strong></p>}
    <p>A remoção de arquivos pode continuar em segundo plano. O protocolo só será concluído após a confirmação dessa limpeza.</p>
    <p>Reservas, pagamentos, repasses, aceites, auditoria e provas imutáveis do PS App serão preservados com acesso restrito conforme a política de retenção. O e-mail não poderá ser reutilizado para cadastro ou login Google.</p>
    <p>Para acompanhar a solicitação, informe o protocolo ao suporte.</p>
    <a className="btn" href="/">Voltar ao início</a>
  </div>;
}
export default function Page() { return <Suspense><Receipt /></Suspense>; }
