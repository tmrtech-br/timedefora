# MEL-0012 / PR #387 — compatibilidade da captura diagnóstica

Sessão `6107aec9-d8c5-4a69-a100-e43efdc6ad8f`; tarefa `task_fe8054bb07f1`; branch `orca/mel0012-impl`; base `b84296e`. Ajuste solicitado pelo coordenador após falha de CI. Nenhum teste existente foi alterado ou afrouxado.

## Causa e correção

`agent/consoleagent/links.py:796`, `DirectLink.frame`: o acesso direto ao atributo novo `receiver.diagnostic_video` quebrava receivers legados/fakes que só fornecem `latest_video`. O fallback com `getattr` usa a saída legada somente se o atributo diagnóstico estiver ausente. Se `diagnostic_video` existir com valor `None`, a captura continua indisponível; se tiver quadro privado, esse quadro prevalece sobre `latest_video`.

O fallback está limitado à API diagnóstica `frame()`. Não modifica `video_frame()`, `set_video_output_blocked`, filas H264, sincronização com o decoder ou fences de geração/track/transporte. O receiver nativo atual sempre possui `diagnostic_video`; portanto não passa a recuperar imagem de saída quando bloqueado.

`agent/tests/test_screen_guard.py:501`, `test_diagnostic_capture_legacy_fallback_preserves_explicit_none`: três cenários sintéticos verificam atributo ausente, `None` explícito e captura privada diferente da saída. Dispositivo, rede e banco não participam desses casos.

## Vermelho e verde

Os caminhos informados como `backend/test_bug0068_connection.py` e `backend/test_ps5_psn_post_merge.py` correspondem, neste checkout, a `agent/tests/test_bug0068_connection.py` e `agent/tests/test_ps5_psn_post_merge.py`.

Antes da correção, com `PYTHONPATH=backend;agent`:

- As duas suítes solicitadas: **5 falhas / 37 passaram**, reproduzindo exatamente os cinco `AttributeError` informados no despacho.
- Teste novo filtrado por `diagnostic_capture_legacy`: **1 falha / 2 passaram**; o caso legado ausente reproduziu o erro e os casos `None`/captura privada já preservavam o comportamento correto.

Depois da correção, no `.venv` exclusivo deste worktree, com o mesmo `PYTHONPATH`:

```text
.venv/Scripts/python -m pytest agent/tests/test_bug0068_connection.py agent/tests/test_ps5_psn_post_merge.py agent/tests/test_screen_guard.py agent/tests/test_video_frame_driven.py agent/tests/test_h264_repasse.py agent/tests/test_audio_latency.py -q --tb=short
235 passaram em 39,26 s

.venv/Scripts/python -m pytest backend/unit_tests/test_profile_guard_f3b_unit.py backend/unit_tests/test_profile_recovery_f4_unit.py backend/unit_tests/test_profile_identity_chain.py backend/unit_tests/test_voluntary_end_recovery.py -q --tb=short
52 passaram em 9,17 s
```

Total: **287 testes passaram**, sem exclusões nesses comandos. `git diff --check` e `pip check` passaram. Dependências backend foram instaladas somente no `.venv` local; `pyopenssl<26` compatibilizou a restrição de cryptography do backend. Nenhum arquivo de requisitos foi alterado.

## Handoff

Commit e push na branch existente autorizados no despacho; hash informado no retorno do worker. Não foi aberto outro PR. O CI remoto após push fica para acompanhamento do coordenador, assim como aprovação independente e QA já pendentes do MEL-0012. Não houve deploy, reinício, carga, banco, hardware ou acesso ao Trello; nenhum código financeiro foi alterado.
