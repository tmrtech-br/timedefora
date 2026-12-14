# Card #331 — evidência e continuidade

Implementação em `orca/instalador-exe`, restrita a `installer/`.
Interface PySide6, build onefile PyInstaller, cofre TDFV1 e DPAPI interoperáveis,
manifesto estrito, remapeamento de caminhos, backup/restauração e preparação por etapas.

- Testes: `installer/.venv/Scripts/python.exe -m pytest installer/tests -q` → **76 passed**.
- Teste real isolado com Windows PowerShell: cofre Python → PS e PS → Python,
  DPAPI nos dois sentidos, valores públicos sintéticos.
- Cinco capturas da interface real em `screenshots/`, sem instalação executada.
- Build: `powershell -NoProfile -ExecutionPolicy Bypass -File installer/build.ps1`.
- EXE local em `installer/dist/TimeDeFora-Instalar.exe` (ignorado pelo Git).
- Smoke: EXE com `--self-test`; verifica Qt, recursos, cofre e DPAPI sem serviços.
- Ambiente de build validado: Python 3.11.9, PySide6 6.12.1, cryptography 46.0.7,
  PyInstaller 6.22.3 e pytest 9.2.0.

Não foram executados winget, powercfg, tarefa agendada, restauração real ou início dos
serviços neste host. Nenhuma mudança fora de `installer/`; backend/frontend não testados.

Pendências para coordenador/QA independente: instalação completa em VM Windows limpa com
outro nome de usuário e raiz, permissões/winget, logon com tarefa, login e conectores,
validação de hardware autorizada, revisão sensível e aprovação humana. Não houve deploy,
merge nem aprovação própria. Publicação/assinatura/distribuição do EXE pelo coordenador.

Achado nas referências: `Salvar-Tudo.ps1` legado escreve a última linha do log depois
do manifesto, invalidando seu hash. O instalador recusa a inconsistência sem ignorar
hashes; gerar uma nova cópia íntegra na origem. Referências externas não foram alteradas.

Correções da revisão (card #331, assumido pelo Claude): A1 `remap_tree` grava em bytes,
preservando CRLF e BOM (teste de bytes `.ps1/.cmd/.bat/.json`); M1 caminho antigo também é
trocado antes de `,` `)` crase etc.; M2 restauração usa `/XO` (não sobrescreve mais novo).
`Salvar-Tudo.ps1` agora grava o log fora da pasta de backup (`<Destino>.salvar-tudo.log`),
mantendo o manifesto íntegro. EXE reconstruído com `installer/build.ps1`.
