# CONF-05 — preparação do rollout de agentes internos

**Não publicar antes de confirmar a topologia e configurar as exceções necessárias.**
Sem `AGENT_ENDPOINT_ALLOWLIST`, agentes com endpoint em loopback ou LAN são
bloqueados, inclusive configurações antigas e ambiente de desenvolvimento.
O código anterior aceitava HTTP de loopback implicitamente. A mudança é deliberada
e pode interromper o controle de consoles que dependam desse caminho.

O coordenador autorizado deve levantar os endpoints cadastrados por procedimento
de leitura aprovado, sem expor credenciais, e preparar as exceções mínimas antes
do deploy. O executor deste card não consulta o banco real nem altera o ambiente.
Um hostname público de túnel HTTPS não exige liberar o loopback local do túnel:
vale o destino que a API central efetivamente conecta.

Defina no ambiente do backend um objeto JSON cujas chaves sejam origens exatas
com esquema, host e porta, e os valores sejam listas de CIDRs:

```json
{
  "http://127.0.0.1:8765": ["127.0.0.1/32"],
  "https://agente.interno.example:443": ["192.168.10.20/32"],
  "https://[fd00::20]:8765": ["fd00::20/128"]
}
```

Use IPs individuais (`/32` ou `/128`), sem curingas ou redes amplas. A exceção
vale apenas para ConsoleAgent, nunca IA. Não dispensa certificado HTTPS válido.
Respostas DNS mistas são rejeitadas se qualquer IP estiver fora da política;
cadastro/edição também exigem que o DNS resolva naquele momento.

A API emite um único aviso de política por subida de processo, sem consultar
agentes no banco e sem listar hosts, URLs, tokens ou o conteúdo da allowlist.
O erro de validação indica `AGENT_ENDPOINT_ALLOWLIST` e este documento. O aviso
é informativo e aparece também quando há exceções configuradas: não representa
uma inspeção ou confirmação da topologia. Múltiplos processos emitem seu próprio
aviso ao subir.

Antes de publicar, confirmar em QA o caminho de cada integração afetada e obter
revisão independente e aprovação humana. Não aplicar exceções gerais para
contornar uma falha de DNS ou certificado. A política completa, limites e riscos
estão em [CONF05_ENDPOINT_POLICY.md](../../docs/CONF05_ENDPOINT_POLICY.md).
