/* Card 475: aviso ao jogador de que a sessão será encerrada porque o pagamento foi devolvido. */
export default function ForcedEndBanner({ secondsLeft, cause }: { secondsLeft: number; cause?: string | null }) {
  const reason = cause === 'chargeback' ? 'O pagamento desta reserva foi revertido.' : 'O pagamento desta reserva foi estornado.';
  return (
    <div className="forced-end">
      <div role="alert"><b>Sua sessão será encerrada</b><span>{reason} Salve seu progresso agora.</span></div>
      <span className="forced-end-count" aria-hidden="true">{`${Math.floor(secondsLeft / 60)}:${String(secondsLeft % 60).padStart(2, '0')}`}</span>
    </div>
  );
}
