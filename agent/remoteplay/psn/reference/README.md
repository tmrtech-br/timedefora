# Referência MEL-0068

chiaki-ng: **43728af2e639fecb8a7af1cd68c29820a40de973**.
https://github.com/chiaki-ng/chiaki-ng/tree/43728af2e639fecb8a7af1cd68c29820a40de973

Fontes consultadas, sob `LicenseRef-AGPL-3.0-only-OpenSSL`:

- `lib/src/rpcrypt.c`: `chiaki_rpcrypt_init_regist_psn`,
  `chiaki_rpcrypt_aeropause_psn`, `bright_ambassador`, geração de IV.
- `lib/src/regist.c`: `chiaki_regist_request_payload_format`, campos PS5.
- `lib/src/ctrl.c`: `ctrl_connect`, H.264=1 little-endian cifrado no contador 4,
  avanço adicional do contador local PS5/RUDP (próximo envio: 6), PadProcNo=3.
- `lib/src/session.c`: versão PS5 1.0, caminhos init/ctrl.
- `ctrl_message_received_session_id`/`ctrl_message_set_fallback_session_id` (`ctrl.c`) e `session.c`: ID inválido ou ausente usa substituto, inclusive no PS5; permanece a validação alfanumérica de 24..79 caracteres.
- `lib/src/remote/holepunch.c`: sinalização já incorporada no agente.

`tests/fixtures/chiaki_psn_43728af.json` preserva as colunas públicas 1 e 8
das tabelas de registro, primeiros 16 bytes das tabelas de autenticação
(nonce sintético 00..0f) e constantes HMAC dessa revisão. Não contém credenciais.
Os testes usam AES-CFB/HMAC diretamente, sem chamar os helpers sob teste
para produzir a resposta esperada. Não são capturas de um PS5 real.

Aviso SPDX original preservado acima; licença completa e permissão adicional
OpenSSL em `COPYING.chiaki-ng`. Os avisos AGPL dos módulos PSN e a GPL da
biblioteca `pyremoteplay` permanecem. Revisão de licença é pendência de liberação.

HIPÓTESE: a composição destes protocolos com o transporte incorporado funciona
no firmware/rede da bancada. Os testes offline não comprovam PSN, NAT, vídeo,
áudio ou efeito de controle no console físico. Backend continua recusando PS5.
