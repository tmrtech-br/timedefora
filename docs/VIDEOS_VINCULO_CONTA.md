# Vídeos de passo a passo do vínculo de conta (Card 465)

A tela de vínculo da conta (`/proprietario#cadastro`, assistente de vínculo PSN) exibe um botão expansível **“Ver como fazer”** com vídeo em formato MP4 nas seguintes etapas:

1. **Aba 1 · Conta Sony** (`PsnLinkWizard`)
2. **Aba 2 · PlayStation App** (`PsnLinkWizard`)
3. **Passo 3 · Obter o código** do assistente do PlayStation App (`PsAppLinkWizard`)

A aba **Consultar PS5** não exibe vídeo.

## Arquivos de vídeo

Os arquivos MP4 limpos (1280×690, H.264 + áudio AAC estéreo ~96 kbps, faststart) ficam em `frontend/public/assets/videos/`:

| Etapa | Caminho no repositório | URL servida pelo frontend | Duração |
| --- | --- | --- | --- |
| Conta Sony | `frontend/public/assets/videos/vinculo-sony.mp4` | `/assets/videos/vinculo-sony.mp4?v=3` | 35 segundos |
| PlayStation App (aba 2 e passo 3) | `frontend/public/assets/videos/vinculo-app.mp4` | `/assets/videos/vinculo-app.mp4?v=4` | 44 segundos |

## Comportamento

- **Fallback seguro quando ausente:** cada vídeo é verificado de forma independente via requisição `HEAD` (validando `Content-Type: video/*` e tamanho não nulo). Se um arquivo não existir no servidor, o botão **“Ver como fazer”** não aparece.
- **Carregamento sob demanda:** o bloco começa fechado e o elemento `<video>` só é montado quando o usuário clica em **“Ver como fazer”**.
- **Controles e reprodução:** usa `<video controls playsInline preload="metadata">` sem autoplay e sem `muted`: os vídeos têm som, e a reprodução e o volume ficam nos controles nativos, sob comando do usuário. Quando o vídeo carrega seus metadados, a duração exibida é sincronizada automaticamente com a duração real do arquivo.
- **Ampliação e acessibilidade:** permite abrir no próprio lugar, ampliar em `<dialog>` nativo (com tecla `Esc` e botão **“Fechar vídeo”** sem fechar o assistente) e fechar, com navegação por teclado, rótulos ARIA e layout responsivo.
