# Política de segurança

## Reportando uma vulnerabilidade

Por favor, **não abra uma issue pública** para falhas que exponham segredos,
permitam envio não autorizado ou comprometam o host. Reporte diretamente ao
mantenedor:

- **Vagner Fonseca** — vagner@vagner.net.br

Inclua: versão, como instalou, passos para reproduzir e impacto estimado.
Credenciais/tokens de exemplo devem ser fictícios.

## O que considerar vulnerabilidade

- Vazamento de senhas, client secrets ou refresh tokens (logs, config, erros);
- Envio de e-mail sem passar pelo relay local esperado (exposição de rede
  indevida, bypass de escuta);
- Execução de código ou escrita arbitrária via mensagem SMTP/conta importada;
- Contorno da criptografia em repouso (`enc:v1:`) ou da chave `secret.key`.

## Escopo e limites conhecidos

O modelo de confiança está documentado em
[docs/06-seguranca.md](docs/06-seguranca.md): o relay local não autentica
quem entrega nele. Por padrão escuta em `0.0.0.0` (localhost + rede local)
nas portas 25 (SMTP) e 8501 (web), ambas o SMTP sem autenticação (a web exige senha) — proteja
com firewall/VPN ou restrinja a `127.0.0.1` pela aba Configurações da web. Expor as
portas numa rede não confiável sem proteção é **uso indevido**, não
vulnerabilidade do software — mas relatos de exposição acidental por
comportamento do programa são bem-vindos.

## Proteções implementadas (1.5.0)

| Camada | Medida |
| --- | --- |
| Segredos em repouso | Fernet (`enc:v1:`); chave `secret.key` 0600 criada sem corrida entre processos |
| Senha da web | scrypt versionado (`scrypt$n$salt$digest`, n=2^15), re-hash automático, verificação em tempo uniforme, custo limitado ao ler o config |
| Login | Espera exponencial e bloqueio **por origem** (não global), freio contra ataque distribuído, logout por inatividade |
| Tela web | HTTPS (certificado gerado no install), XSRF/CORS explícitos, segredos nunca voltam ao navegador, sudoers restrito a restart/stop/start |
| OAuth2 | Só HTTPS, tenant validado, resposta limitada, cache de token limitado |
| Serviço | Usuário dedicado, `CAP_NET_BIND_SERVICE`, `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `UMask=0077`, `RestrictAddressFamilies`, limite de reinícios |
| SMTP local | Redes permitidas, taxa por IP, conexões, linha, destinatários e tamanho limitados; encerramento gracioso |

Relatos de falhas nesses controles são exatamente o que interessa reportar.
