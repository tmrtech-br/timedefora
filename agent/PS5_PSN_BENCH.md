# MEL-0068: bancada PS5 PSN nativa

Protótipo sensível, desligado por padrão. Não habilita cadastro no backend.
Não acessado em PSN/console real durante a implementação.

No **config local já existente** do agente, preserve todos os demais campos e
adicione `ps5_psn_native_enabled: true`. Em `consoles`, crie uma entrada isolada:

```json
{
  "ps5_psn_native_enabled": true,
  "consoles": {
    "BANCADA-PS5": {
      "platform": "PS5",
      "psn_device_uid": "DUID_REAL_ESCOLHIDO_PELO_DONO_64_CARACTERES_HEXADECIMAIS",
      "psn_account_id": "ID_LOCAL_DO_REGISTRO_DE_CONTA_EXISTENTE"
    }
  }
}
```

Este fragmento não substitui o config completo. `psn_account_id` identifica o
registro local do cofre DPAPI já usado pelo agente; não é o Account ID Sony.
`psn_device_uid` é o DUID Remote Play escolhido explicitamente. Não copiar
`ps5_cloud_duid` nem inferir equivalência entre identidades cloud e Remote Play.
Não forneça tokens, Account ID, IP ou chaves em argumentos da linha de comando.

Após o merge e a publicação autorizada, o dono deve executar a bancada na pasta
do agente instalado, com o venv e o `config.json` de produção:

```powershell
Set-Location E:\LocadoraOnline\locaplay\agent
& "$env:LOCALAPPDATA\Timedefora\agent-venv\Scripts\python.exe" -m consoleagent.ps5_psn_bench --config .\config.json --console BANCADA-PS5 --timeout 180
```

Execute sob o mesmo usuário Windows que vinculou a conta pelo fluxo existente.
O cofre existente é `E:\LocadoraOnline\locaplay\agent\data\psn_accounts.json.dpapi`;
ele só existe nessa instalação. Não copiar ou recriar o cofre no worktree de
desenvolvimento. Os caminhos acima são instruções para o dono após o merge;
esta implementação e seus testes não executam nada na pasta de produção.
A ferramenta não inicia o servidor nem faz login por conta própria; pode renovar
o token pelo cofre existente. Exige chave booleana e vínculo local de plataforma,
conta e DUID antes de ler o cofre ou fazer rede. Não inicia jogos ou presença.

PS5 de testes na rede A e PC na rede B, sem rota LAN/VPN entre eles. O dono deve
observar o PS5 correto, na tela inicial e sem operação que possa ser confirmada
acidentalmente. A ferramenta pede autorização local para dois toques curtos em
PS: abrir e fechar a central de controle. Responda `s`/`n` na própria ferramenta.
O segundo toque e a confirmação visual são necessários para declarar o controle
observado/restaurado. Se cancelar ou expirar após o primeiro toque, restaure a
tela com o controle físico. Cada pressão é solta em `finally`.
Durante as confirmações, queda de transporte ou vídeo sem quadro recente
interrompe a ferramenta e impede o próximo toque. Uma sessão caída não pode ser
aprovada usando o último quadro guardado.

Etapas públicas: dispositivo, sessão, ingresso, candidatos/RUDP, registro,
inicialização, autenticação, candidatos de mídia, vídeo, áudio e controle.
A saída usa somente nomes fixos de etapas; mensagens de bibliotecas e exceções
não são impressas. `OK: vídeo` significa quadro decodificado; `OK: áudio`
significa quadro de áudio decodificado, podendo conter silêncio. O operador
confirma separadamente imagem em movimento, som conhecido e efeito do botão.
O contexto PS5 PSN suprime dumps de chave/ECDH/payload da biblioteca incorporada;
os contextos PS4 e LAN preservam seus logs. A CLI isolada desabilita todos os logs
de bibliotecas. Falha ao excluir a sessão Sony retorna falha de limpeza, sem
declarar encerramento confirmado.

Perfil fixo: H.264, 1280×720, 30 FPS, 6 Mbps. Botões e analógicos reutilizam o
Controller/DirectPad existente; a CLI envia apenas PS, sem haptics/microfone.
Sem identificador de sessão de mídia fornecido pelo PS5, o protótipo recusa.

Saídas: `0` etapas confirmadas pelo operador; `2` inconclusivo/recusado; `1`
falha; `130` cancelado. Ctrl+C/timeout fecha controller, mídia, sockets e sessão
PSN; a exclusão por conta/dispositivo é liberada. Locks do SO com nomes hash
também impedem duas bancadas/processos PS5 simultâneos no mesmo PC/usuário.
Não execute outro cliente Remote Play: a ferramenta não controla processos
chiaki-ng/celular nem sessões em outro PC. Exclusão de conta PS4 preexistente
continua em memória; aliases de registro PS4 conflitam com PS5 no mesmo agente.

HIPÓTESES pendentes de bancada: compatibilidade do firmware, travessia NAT,
estabilidade, sincronismo audiovisual e reversibilidade observada dos dois
toques PS. Nenhuma promessa de funcionamento em qualquer NAT. Referência fixa e
avisos de licença em `remoteplay/psn/reference/README.md`; revisão de licença é
pendência de liberação. H.265/HDR/60 FPS/háptica/microfone permanecem fora do escopo.
