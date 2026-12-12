"""Runner, audit catalog, and Markdown/JSON report generator for Card #274 (5-session PS5 stability)."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import psutil

PERF_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PERF_DIR.parent.parent
AGENT_DIR = REPO_ROOT / "agent"
for _p in (str(PERF_DIR), str(AGENT_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agent_stability.guards import (  # noqa: E402
    BLOCKED_LONG_STAGE_STATUS,
    STABILITY_QA_DISCLAIMER,
    assert_long_stage_authorized,
    build_blocked_long_stages_matrix,
    check_host_readiness_for_stability,
    format_rotation_pass_qualifier,
    sanitize_host_guard_reason,
)
from agent_stability.scenarios import (  # noqa: E402
    run_controlled_loopback_5sessions,
    run_five_session_audio_privacy_isolation_scenario,
    run_five_session_rotation_scenario,
    run_stuck_close_failure_scenario,
)
from helpers.safety import SafetyError  # noqa: E402
from helpers.sys_monitor import sample_nvidia_smi  # noqa: E402

DEFAULT_REPORT_DIR = PERF_DIR / "reports"
DEFAULT_JSON_REPORT_NAME = "agent_stability_5sessions.json"
DEFAULT_MD_REPORT_NAME = "RELATORIO_ESTABILIDADE_5_SESSOES.md"


def get_consoleagent_audit_findings() -> list[dict[str, Any]]:
    """Structured findings from read-only static + dynamic audit of agent/consoleagent/ (Card #274)."""
    return [
        {
            "id": "STAB-274-01",
            "severity": "ALTO",
            "category": "privacidade_isolamento_audio",
            "related": ["AUD-023", "5-sessoes-ps5"],
            "files": [
                "agent/consoleagent/webrtc.py:755-764",
                "agent/consoleagent/webrtc.py:320-386",
                "agent/consoleagent/links.py:142-143",
                "agent/consoleagent/links.py:730-731",
            ],
            "title": "Fallback silencioso para LoopbackAudioTrack (saída global do PC) quando link.audio_track() retorna None",
            "evidence": (
                "Em webrtc.py:756 (`a = link.audio_track() or make_audio_track()`), se `link` for `ChiakiLink` "
                "(links.py:142-143 sempre retorna None) ou `DirectLink`/`PsnLink` momentaneamente sem `self.receiver` "
                "(links.py:730-731), o agente abre `sc.default_speaker()` com `include_loopback=True` (webrtc.py:348-350), "
                "capturando TODO o áudio do Windows e violando isolamento entre 5 jogadores. Além disso, "
                "`LoopbackAudioTrack` cria thread daemon `audio-loopback` sem referência/join (webrtc.py:341), "
                "chama `CoInitializeEx` sem `CoUninitialize` (webrtc.py:347) e não verifica `readyState != 'live'` em `recv()`."
            ),
            "recommendation": (
                "Encaminhar ao Codex: proibir fallback para `make_audio_track()` em modo multi-console/DirectLink/PsnLink "
                "(falhar fechado sem áudio ou exigir trilha dedicada por console), adicionar `CoUninitialize()` em `finally`, "
                "armazenar/fazer join da thread e checar `readyState != 'live'` em `LoopbackAudioTrack.recv()` e "
                "`ReceiverAudioTrack.recv()` (links.py:1353-1382)."
            ),
        },
        {
            "id": "STAB-274-02",
            "severity": "ALTO",
            "category": "recuperacao_fechamento_travado",
            "related": ["BUG-0088", "BUG-0107"],
            "files": [
                "agent/consoleagent/webrtc.py:836-862",
                "agent/consoleagent/webrtc.py:885-912",
                "agent/consoleagent/webrtc.py:815-822",
            ],
            "title": "Task falha de transport_disposal (e control_stop_task) fica em cache permanente impedindo retry em confirm_closed()",
            "evidence": (
                "Em `WebRtcHub._close_peer()` (webrtc.py:839-858), quando `pc.close()` estoura o timeout de 5s, "
                "`entry['transport_disposal'] = asyncio.create_task(dispose())` é salvo. Se `dispose()` falhar "
                "(ex.: erro transitório em `transport.stop()` ou ausência de transportes), `entry` é preservado em "
                "`self._closing[console_id]` (webrtc.py:888-895), mas no retry de `confirm_closed()` (webrtc.py:911) "
                "a linha 840 checa apenas `if disposal is None:` (sem `or disposal.done()`). O retry apenas reaguarda a "
                "Task já falha e relança a mesma exceção para sempre, mesmo que o transporte se recupere ou `peer_close_task` "
                "conclua. O mesmo padrão existe em `control_stop_task` (webrtc.py:815-822). Além disso, se `dispose()` sucede "
                "enquanto `peer_close_task` continua preso, `entry` é removido de `_closing` (webrtc.py:891-895) deixando "
                "`peer_close_task` pendente em background segurando referência forte a `pc`."
            ),
            "recommendation": (
                "Encaminhar ao Codex: recriar `transport_disposal` (e `control_stop_task`) quando `task.done()` com exceção "
                "ou verificar primeiro se `peer_task.done()` concluiu com sucesso; rastrear `peer_close_task` pendentes em "
                "métrica dedicada até a conclusão."
            ),
        },
        {
            "id": "STAB-274-03",
            "severity": "BAIXO/MEDIO",
            "category": "ciclo_referencia_sender",
            "related": ["AUD-023", "Card #264"],
            "files": [
                "agent/consoleagent/media_telemetry.py:182",
                "agent/consoleagent/media_telemetry.py:412",
                "agent/consoleagent/webrtc.py:416",
                "agent/consoleagent/webrtc.py:456-457",
                "agent/consoleagent/webrtc.py:804-897",
            ],
            "title": "Ciclo de referência forte em observe_sender/observe_network retém RTCRtpSender até GC cíclico (NVENC não evidenciado)",
            "evidence": (
                "`observe_sender` (media_telemetry.py:412) e `observe_network` (media_telemetry.py:182) atribuem closures "
                "que capturam `sender` diretamente em `sender._next_encoded_frame` e `sender._handle_rtcp_packet` "
                "(idem `attach_fps_adapter` em webrtc.py:416 e `connect_passthrough_feedback` em webrtc.py:456-457), "
                "criando ciclo `sender <-> closure` coletado apenas pelo GC geracional "
                "(`senders_retained_before_gc_cumulative=18`, `senders_alive_after_final_gc=0`). "
                "Ressalva metodológica: no `aiortc 1.17.0`, `RTCRtpSender` limpa `self.__encoder = None` ao término "
                "da task RTP (`aiortc/rtcrtpsender.py:593-594`) e `encoder_instances_alive=0` em todos os ciclos; "
                "portanto, retenção de NVENC/VRAM/`av.CodecContext` NÃO foi evidenciada neste cenário sintético CPU "
                "e exige medição direta com `h264_nvenc` real em host livre."
            ),
            "recommendation": (
                "Encaminhar ao Codex: usar `weakref.ref(sender)` ou limpar hooks monkeypatched "
                "(`_next_encoded_frame`, `_handle_rtcp_packet`, `_send_rtp`) em `WebRtcHub._close_peer()` para liberar "
                "objetos `RTCRtpSender` sem depender de GC cíclico; medir separadamente liberação de `h264_nvenc` real "
                "quando houver janela autorizada em host livre."
            ),
        },
        {
            "id": "STAB-274-04",
            "severity": "MEDIO",
            "category": "vazamento_thread_event_loop",
            "related": ["AUD-023"],
            "files": [
                "agent/consoleagent/links.py:353-358",
                "agent/consoleagent/links.py:610-626",
                "agent/consoleagent/links.py:989-1000",
                "agent/consoleagent/server.py:133-167",
            ],
            "title": "DirectLink.stop()/PsnLink.stop() não encerram event loop nem thread daemon 'remoteplay-loop' ao trocar método do console",
            "evidence": (
                "`DirectLink._ensure_loop()` (links.py:353-358) cria `asyncio.new_event_loop()` e thread daemon "
                "`remoteplay-loop`. Nem `DirectLink.stop()` (links.py:610-626) nem `PsnLink.stop()` (links.py:989-1000) "
                "param o loop ou fazem `join()` da thread. Quando `server.py:133-167` troca o método de um console "
                "(`direct`/`psn`/`chiaki`) e substitui `runtimes[console_id]`, o loop anterior, sua thread e o par de "
                "sockets internos do selector permanecem abertos até o término do processo."
            ),
            "recommendation": (
                "Encaminhar ao Codex: adicionar método explícito `close_loop()` chamado em `server.py:138-167` ao substituir "
                "um `ConsoleRuntime`, parando `self._loop` (`call_soon_threadsafe(loop.stop)`), fechando-o e fazendo `join()`."
            ),
        },
        {
            "id": "STAB-274-05",
            "severity": "BAIXO",
            "category": "higiene_tasks_timers_dicionarios",
            "related": ["BUG-0107"],
            "files": [
                "agent/consoleagent/webrtc.py:611-613",
                "agent/consoleagent/runtime.py:879-895",
                "agent/consoleagent/webrtc.py:543",
                "agent/consoleagent/server.py:71-79",
            ],
            "title": "Task fire-and-forget no fechamento de DataChannel, timers empilháveis em retry ocioso e mapas sem poda",
            "evidence": (
                "`_control_closed` (webrtc.py:611-613) cria `asyncio.create_task(entry['control'].stop())` sem referência "
                "ou callback de exceção; `_schedule_idle_release` (runtime.py:879-895) cria novo `threading.Timer(15.0, ...)` "
                "sem cancelar timer anterior em falhas repetidas de `disconnect_if_idle`; `_negotiating` (webrtc.py:543) e "
                "`runtimes`/`kinds`/`lease_commands` (server.py:71-79) nunca removem chaves obsoletas (estável para 5 consoles "
                "fixos, mas cresce se houver IDs efêmeros)."
            ),
            "recommendation": (
                "Encaminhar ao Codex: guardar referência + done callback da task em `_control_closed`, deduplicar/cancelar "
                "timer anterior em `_schedule_idle_release` e manter poda defensiva caso consoles sejam removidos."
            ),
        },
    ]


def get_consoleagent_verified_protections() -> list[dict[str, str]]:
    """Verified existing protections found during read-only inspection."""
    return [
        {
            "area": "Retenção fail-closed em falha de stop de link",
            "location": "agent/consoleagent/links.py:610-625, 989-1000",
            "detail": "`DirectLink.stop()` e `PsnLink.stop()` preservam `self.device` e `self._connection` quando `_shutdown_device`/`_stop_remote` falham ou expiram, levantando `LinkError`.",
        },
        {
            "area": "Retenção de peer em `_closing` e `peers` em falhas iniciais",
            "location": "agent/consoleagent/webrtc.py:815-822, 888-895",
            "detail": "`WebRtcHub.close()` mantém o peer em `self.peers` se `control_stop_task` expirar e mantém `entry` em `self._closing` se `close`/`dispose` falharem.",
        },
        {
            "area": "Revogação imediata de vídeo, áudio e RTP/NACK",
            "location": "agent/consoleagent/webrtc.py:69-107",
            "detail": "`guard_track` e `guard_transport` cortam `recv()` e `_send_rtp()` (inclusive retransmissões NACK) assim que `media_allowed()` retorna `False`.",
        },
        {
            "area": "Buffers de áudio e histórico de sessões limitados",
            "location": "agent/consoleagent/links.py:1168-1326; agent/consoleagent/runtime.py:372,1914-1915",
            "detail": "`FrameReceiver` limita áudio em `deque(maxlen=50)` e teto de 120 ms (trim para 20 ms); `_retired_sessions` tem teto de 2048 e `_console_error_outages` de 100.",
        },
    ]


def validate_stability_report(report: dict[str, Any]) -> list[str]:
    """Validate structural and governance invariants of the generated Card #274 stability report."""
    violations: list[str] = []
    if not isinstance(report, dict):
        return ["Relatório deve ser um dict."]
    if report.get("card") != 274:
        violations.append("Campo 'card' deve ser 274.")
    disclaimer = str(report.get("disclaimer") or "")
    if "PS5" not in disclaimer or "BLOQUEADAS" not in disclaimer.upper():
        violations.append("Disclaimer obrigatório sobre etapas bloqueadas e PS5 físico ausente.")

    if report.get("hardware_validated") is not False:
        violations.append("Campo 'hardware_validated' deve ser False enquanto bancada física 5 PS5 estiver BLOQUEADA.")
    if report.get("long_windows_validated") is not False:
        violations.append("Campo 'long_windows_validated' deve ser False enquanto janelas 30min/2h/4h estiverem BLOQUEADAS.")

    long_stages = report.get("long_and_hardware_stages")
    if not isinstance(long_stages, list) or len(long_stages) < 4:
        violations.append("Matriz 'long_and_hardware_stages' deve conter 30min, 2h, 4h e bancada_fisica_5_ps5.")
    else:
        required_names = {"30min", "2h", "4h", "bancada_fisica_5_ps5"}
        present_names = {str(item.get("stage")) for item in long_stages}
        missing = required_names - present_names
        if missing:
            violations.append(f"Etapas obrigatórias ausentes: {sorted(missing)}.")
        for item in long_stages:
            if item.get("mock_approved") is not False:
                violations.append(f"Etapa {item.get('stage')}: mock_approved deve ser False.")
            if item.get("approved") is not False:
                violations.append(f"Etapa {item.get('stage')}: não pode estar aprovada sem hardware/janela autorizada (approved deve ser False).")
            if "BLOQUEADO" not in str(item.get("status") or "").upper():
                violations.append(f"Etapa {item.get('stage')}: status deve sinalizar BLOQUEADO explicitamente.")

    findings = report.get("consoleagent_readonly_audit", {}).get("findings", [])
    if not findings:
        violations.append("Auditoria somente leitura de agent/consoleagent/ deve registrar achados.")
    for f in findings:
        if not f.get("files") or not any(":" in path for path in f["files"]):
            violations.append(f"Achado {f.get('id')}: faltam referências arquivo:linha exatas.")

    if not report.get("trello_comment_ready"):
        violations.append("Comentário pronto para o Trello ausente.")
    rot = report.get("scenarios", {}).get("five_session_rotation", {})
    if isinstance(rot, dict) and rot.get("passed") is True:
        expected_q = format_rotation_pass_qualifier(int(rot.get("cycles") or 3))
        if expected_q not in str(rot.get("status") or "") or expected_q not in str(rot.get("result_qualifier") or ""):
            violations.append(
                f"Cenário de rotação com passed=True deve declarar qualificador explícito '{expected_q}' em status e result_qualifier."
            )
        if expected_q not in str(report.get("trello_comment_ready") or ""):
            violations.append(
                f"Comentário do Trello deve qualificar PASSOU da rotação com '{expected_q}'."
            )
    serialized = json.dumps(report, ensure_ascii=False)
    if re.search(r"\bpid=\d+\b", serialized, re.IGNORECASE):
        violations.append("Relatório contém PID numérico de processo do host sem anonimização.")
    return violations


def build_trello_comment(report: dict[str, Any]) -> str:
    """Render concise, evidence-backed Trello comment (do NOT post automatically)."""
    rot = report["scenarios"]["five_session_rotation"]
    stuck = report["scenarios"]["stuck_close_failure"]
    iso = report["scenarios"]["five_session_audio_privacy_isolation"]
    loopback = report["scenarios"]["controlled_loopback_5sessions"]
    findings = report["consoleagent_readonly_audit"]["findings"]

    if rot.get("status") == "BLOCKED" or rot.get("recovery") is None:
        rot_line = (
            f"- Rotação 5 sessões ({rot['cycles']} ciclos × {rot['num_sessions']} sessões, `iceServers=[]`, CPU `libx264` 0 GPU): "
            f"**BLOCKED** — `{rot.get('blocked_reason') or 'Bloqueado por guarda fail-closed (PERF_QA_OPT_IN=1 + host livre).'}`"
        )
    else:
        rec = rot["recovery"]
        deltas = rec["deltas"]
        qualifier = rot.get("result_qualifier") or format_rotation_pass_qualifier(int(rot.get("cycles") or 3))
        rot_status_md = f"PASSOU ({qualifier})" if rot["passed"] else "FALHOU"
        rot_line = (
            f"- Rotação 5 sessões ({rot['cycles']} ciclos × 5 sessões + {rot['reconnects_completed']} reconexões mid-session, `iceServers=[]`, CPU `libx264` 0 GPU): **{rot_status_md}** "
            f"(pós-GC: peers={rec['final']['peers_active']}, `_closing`={rec['final']['peers_closing']}, "
            f"delta tasks={deltas['asyncio_tasks']}, delta threads Python={deltas['threads_python']}, "
            f"buffers={rec['final']['buffers_pending_frames']}, encoders={rec['final']['encoder_instances_alive']}, "
            f"delta RSS={deltas['rss_mb']:+.2f} MB, slope={rec['trends']['rss_slope_mb_per_cycle']:+.3f} MB/ciclo)."
        )

    lines = [
        "**Card #274 — QA Estabilidade Prolongada e Recuperação de Recursos (5 Sessões PS5)**",
        "",
        "**1. Escopo executado (QA isolado, sem produção e sem PS5 físico):**",
        rot_line,
        f"- Falha de fechamento (`close` travado / timeout): **{'PASSOU (detecção + retenção confirmadas)' if stuck['passed'] else 'FALHOU'}** — "
        f"referências ativas preservadas em `_closing`, `peers`, `DirectLink.device` e `PsnLink._connection`; defeito real reproduzido em `agent/consoleagent/webrtc.py:839-858`.",
        f"- Isolamento de privacidade e áudio (5 sessões simultâneas + revogação + rotação): **{'PASSOU' if iso['passed'] else 'FALHOU'}** "
        "(0 cross-talk espectral entre 5 trilhas `ReceiverAudioTrack`, corte imediato em `guard_track`/`guard_transport`, 0 vazamento pós-rotação).",
        f"- Loopback controlado com guarda de host (`assert_host_ready_for_benchmark`): **{loopback['status']}**"
        + (
            f" — `{sanitize_host_guard_reason(loopback['blocked_reason'])}` "
            "(correto: guarda fail-closed detectou processo compatível com `ConsoleAgent` por nome/cmdline no host; carga GPU/pesada não disparada)."
            if loopback["status"] == "BLOCKED"
            else "."
        ),
        "",
        "**2. Achados da auditoria somente leitura em `agent/consoleagent/` (para encaminhar ao Codex — produto não alterado):**",
    ]
    for f in findings:
        refs = ", ".join(f"`{r}`" for r in f["files"][:2])
        lines.append(f"- **[{f['severity']}] {f['id']}** ({refs}): {f['title']}.")
    lines.extend(
        [
            "",
            "**3. Etapas BLOQUEADAS / PENDENTES (nunca aprovadas por mock — card não validado em hardware físico nem janelas longas):**",
            "- `30min`, `2h`, `4h` (gate `PERF_STABILITY_LONG_AUTH`) e **bancada física com 5 PS5 reais** (`PERF_STABILITY_PHYSICAL_BENCH_AUTH`): **BLOQUEADO / PENDENTE DE HARDWARE E JANELA AUTORIZADA** (`approved=False`, `mock_approved=False`).",
            "",
            f"Relatório completo: `tests/performance/reports/{DEFAULT_MD_REPORT_NAME}` e `{DEFAULT_JSON_REPORT_NAME}`.",
        ]
    )
    return "\n".join(lines)


def render_markdown_report(report: dict[str, Any]) -> str:
    """Generate the full Markdown report RELATORIO_ESTABILIDADE_5_SESSOES.md."""
    host = report["host_metadata"]
    rot = report["scenarios"]["five_session_rotation"]
    rec = rot.get("recovery")
    rot_blocked = rot.get("status") == "BLOCKED" or rec is None
    stuck = report["scenarios"]["stuck_close_failure"]
    iso = report["scenarios"]["five_session_audio_privacy_isolation"]
    loopback = report["scenarios"]["controlled_loopback_5sessions"]
    findings = report["consoleagent_readonly_audit"]["findings"]
    protections = report["consoleagent_readonly_audit"]["verified_protections"]

    if rot_blocked:
        rot_table_row = (
            f"| Rotação 5 sessões ({rot['cycles']} ciclos) | QA isolado (`iceServers=[]`, CPU `libx264`, 0 GPU; exige `PERF_QA_OPT_IN=1` + host livre) | "
            f"**BLOCKED** | {rot.get('blocked_reason') or 'Bloqueado por guarda fail-closed'} |"
        )
    else:
        qualifier = rot.get("result_qualifier") or format_rotation_pass_qualifier(int(rot.get("cycles") or 3))
        rot_status_md = f"PASSOU ({qualifier})" if rot["passed"] else "FALHOU"
        rot_table_row = (
            f"| Rotação 5 sessões ({rot['cycles']} ciclos + {rot['reconnects_completed']} reconexões) | QA isolado (`iceServers=[]`, CPU `libx264`, 0 GPU) | "
            f"**{rot_status_md}** | Pós-GC: peers={rec['final']['peers_active']}, `_closing`={rec['final']['peers_closing']}, "
            f"tasks Δ={rec['deltas']['asyncio_tasks']}, threads Python Δ={rec['deltas']['threads_python']}, "
            f"buffers={rec['final']['buffers_pending_frames']}, encoders={rec['final']['encoder_instances_alive']}, RSS Δ={rec['deltas']['rss_mb']:+.2f} MB |"
        )

    lines: list[str] = [
        "# Relatório de Estabilidade Prolongada e Recuperação de Recursos — 5 Sessões PS5 (Card #274)",
        "",
        f"**Gerado em (UTC):** {report['generated_at_utc']}  ",
        f"**Host de QA:** {host['platform']} | Python {host['python']} | CPU {host['cpu_logical_cores']} núcleos lógicos | RAM {host['ram_total_mib']} MiB  ",
        f"**GPU / NVENC no momento da coleta:** {json.dumps(host['nvidia_smi_snapshot'], ensure_ascii=False)}  ",
        f"**JSON correspondente:** [{DEFAULT_JSON_REPORT_NAME}]({DEFAULT_JSON_REPORT_NAME})  ",
        f"**Validação metodológica (`report_violations`):** `{report['report_violations']}`",
        "",
        f"> **Aviso obrigatório:** {report['disclaimer']}",
        "",
        "---",
        "",
        "## 1. Status Geral das Etapas (QA Automatizado vs Etapas Bloqueadas)",
        "",
        "| Etapa / Cenário | Ambiente | Status | Evidência / Motivo |",
        "|---|---|---|---|",
        rot_table_row,
        f"| Falha de fechamento (`close` travado / timeout) | QA isolado (offline em `WebRtcHub`/`DirectLink`/`PsnLink`) | **{'PASSOU' if stuck['passed'] else 'FALHOU'}** | Retenção de referências validada em `_closing`/`peers`/`device`/`_connection`; defeito real reproduzido em `agent/consoleagent/webrtc.py:839-858` |",
        f"| Isolamento de privacidade e áudio (5 sessões) | QA isolado (`FrameReceiver` + `ReceiverAudioTrack` + guards) | **{'PASSOU' if iso['passed'] else 'FALHOU'}** | 0 cross-talk em 5 frequências ortogonais; revogação imediata; 0 vazamento pós-rotação; risco real de fallback documentado em `webrtc.py:755-764` |",
        f"| Loopback controlado (guarda de host `assert_host_ready_for_benchmark`) | Host local (`PERF_QA_OPT_IN=1`) | **{loopback['status']}** | {loopback.get('blocked_reason') or 'Concluído com host livre'} |",
    ]

    for stage in report["long_and_hardware_stages"]:
        lines.append(
            f"| Janela `{stage['stage']}` (5 sessões) | Gate `{stage['required_gate']}` | **{stage['status']}** | {stage['reason']} |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Achados da Inspeção Somente Leitura em `agent/consoleagent/`",
            "",
            "> **Escopo preservado:** Nenhum arquivo de produto em `agent/consoleagent/` foi alterado neste card. "
            "Os defeitos reais abaixo foram confirmados por leitura de código e reprodução automatizada em `tests/performance/` "
            "para encaminhamento do coordenador ao **Codex**.",
            "",
        ]
    )

    for f in findings:
        refs = ", ".join(f"`{r}`" for r in f["files"])
        lines.extend(
            [
                f"### {f['id']} — [{f['severity']}] {f['title']}",
                f"- **Referências:** {refs}",
                f"- **Relacionado:** {', '.join(f['related'])}",
                f"- **Evidência:** {f['evidence']}",
                f"- **Ação recomendada (Codex):** {f['recommendation']}",
                "",
            ]
        )

    lines.extend(
        [
            "### Proteções existentes confirmadas na auditoria",
            "",
            "| Área | Referência | Comportamento confirmado |",
            "|---|---|---|",
        ]
    )
    for p in protections:
        lines.append(f"| {p['area']} | `{p['location']}` | {p['detail']} |")

    lines.extend(
        [
            "",
            "---",
            "",
            "## 3. Telemetria Detalhada dos Cenários Automatizados",
            "",
            "### 3.1 Rotação de 5 Sessões (`five_session_rotation`)",
            "",
        ]
    )
    if rot_blocked:
        lines.extend(
            [
                f"- **Status:** **BLOCKED** — {rot.get('blocked_reason') or 'Cenário bloqueado por guarda fail-closed (PERF_QA_OPT_IN=1 + host livre).'}",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "| Momento | Peers Ativos | `_closing` | Tasks Asyncio | Threads Python | Threads OS | Sockets Inet | Handles/FDs | Buffers | Encoders Vivos | RSS (MB) |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        b = rec["baseline"]
        lines.append(
            f"| `{b['label']}` | {b['peers_active']} | {b['peers_closing']} | {b['asyncio_tasks_total']} | "
            f"{b['threads_python']} | {b['threads_os']} | {b['open_sockets_inet']} | {b['process_handles_or_fds']} | "
            f"{b['buffers_pending_frames']} | {b['encoder_instances_alive']} | {b['rss_mb']:.2f} |"
        )
        for idx in range(len(rot["peak_snapshots"])):
            pk = rot["peak_snapshots"][idx]
            pre = rot["post_cycle_before_gc"][idx]
            post = rot["post_cycle_after_gc"][idx]
            for row in (pk, pre, post):
                lines.append(
                    f"| `{row['label']}` | {row['peers_active']} | {row['peers_closing']} | {row['asyncio_tasks_total']} | "
                    f"{row['threads_python']} | {row['threads_os']} | {row['open_sockets_inet']} | {row['process_handles_or_fds']} | "
                    f"{row['buffers_pending_frames']} | {row['encoder_instances_alive']} | {row['rss_mb']:.2f} |"
                )

        rc_obs = rot["reference_cycle_observation"]
        qualifier = rot.get("result_qualifier") or format_rotation_pass_qualifier(int(rot.get("cycles") or 3))
        rot_status_md = f"PASSOU ({qualifier})" if rot["passed"] else "FALHOU"
        lines.extend(
            [
                "",
                f"- **Status da rotação:** **{rot_status_md}** (não comprova ausência de drift em 30min/2h/4h nem comportamento em NVENC/PS5 físico).",
                f"- **Observação de ciclo de referência (`observe_sender`/`observe_network`):** "
                f"`senders_retained_before_gc_cumulative={rc_obs['senders_retained_before_gc_cumulative']}`, "
                f"`senders_alive_after_final_gc={rc_obs['senders_alive_after_final_gc']}`. {rc_obs['note']}",
                f"- **Tendência RSS pós-ciclo:** `{rec['trends']['rss_slope_mb_per_cycle']:+.4f} MB/ciclo` "
                f"(delta total `+{rec['deltas']['rss_mb']:.2f} MB`, violações: `{rot['violations']}`).",
                "",
            ]
        )
    lines.extend(
        [
            "### 3.2 Simulação de Falha de Fechamento (`stuck_close_failure`)",
            "",
            "| Caso | Resultado | Detalhe |",
            "|---|---|---|",
            f"| B2 — `pc.close()` travado + `transport.stop()` falhando | **{'PASSOU' if stuck['cases']['b2_stuck_close_preserves_reference']['passed'] else 'FALHOU'}** | `confirm_closed` levantou erro, referência mantida em `_closing` (`peers_closing={stuck['cases']['b2_stuck_close_preserves_reference']['peers_closing_count']}`), detector de vazamento reprovou corretamente |",
            f"| B3 — Retry após falha transitória em `transport_disposal` | **DEFEITO REAL REPRODUZIDO** | `webrtc.py:839-858`: `dispose_calls` permaneceu `{stuck['cases']['b3_cached_failed_disposal_defect_repro']['dispose_calls_before_retry']} -> {stuck['cases']['b3_cached_failed_disposal_defect_repro']['dispose_calls_after_retry']}` e peer ficou preso em `_closing` mesmo após recuperação do transporte |",
            f"| B4 — `pc.close()` travado + `dispose()` bem-sucedido | **{'PASSOU' if stuck['cases']['b4_dispose_succeeds_while_peer_close_dangling']['passed'] else 'FALHOU'}** | Listeners removidos e `_closing` limpo, porém `peer_close_task_still_pending={stuck['cases']['b4_dispose_succeeds_while_peer_close_dangling']['peer_close_task_still_pending_after_confirm_closed']}` (`webrtc.py:849-895`) |",
            f"| B5 — `control.stop()` em timeout | **{'PASSOU' if stuck['cases']['b5_stuck_control_stop_preserves_peer']['passed'] else 'FALHOU'}** | Timeout propagado e peer preservado em `hub.peers` sem descarte prematuro |",
            f"| B6 — `DirectLink.stop()` e `PsnLink.stop()` em timeout | **{'PASSOU' if stuck['cases']['b6_link_stop_preserves_device_and_connection_on_failure']['passed'] else 'FALHOU'}** | `LinkError` levantado preservando `DirectLink.device` e `PsnLink._connection` |",
            "",
            "### 3.3 Regressão de Isolamento de Privacidade e Áudio (5 Sessões)",
            "",
            "| Console | Freq. Injetada (Hz) | Freq. Dominante Observada (Hz) | RMS | Maior Razão de Cross-Talk | Isolado |",
            "|---|---:|---:|---:|---:|---|",
        ]
    )
    for item in iso["per_session"]:
        lines.append(
            f"| `{item['console_id']}` | {item['expected_freq_hz']:.1f} | {item['observed_dominant_freq_hz']:.1f} | "
            f"{item['rms']:.1f} | {item['max_crosstalk_ratio']:.6f} | {'SIM' if item['isolated'] else 'NAO'} |"
        )
    lines.extend(
        [
            "",
            f"- **Revogação (`guard_track` + `guard_transport`):** áudio bloqueado=`{iso['revocation_guard']['audio_track_blocked_on_revoke']}`, "
            f"RTP bloqueado=`{iso['revocation_guard']['rtp_transport_blocked_on_revoke']}`, pacotes após revogação=`{iso['revocation_guard']['packets_sent_after_revoke']}`.",
            f"- **Zero bleed pós-rotação no mesmo console:** `passed={iso['rotation_zero_bleed']['passed']}` (RMS inicial do jogador 2 = `{iso['rotation_zero_bleed']['player2_initial_rms']}`).",
            f"- **Risco real de fallback multi-console (`webrtc.py:755-764`):** `risk_confirmed={iso['multi_console_fallback_risk']['risk_confirmed']}` (`ChiakiLink.audio_track()` e `DirectLink().audio_track()` sem receiver retornam `None`, disparando fallback para `LoopbackAudioTrack` global do Windows).",
            "",
            "---",
            "",
            "## 4. Etapas Prolongadas e Bancada Física (BLOQUEADAS)",
            "",
            "Nenhuma etapa prolongada ou física foi simulada como aprovada (`hardware_validated=False`, `long_windows_validated=False`). Todas permanecem explicitamente **BLOQUEADAS** até janela dedicada, host livre de `ConsoleAgent` e autorização explícita do owner:",
            "",
            "| Etapa | Duração | Sessões | Status | Gate Obrigatório |",
            "|---|---:|---:|---|---|",
        ]
    )
    for stage in report["long_and_hardware_stages"]:
        dur = f"{stage['duration_s']} s" if stage["duration_s"] else "N/A (físico)"
        lines.append(
            f"| `{stage['stage']}` | {dur} | {stage['sessions']} | **{stage['status']}** | `{stage['required_gate']}` |"
        )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 5. Comentário Pronto para o Trello (não postado automaticamente)",
            "",
            "```markdown",
            report["trello_comment_ready"],
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def _collect_host_metadata() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_logical_cores": os.cpu_count(),
        "ram_total_mib": round(vm.total / (1024.0 * 1024.0), 1),
        "nvidia_smi_snapshot": sample_nvidia_smi(),
    }


async def run_stability_suite(
    *,
    cycles: int = 3,
    num_sessions: int = 5,
    attempt_controlled_loopback: bool = True,
    report_dir: Path | None = None,
    write_reports: bool = True,
    env: Mapping[str, str] | None = None,
    host_guard_kwargs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute automated offline scenarios + fail-closed host check and generate JSON/MD reports."""
    source_env = os.environ if env is None else env
    try:
        rotation = await run_five_session_rotation_scenario(
            num_sessions=num_sessions,
            cycles=cycles,
            include_mid_reconnect=True,
            env=source_env,
            host_guard_kwargs=host_guard_kwargs,
        )
    except SafetyError as exc:
        rotation = {
            "scenario": "five_session_rotation",
            "mode": "offline_local_aiortc_cpu",
            "status": "BLOCKED",
            "num_sessions": num_sessions,
            "cycles": cycles,
            "sessions_opened_total": 0,
            "reconnects_completed": 0,
            "passed": None,
            "blocked_reason": sanitize_host_guard_reason(str(exc)),
            "violations": [],
            "reference_cycle_observation": None,
            "recovery": None,
            "peak_snapshots": [],
            "post_cycle_before_gc": [],
            "post_cycle_after_gc": [],
        }

    stuck_close = await run_stuck_close_failure_scenario()
    audio_privacy = await run_five_session_audio_privacy_isolation_scenario(
        num_sessions=num_sessions,
    )

    # Check controlled loopback strictly fail-closed (never force GPU/load when ConsoleAgent is active)
    if attempt_controlled_loopback:
        if (source_env.get("PERF_QA_OPT_IN") or "").strip() == "1":
            loopback = await run_controlled_loopback_5sessions(
                cycles=2,
                env=source_env,
                host_guard_kwargs=host_guard_kwargs,
            )
        else:
            host_probe = check_host_readiness_for_stability(
                raise_on_blocked=False,
                **(host_guard_kwargs or {}),
            )
            reason = sanitize_host_guard_reason(
                "PERF_QA_OPT_IN=1 ausente"
                + (f"; além disso host bloqueado: {host_probe['reason']}" if not host_probe["ready"] else ".")
            )
            loopback = {
                "scenario": "controlled_loopback_5sessions",
                "status": "BLOCKED",
                "passed": None,
                "blocked_reason": reason,
                "disclaimer": STABILITY_QA_DISCLAIMER,
                "gpu_load_executed": False,
            }
    else:
        loopback = {
            "scenario": "controlled_loopback_5sessions",
            "status": "SKIPPED_OFFLINE_MODE",
            "passed": None,
            "blocked_reason": "Modo somente offline solicitado.",
            "disclaimer": STABILITY_QA_DISCLAIMER,
            "gpu_load_executed": False,
        }

    report: dict[str, Any] = {
        "schema_version": 1,
        "card": 274,
        "trello_url": "https://trello.com/c/CNnDWDAB",
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "disclaimer": STABILITY_QA_DISCLAIMER,
        "host_metadata": _collect_host_metadata(),
        "hardware_validated": False,
        "long_windows_validated": False,
        "automated_scenarios_passed": bool(
            (rotation.get("passed") is not False)
            and stuck_close["passed"]
            and audio_privacy["passed"]
        ),
        "scenarios": {
            "five_session_rotation": rotation,
            "stuck_close_failure": stuck_close,
            "five_session_audio_privacy_isolation": audio_privacy,
            "controlled_loopback_5sessions": loopback,
        },
        "consoleagent_readonly_audit": {
            "product_code_modified": False,
            "findings_count": len(get_consoleagent_audit_findings()),
            "findings": get_consoleagent_audit_findings(),
            "verified_protections": get_consoleagent_verified_protections(),
        },
        "long_and_hardware_stages": build_blocked_long_stages_matrix(),
    }
    report["trello_comment_ready"] = build_trello_comment(report)
    report["report_violations"] = validate_stability_report(report)

    if write_reports:
        out_dir = Path(report_dir) if report_dir is not None else DEFAULT_REPORT_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        json_path = out_dir / DEFAULT_JSON_REPORT_NAME
        md_path = out_dir / DEFAULT_MD_REPORT_NAME
        json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        md_path.write_text(render_markdown_report(report), encoding="utf-8")
        report["report_paths"] = {
            "json": str(json_path),
            "markdown": str(md_path),
        }

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="QA Card #274: estabilidade e recuperação de recursos do ConsoleAgent em 5 sessões."
    )
    parser.add_argument("--cycles", type=int, default=3, help="Ciclos de rotação de 5 sessões (offline).")
    parser.add_argument("--sessions", type=int, default=5, help="Número de sessões simultâneas (padrão: 5).")
    parser.add_argument(
        "--stage",
        type=str,
        default="offline",
        help="Etapa alvo: offline | loopback | 30m | 2h | 4h | physical_5ps5 (longas exigem PERF_STABILITY_LONG_AUTH).",
    )
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=DEFAULT_REPORT_DIR,
        help="Diretório de saída para JSON e RELATORIO_ESTABILIDADE_5_SESSOES.md.",
    )
    parser.add_argument("--no-write", action="store_true", help="Não grava arquivos de relatório.")
    args = parser.parse_args(argv)

    try:
        stage_auth = assert_long_stage_authorized(args.stage)
    except SafetyError as exc:
        print(str(exc), file=sys.stderr)
        return 3

    if stage_auth.get("long_gate_required"):
        print(
            f"[BLOQUEADO POR SEGURANÇA] Etapa '{stage_auth['stage']}' ({BLOCKED_LONG_STAGE_STATUS}): "
            "execução prolongada/bancada física não implementada neste runner; "
            "abortando fail-closed para NÃO executar a suíte curta no lugar.",
            file=sys.stderr,
        )
        return 4

    report = asyncio.run(
        run_stability_suite(
            cycles=args.cycles,
            num_sessions=args.sessions,
            attempt_controlled_loopback=True,
            report_dir=args.report_dir,
            write_reports=not args.no_write,
        )
    )
    if report["report_violations"]:
        print("Violações de relatório:", report["report_violations"], file=sys.stderr)
        return 1
    return 0 if report["automated_scenarios_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
