# Card #341 — correção após revisão independente do PR #445

Data: 15/12/2026. Sessão: `orca_session_id:8b333a01-e5b3-4a83-a51e-841407d6c1de`.
Branch: `orca/fix-card341-dtls`. Revisão atendida: `E:/LocadoraOnline/_orchestrator/reports/revisao_card341.md`, referente a 5a63fa55.

## Correção

O bloqueador estava correto: o pin cryptography 51.0.1 não respeitava `backend/requirements.txt:8` (`>=43,<47`). A validação anterior apenas do agente foi insuficiente para o comando conjunto da CI.

`agent/requirements.txt:10` agora fixa **cryptography 46.0.7**, patch mais recente da série 46 listado pelo índice consultado, e linha 21 fixa **pyOpenSSL 25.3.0**. O METADATA deste pyOpenSSL exige `cryptography>=45.0.7,<47`; o aiortc 1.17.0 exige cryptography >=44 e pyOpenSSL >=25. A interseção contém 46.0.7 e também respeita `installer/requirements-installer.txt:1` (`>=44,<47`). Nenhum limite do backend foi alterado.

Mantidos aiortc 1.17.0, PyAV 18.1.1, aioice 0.15.1 e pylibsrtp 1.1.0. Mantida integralmente a adaptação auditada a DTLS 1.2 em `agent/consoleagent/dtls_compat.py`, inclusive certificado, fingerprint e SRTP. O teste do instalador foi alinhado aos novos pins; sua comparação integral com o arquivo canônico permanece.

## Resolução e pip check

Todos os ambientes estão neste worktree; nenhum pacote de produção foi alterado. A filtragem de vgamepad/pycaw é a mesma de `.github/workflows/ci.yml`, para não instalar drivers. As linhas WinRT condicionais foram mantidas e instaladas no Windows; no runner Linux são ignoradas pelos próprios marcadores.

1. Agente isolado (`.venv-card341`): instalação de `agent/requirements.txt` filtrado apenas por `^(vgamepad|pycaw)`; `python -m pip check` → **No broken requirements found.**
2. Backend isolado, ambiente novo (`.venv-card341-combined`): `python -m pip install -r backend/requirements-dev.txt`; `python -m pip check` → **No broken requirements found.**
3. No segundo ambiente, instalação conjunta equivalente à CI: `python -m pip install -r backend/requirements-dev.txt -r output/card341-agent-ci.txt`; `python -m pip check` → **No broken requirements found.**

Versões efetivamente carregadas no conjunto final: cryptography 46.0.7, pyOpenSSL 25.3.0, aiortc 1.17.0, av 18.1.1, opentelemetry-api 1.45.3. O teto adicional `opentelemetry-api<1.46` do backend foi respeitado pelo resolvedor. Não houve outro conflito nos conjuntos instalados. A execução remota Linux é verificação adicional, sem alegar que pip check no Windows substitui CI.

## Evidência vermelha sem a correção: pilha original

Antes de substituir as dependências do ambiente de teste, foi executado o teste real existente com `ensure_dtls12` substituído por no-op **somente no processo Python de diagnóstico**. Não houve edição de código para produzir o negativo, nem remoção/relaxamento de asserções. Este teste usa dois peers locais, vídeo sintético e nenhum endpoint externo.

Pilha: cryptography 51.0.1, pyOpenSSL 26.5.1, aiortc 1.17.0, OpenSSL 4.1.1. Comando pelo stdin de `.venv-card341/Scripts/python.exe -B -`, com `PYTHONPATH=agent`:

```python
import sys, pytest
import consoleagent.dtls_compat as dtls
dtls.ensure_dtls12 = lambda: None
sys.exit(pytest.main([
    'agent/tests/test_dtls_compat.py::test_local_video_completes_dtls12_and_receives_frame[False]',
    '-q', '--tb=short', '--disable-warnings',
]))
```

Saída relevante capturada em `output/card341-negative-openssl4.txt` (copiada literalmente):

```text
F                                                                        [100%]
================================== FAILURES ===================================
_________ test_local_video_completes_dtls12_and_receives_frame[False] _________
agent\tests\test_dtls_compat.py:90: in test_local_video_completes_dtls12_and_receives_frame
    frame = await asyncio.wait_for(frame_received, 12)
E   TimeoutError
=========================== short test summary info ===========================
FAILED agent/tests/test_dtls_compat.py::test_local_video_completes_dtls12_and_receives_frame[False]
1 failed in 13.08s
```

O trecho omite apenas os frames intermediários do asyncio e o aviso de configuração de pytest-asyncio; não altera o erro nem o resumo.

## Pilha compatível: limite da reprodução e negativo determinístico

Com cryptography 46.0.7 / pyOpenSSL 25.3.0, o OpenSSL carregado é **3.5.6 (7 Apr 2026)**. **Esta combinação não reproduz o travamento de vídeo sem a correção**: a fumaça local já negocia DTLS 1.2 e entrega o primeiro frame. A limitação explícita permanece para estabelecer o contrato e proteger contra a regressão da pilha mais nova.

No mesmo processo negativo, foram executados o teste do limitador e a fumaça, com `dtls.ensure_dtls12 = lambda: None`. Assim se comprova que a remoção da adaptação continua detectada deterministicamente mesmo quando a pilha não reproduz o travamento.

Comando: o script anterior, acrescentando como primeiro item de pytest `agent/tests/test_dtls_compat.py::test_context_limit_preserves_factory_and_is_idempotent`. Saída relevante em `output/card341-negative-compatible-final.txt`:

```text
cryptography: 46.0.7 pyOpenSSL: 25.3.0 OpenSSL: OpenSSL 3.5.6 7 Apr 2026
F.                                                                       [100%]
================================== FAILURES ===================================
___________ test_context_limit_preserves_factory_and_is_idempotent ____________
agent\tests\test_dtls_compat.py:26: in test_context_limit_preserves_factory_and_is_idempotent
    context.set_max_proto_version.assert_called_once_with(0xFEFD)
E   AssertionError: Expected 'set_max_proto_version' to be called once. Called 0 times.
=========================== short test summary info ===========================
FAILED agent/tests/test_dtls_compat.py::test_context_limit_preserves_factory_and_is_idempotent
1 failed, 1 passed in 1.19s
```

O processo subsequente carregou a implementação normal; nenhum no-op permanece em arquivo ou ambiente de serviço.

## Verificação positiva com a pilha final

Com `PYTHONPATH=agent`, `.venv-card341/Scripts/python.exe -m pytest` sobre:

```text
agent/tests/test_dtls_compat.py
agent/tests/test_direct.py
agent/tests/test_video_diagnostics.py
agent/tests/test_h264_main.py
agent/tests/test_turn_offer.py
agent/tests/test_send_diagnostics.py
agent/tests/test_video_frame_driven.py
installer/tests/test_media_requirements.py
```

Opções: `-q --tb=short --disable-warnings`. Resultado: **91 passed, 11 warnings in 6.30s**. Inclui primeiro frame 640x480, protocolo DTLS 1.2 e rejeição real de fingerprint adulterado. Os avisos são de depreciação/configuração, não falhas mascaradas.

No ambiente **combinado backend+agente**, executados novamente `agent/tests/test_dtls_compat.py` e `installer/tests/test_media_requirements.py`: **7 passed in 6.67s**. `git diff --check` também aprovado.

## Limites e observação de escopo

Não houve reinício, acesso Sony, teste gráfico ou em console físico, alteração de banco, labels ou merge. A revisão e a validação real permanecem independentes.

A busca adicional de call sites encontrou `SpectatorHub.answer`, que antes criava outro peer sem inicializar a compatibilidade DTLS; a revisão seguinte solicitou corrigir esse caminho no mesmo PR. O ajuste e sua evidência estão registrados abaixo.

O CI novo será vinculado ao commit no PR #445 após o push; a CI antiga 49526974484 permanece como evidência do conflito corrigido, não como validação deste ajuste.

## Ajuste da revisão R2: inicialização independente do espectador

`SpectatorHub.answer` agora chama `ensure_dtls12()` depois das validações de acesso e antes de alocar fontes, filas ou o peer. Isso preserva a garantia mesmo quando nenhum jogador criou peer no processo e evita criar recursos se a versão do aiortc não for auditada. Nenhuma outra regra de espectadores foi alterada.

A busca `rg -n 'RTCPeerConnection\(' agent -g '*.py' -g '!test*' -g '!benchmark*'` encontrou somente os pontos de produção em `consoleagent/webrtc.py` e `consoleagent/spectators.py`: o primeiro continua passando por `_require`, e o segundo agora inicializa diretamente a mesma adaptação idempotente.

Novo teste `test_spectator_initializes_dtls_before_its_first_peer`, em `agent/tests/test_dtls_compat.py`, desfaz a instalação global anterior para simular processo novo e observa o estado do adaptador no instante de construção do peer. Após a oferta, valida entrega de frame sintético 320x180 e protocolo DTLS 1.2 por loopback, sem jogador, Sony, navegador ou hardware real.

Antes da alteração de produção, a execução desse teste falhou:

```text
____________ test_spectator_initializes_dtls_before_its_first_peer ____________
agent\tests\test_dtls_compat.py:139: in test_spectator_initializes_dtls_before_its_first_peer
    assert initialized == [True]  # Deve estar aplicado antes do construtor.
E   assert [False] == [True]
FAILED agent/tests/test_dtls_compat.py::test_spectator_initializes_dtls_before_its_first_peer
1 failed in 1.19s
```

Após a correção, no ambiente combinado backend+agente: `PYTHONPATH=agent`, `python -m pytest agent/tests/test_dtls_compat.py agent/tests/test_direct.py agent/tests/test_spectator_lease.py agent/tests/test_spectator_overlay.py agent/tests/test_card323_spectator_policy.py tests/test_mel0133.py -q --tb=short --disable-warnings` → **82 passed, 61 warnings in 5.68s**. Inclui teste real de vídeo/revogação/isolamento de espectadores. `git diff --check` aprovado. O teste novo está no diretório já coletado pelo CI unitário.

## Alinhamento do inventário de declarações diretas

A falha de CI em `test_direct_dependency_declarations_are_complete` foi reproduzida localmente antes da alteração: **1 failed in 0.23s**, divergência no índice 7 (`cryptography==46.0.7` versus `cryptography>=42`) e quatro itens adicionais. O teste compara integralmente e em ordem as declarações de `agent/requirements.txt` com `direct_requirements` de `docs/MEL-0068-f2e10-inventario.json`.

Atualizados somente os dados desse inventário (pin cryptography e inclusões pyOpenSSL, aioice, pylibsrtp e av) e a tabela correspondente em `docs/MEL-0068-f2e10-licencas.md`. Preservados hashes de licenças, avisos e estados de revisão do artefato; nenhuma alteração de lógica ou asserção dos testes.

No ambiente combinado, `PYTHONPATH=agent`, `python -m pytest agent/tests/test_ps5_notices_f2e10.py agent/tests/test_dtls_compat.py installer/tests/test_media_requirements.py -q --tb=short --disable-warnings` → **13 passed in 1.22s**. A suíte verifica inventário integral, hashes de textos, links, DTLS, vídeo sintético e requisitos do instalador. `git diff --check` aprovado.
