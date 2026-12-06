# Adicionar um PC só para o agente (MEL-0097)

Cenário: o site, a API e o túnel continuam no PC atual. O PC novo roda **só o agente** e fala com a API pela internet.
O agente conversa direto com o console (Remote Play); **chiaki-ng e ViGEmBus não são usados**.

## 1. No admin do site (uma vez)
1. Agentes e dispositivos → novo agente: nome, **nome do PC** (o do Windows, ex.: `LOJA2`), endereço HTTPS do agente e capacidade.
2. Guarde os **dois tokens** que aparecem (só aparecem uma vez; se perder, use "rotacionar credenciais"):
   - agente → API
   - API → agente
3. O endereço HTTPS do agente precisa chegar ao PC novo (porta 8765 local). Hoje isso é um túnel Cloudflare próprio desse PC. **Fora do escopo do instalador**: crie o túnel no Cloudflare e aponte o hostname para `http://127.0.0.1:8765`.

## 2. No PC novo (Windows 11)
1. Abra o PowerShell e rode:
   ```
   winget install --id Git.Git --exact
   git clone https://github.com/tmrtech-br/timedefora.git C:\TimeDeFora\locaplay
   ```
   Use a pasta `C:\TimeDeFora\locaplay` (sem espaços no caminho).
2. Dê duplo clique em `C:\TimeDeFora\locaplay\agent\Preparar-Pc-Novo.cmd`. Ele instala o Python 3.11 (se faltar), cria o ambiente do agente, instala as bibliotecas e abre o **Painel Time de Fora**. Não pede senha de administrador.
3. No painel, menu **Instalação**:
   - **Verificar agora**: lista o que está OK e o que falta (Windows 11, Git, Python, repositório, bibliotecas, vídeo, OCR, config, início automático, firewall, API, agente).
   - **Informar tokens do agente**: endereço da API (https), os dois tokens. O token agente → API é testado na API antes de gravar; nada é mostrado depois.
   - **Instalar e configurar tudo**: mostra o plano com os comandos, pede confirmação e executa só o que falta (tarefa de início automático, regra de firewall com UAC, iniciar o agente).
4. Menu **Agentes**: confira que o agente aparece **online** com o PC certo.

## 3. Consoles
- Vincule cada console ao agente novo no admin do site.
- O pareamento PSN (login e PIN) é **manual**, pelo painel de testes do site.
- Defina a capacidade (`max_simultaneous_consoles`) com base nas medições do MEL-0029.

## Segurança
- Nada é instalado sem confirmação; só `winget` e o repositório oficial.
- Os tokens ficam só no `agent\config.json` do PC novo (fora do Git). Cada alteração guarda uma cópia `config.json.bak-<data>`.
- Em um PC onde o agente já roda, o painel só verifica; para alterar é preciso marcar "Permitir alterar este PC".
- Os segredos DPAPI (`%LOCALAPPDATA%\Timedefora\*.dpapi`) são por máquina e por usuário e **não se copiam**; o PC de agente não precisa deles (só a API e o túnel usam).
