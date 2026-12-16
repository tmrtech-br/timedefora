# Fixture Chrome desktop — card #364

`chrome_desktop_representative.sdp` deriva de `FIXTURES['chrome_desktop']`
em `_orchestrator/reports/inv_D_fixtures/fixtures_sdp.py`, recebido na revisão
independente do PR #470. Esse arquivo identifica as ofertas como **reconstruídas,
não capturadas**, a partir de composições públicas conhecidas. Endereços,
fingerprint e credenciais ICE são sintéticos.

A fixture cobre a oferta multiperfil representativa: Baseline, Constrained
Baseline, Main e High; modos de packetization 0/1 e assimetria. O teste verifica
negociação Main `4d001f` → `4d0028` no payload 127 e rejeição explícita de 1080p60.
Uma captura de SDP real de dispositivo permanece pendente; não se apresenta esta
fixture como captura real nem como comprovação de sessão em hardware.
