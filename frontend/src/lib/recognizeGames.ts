export type RecognitionGame = { game_id: string; title: string };
export type RecognitionResult = { ok: boolean; state: string | null; message: string; data: Record<string, unknown> };
export type RecognitionProgress = RecognitionGame & { state: 'queued' | 'running' | 'saved' | 'failed'; message: string };
type Ports = {
  token: (game: RecognitionGame) => string;
  start: (game: RecognitionGame, token: string) => Promise<RecognitionResult>;
  poll: () => Promise<RecognitionResult>;
  save: (game: RecognitionGame, token: string, result: RecognitionResult) => Promise<void>;
  progress: (rows: RecognitionProgress[]) => void;
  wait: () => Promise<void>;
  stopped: () => boolean;
};

/** Um jogo por vez, persistido antes do próximo. Só ausência comprovada permite continuar. */
export async function recognizeGames(games: RecognitionGame[], ports: Ports): Promise<RecognitionProgress[]> {
  const rows: RecognitionProgress[] = games.map(game => ({ ...game, state: 'queued', message: 'Aguardando' }));
  const emit = () => ports.progress(rows.map(row => ({ ...row })));
  emit();
  let halted = false;
  for (const row of rows) {
    if (halted || ports.stopped()) {
      row.state = 'failed'; row.message = 'Não executado: fila interrompida. Confira o console antes de repetir.';
      emit(); continue;
    }
    row.state = 'running'; row.message = 'Iniciando'; emit();
    try {
      const token = ports.token(row);
      let result = await ports.start(row, token);
      const deadline = Date.now() + 10 * 60_000;
      while (result.state === 'connecting') {
        if (ports.stopped()) throw new Error('Acompanhamento interrompido.');
        if (Date.now() >= deadline) throw new Error('Prazo de acompanhamento esgotado. Confira o console.');
        row.message = result.message; emit();
        await ports.wait();
        result = await ports.poll();
      }
      if (ports.stopped()) throw new Error('Acompanhamento interrompido.');
      if (!result.ok) {
        row.state = 'failed'; row.message = result.message;
        halted = result.data.safe_to_continue !== true || result.data.game_id !== row.game_id
          || result.data.recognition_token !== token;
      } else {
        if (result.data.game_id !== row.game_id || result.data.recognition_token !== token || result.data.closed !== true)
          throw new Error('Resultado não corresponde ao jogo desta execução.');
        await ports.save(row, token, result);
        row.state = 'saved'; row.message = 'Reconhecido e salvo';
      }
    } catch (error) {
      row.state = 'failed'; row.message = error instanceof Error ? error.message : 'Falha no reconhecimento.';
      halted = true;
    }
    emit();
  }
  return rows;
}
