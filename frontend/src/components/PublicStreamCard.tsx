'use client';
import { Radio } from 'lucide-react';
import PublicStream, { type PublicStreamChannel } from '@/components/PublicStream';
import ShareStream from '@/components/ShareStream';

type Props = {
  title: string;
  channel: PublicStreamChannel;
  sharePath?: string;
  className?: string;
};

/** Card compartilhado "Assistir ao vivo" (player de espectador, compartilhamento e aviso). */
export default function PublicStreamCard({ title, channel, sharePath, className }: Props) {
  return (
    <section className={className ? `card ${className}` : 'card'} id="ao-vivo" aria-labelledby="t-live">
      <h2 id="t-live"><Radio size={18} aria-hidden /> Assistir ao vivo</h2>
      <PublicStream channel={channel} />
      {channel && <ShareStream title={title} live={channel.status === 'live'} path={sharePath} />}
      <p className="small dim">Somente espectadores — este player não envia comandos ao console.</p>
    </section>
  );
}
