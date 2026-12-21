# MEL-0068 fase 2, etapa 10 — inventário e avisos

Registro técnico sobre o código presente, sem parecer jurídico. A revisão por
advogado antes de liberar a clientes permanece pendente. Este documento e a
verificação automatizada não atestam conformidade nem autorizam publicação.

## Código incorporado e origem

O inventário legível por máquina é
[`MEL-0068-f2e10-inventario.json`](MEL-0068-f2e10-inventario.json).
Ele enumera todos os módulos Python de `agent/remoteplay` e de
`agent/pyremoteplay`, a fixture de referência, os avisos, os textos de licença
e todas as declarações diretas de `agent/requirements.txt`. É um inventário
do código-fonte, não uma SBOM de um instalador ou ambiente resolvido.

| Código local | Origem e alterações locais |
|---|---|
| `agent/remoteplay/remote/{rudp,holepunch,stun,control_probe}.py` | Implementação Python parcial do transporte, sondagem e travessia NAT estudados em `lib/src/remote/{rudp.c,rudpsendbuffer.c,holepunch.c,stun.h}` do chiaki-ng; não é cópia integral do executável. |
| `agent/remoteplay/psn/{oauth,devices,session_manager,negotiation}.py` | Login, descoberta, criação/exclusão e negociação PSN; fontes estudadas incluem `gui/src/psntoken.cpp` e `lib/src/remote/holepunch.c`. |
| `agent/remoteplay/psn/{profiles,registration,play_session}.py` | Adaptação PS4/PS5: tabelas/perfis, registro, caminhos, criptografia, contadores de controle e identificação de sessão; referência em `lib/src/{rpcrypt,regist,ctrl,session}.c`. |
| Demais módulos de `agent/remoteplay/psn` | Integração local de conta/cofre, vínculo autorizado, exclusão operacional, limpeza, mídia e proteção de logs. Mantêm os avisos AGPL; a enumeração completa fica no inventário. |
| `agent/remoteplay/media` | Integração H.264/WebRTC e controle; `idr.py` registra o pedido IDR estudado em `lib/src/streamconnection.c` e recuperação em `videoreceiver.c`. |
| `agent/tests/fixtures/chiaki_psn_43728af.json` | Vetores públicos de tabelas/constantes e nonce sintético, não captura de console real. |
| `agent/pyremoteplay` | Cópia modificada de pyremoteplay 0.7.6, © ktnrg45; GPL conforme aviso existente. Remoção de GUI/controle físico, adaptações de rede, mídia, perfil e concorrência documentadas no NOTICE e histórico git. Inclui tabelas, criptografia e transporte reutilizados pelo PSN nativo. |

A revisão fixa registrada para o núcleo PS5 é
`43728af2e639fecb8a7af1cd68c29820a40de973` do chiaki-ng. As referências
anteriores de transporte/IDR não têm revisão individual comprovada pelo aviso
existente; não se presume que toda derivação veio desse mesmo commit.
Fontes e titulares originais permanecem conforme os avisos preservados:

- [Aviso Remote Play](../agent/remoteplay/NOTICE.md).
- [Referência fixa chiaki-ng](../agent/remoteplay/psn/reference/README.md).
- [AGPL e permissão adicional OpenSSL, texto integral](../agent/remoteplay/psn/reference/COPYING.chiaki-ng).
- [Aviso e alterações pyremoteplay](../agent/pyremoteplay/NOTICE.md) e
  [GPL integral](../agent/pyremoteplay/LICENSE).

Os módulos `remoteplay` declaram `AGPL-3.0-only`. A referência chiaki-ng
registra `LicenseRef-AGPL-3.0-only-OpenSSL`; seu COPYING inclui a permissão
adicional da seção 7. Preservar esse texto literalmente. A permissão não é
uma licença geral para todas as dependências nem altera os avisos GPL de
pyremoteplay. Marcas Sony/PlayStation pertencem aos respectivos titulares;
não há afiliação ou certificação declarada.

## Dependências e pacote a revisar

As declarações exatas e os marcadores Windows constam do inventário. Nenhuma
versão instalada ou licença de wheel foi inferida dos limites `>=`.

| Área | Dependências diretas declaradas |
|---|---|
| API/rede | fastapi, uvicorn, httpx, requests, aiohttp |
| Criptografia/protocolo | cryptography (51.0.1), pyOpenSSL (26.5.1), pycryptodomex, protobuf, pyee, psutil |
| WebRTC/mídia/captura | aiortc (1.17.0), aioice (0.15.1), pylibsrtp (1.1.0), av/PyAV (18.1.1), numpy, pillow, mss, soundcard |
| Integração Windows | pycaw, vgamepad e os sete pacotes winrt declarados |

Também revisar no artefato efetivamente entregue: Python e seu OpenSSL,
OpenSSL eventualmente incorporado por cryptography/aiortc, PyAV/FFmpeg e
demais dependências transitivas, runtimes Windows, ViGEmBus e executável
chiaki-ng quando distribuídos. Presença e versões desses componentes no
instalador ainda não foram verificadas nesta etapa. Backend e frontend têm
manifestos próprios (`backend/requirements.txt`, `frontend/package-lock.json`)
e entram na análise de composição; este inventário não os licencia novamente.

Antes de liberar a clientes, o responsável pela entrega e o advogado devem:

1. Identificar o commit entregue, resolver versões e hashes dos pacotes/binaries
   reais, conferir licenças, copyrights, permissões e avisos transitivos.
2. Avaliar a composição AGPL/GPL com agente, backend e frontend, distribuição
   e uso em rede, inclusive eventual oferta de código correspondente.
3. Definir e verificar a entrega do código correspondente aplicável, alterações,
   scripts e instruções de construção/instalação; conferir se reproduz o pacote.
4. Incluir e conferir estes avisos, textos integrais e avisos das dependências
   no pacote. O teste do repositório não verifica um instalador futuro.
5. Registrar a decisão e a evidência pública saneada no registro do piloto.
   Direitos de uso de jogos, contas e serviço exigem análise separada.

## Verificação local

Em `agent/`, com o Python do ambiente de testes que contém pytest:
`python -m pytest tests/test_ps5_notices_f2e10.py -q`.
O teste não conecta à PSN nem a banco: confere arquivos, enumeração de módulos,
SPDX, declarações diretas e integridade dos textos de licença por SHA-256.
Não valida interpretação jurídica, pacote instalado ou QA físico.
