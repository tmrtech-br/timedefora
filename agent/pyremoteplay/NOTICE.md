# pyremoteplay — cópia modificada pelo LocaPlay

## Alterações (16/12/2026, F1.1)
- `controller.py`: `set_sticks` publica os quatro eixos sob um único lock e notifica o worker uma vez.
- Eventos de botão serializados com seu histórico; com a flag local de controles robustos,
  o worker reenvia o histórico atual após 50/100/200 ms da última borda, sem criar timers por toque.
- Testes usam transporte simulado; licença GPL-3.0 e limites do protocolo preservados.

Baseado em **pyremoteplay 0.7.6** (© ktnrg45, https://github.com/ktnrg45/pyremoteplay), licenciado sob a
**GNU General Public License v3.0** (texto completo em `LICENSE`). O projeto original foi arquivado pelo autor.
Esta cópia continua sob a GPL-3.0; o histórico completo das alterações está no git deste repositório
(o primeiro commit desta pasta é a cópia fiel do pacote publicado).

## Alterações (23/11/2026)
- Removidos: interface gráfica (`gui/`) e leitura de controle físico por pygame (`gamepad/`) — não usados pelo agente.
- `ddp.py`: `netifaces` (sem pacote para Python 3.11+ no Windows) trocado por `psutil`; broadcast calculado pela máscara.
- `device.py`: removida a busca de capa/nome na PlayStation Store (dependia do pacote abandonado `pyps4-2ndscreen`
  e fazia chamada externa a cada mudança de estado). O código do jogo em execução continua em `app_id`.
- `session.py`: compatível com `pyee` 9+ (`ExecutorEventEmitter` mudou de módulo).
- `receiver/__init__.py`: compatível com PyAV 14+ (enums renomeados `LOW_DELAY`→`low_delay` etc.; layout de áudio
  como texto no reamostrador). Sem isso o decodificador de vídeo não abria e o áudio saía em formato errado.
- `profile.py`: `Profiles.save()` passa a respeitar `set_default_path()` (antes gravava sempre em `~/.pyremoteplay`).

Validado sem console (testes em `agent/tests/test_direct.py` e verificações de protocolo/criptografia).
A validação com PS4/PS5 reais está pendente.

## Alterações (01/12/2026, BUG-003b)
- `controller.py`: cópia dos eixos sob lock antes da serialização; serialização de envios de estado;
  estado/horário confirmados somente após envio bem-sucedido; reenvio do mesmo estado após 200 ms
  (intervalo máximo já existente). Hook opcional recebe apenas o instante monotônico de envio para métricas locais.
- Não altera eventos de botão, licença GPL-3.0, protocolo ou limites dos analógicos. O semáforo e o intervalo
  mínimo anterior permanecem sem alteração; a investigação e os testes estão em `docs/BUG-003b.md`.

## Alterações (05/12/2026, MEL-0092)
- `fec.py`: implementação própria do projeto LocaPlay, criada no MEL-0092, sob GPL-3.0-only;
  não proveniente do pyremoteplay upstream. Decodificador Cauchy em GF(256), compatível com
  o contrato FEC estudado no chiaki-ng e no Jerasure, sem copiar código dessas bibliotecas.
- `av.py`: integração da recuperação FEC de vídeo, incluindo padding e prefixo de unidade,
  fechamento com unidades suficientes, configuração e contadores. Caminho de áudio preservado.
- MEL-0092 etapa 2: `av.py` notifica perda confirmada apenas apos montagem/FEC,
  incluindo lacunas entre quadros. Nao altera matriz, recuperacao nem prazo FEC.
  O pedido IDR e seu limitador ficam no adaptador consoleagent, sem codigo copiado
  de videoreceiver.c do chiaki-ng (consultado como referencia de comportamento).

## Alterações (08/12/2026, BUG-0107)
- `session.py`: registra quem parou a sessão, o erro e a queda da conexão de controle (antes só em debug).
- `controller.py`: o mesmo erro da thread de envio é registrado uma vez e contado; `button()` devolve
  `False` quando nada foi enviado. Não altera protocolo nem o que é enviado ao console.
