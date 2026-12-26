# Versão 1.3: o que mudou e como atualizar

## Atualizar

```bash
sudo cp -a /etc/email-relay /root/email-relay.bak   # inclui a secret.key
mkdir email-relay-1.3 && tar -xzf email-relay-1.3.0.tar.gz -C email-relay-1.3 && cd email-relay-1.3
sudo ./install.sh
```

Contas, fila e endereços de escuta são mantidos. **A senha da web é mostrada no fim
da instalação.** Acesse por `https://IP:8501` (certificado autoassinado, o navegador
avisa). Para usar HTTP, instale com `--no-https`.

## Comandos

```bash
sudo email-relay status
sudo email-relay web password     # trocar a senha
sudo email-relay web off          # e: web on
```

## Novas chaves do config.json

| Chave | Padrão | Uso |
|---|---|---|
| `allowed_networks` | local e redes privadas | quem pode entregar na porta 25 |
| `rate_limit_per_minute` | 60 | por IP remoto; 0 desliga |
| `max_connections` | 50 | conexões SMTP simultâneas |
| `workers` | 2 | envios simultâneos |
| `failover` | true | tentar outras contas |
| `admin_address` | vazio | recebe mensagens para root/cron sem alias |
| `drop_dir` | /var/spool/email-relay-drop | guarda o sendmail com o daemon parado |

## Voltar ao Postfix

`sudo ./install.sh --uninstall` devolve o sendmail original. Se uma versão anterior
já o tinha apagado, rode `sudo apt-get install --reinstall postfix`.
