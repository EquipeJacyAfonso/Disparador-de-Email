# Configurando um servidor de e-mail local (Postfix) do zero

Guia para Ubuntu/Debian. Assume que você já tem um domínio próprio
(ex: `seudominio.com.br`) — é essencial ter um, servidores como Gmail/Outlook
rejeitam e-mail vindo de IP sem domínio associado.

⚠️ **Aviso importante sobre volume**: mesmo com Postfix configurado
corretamente, um servidor novo enviando 10 mil e-mails de uma vez vai cair em
spam ou ser rejeitado. IPs novos precisam de "aquecimento" gradual (envie
poucas centenas por dia na primeira semana, aumentando aos poucos) e mesmo
assim a taxa de entrega tende a ser pior que usando um serviço especializado
(SES, Brevo, etc.), que já têm reputação estabelecida. Este guia monta o
servidor — a entregabilidade em alto volume depende de reputação, que se
constrói com tempo.

---

## 1. Instalar o Postfix

```bash
sudo apt update
sudo apt install postfix mailutils libsasl2-modules sasl2-bin -y
```

Durante a instalação, escolha:
- **Tipo de configuração**: "Internet Site"
- **Nome do sistema de correio**: seu domínio (ex: `seudominio.com.br`)

## 2. Configurar autenticação SMTP (SASL)

Isso permite que o script faça login com usuário/senha.

```bash
sudo nano /etc/postfix/sasl/smtpd.conf
```

Conteúdo:
```
pwcheck_method: auxprop
auxprop_plugin: sasldb
mech_list: PLAIN LOGIN
```

Criar o usuário que o script vai usar para autenticar:
```bash
sudo saslpasswd2 -c -u seudominio.com.br disparador
# Vai pedir uma senha -> essa é a SMTP_PASSWORD do config.env
sudo chown postfix:sasl /etc/sasldb2
sudo chmod 640 /etc/sasldb2
```

O `SMTP_USER` no `config.env` será: `disparador@seudominio.com.br`

## 3. Configurar o Postfix para usar SASL e aceitar envio autenticado

Edite `/etc/postfix/main.cf` e adicione/ajuste:

```
# Autenticação
smtpd_sasl_type = cyrus
smtpd_sasl_local_domain = $myhostname
smtpd_sasl_auth_enable = yes
smtpd_sasl_security_options = noanonymous
broken_sasl_auth_clients = yes

smtpd_recipient_restrictions =
    permit_sasl_authenticated,
    permit_mynetworks,
    reject_unauth_destination

# TLS (gera certificado autoassinado se não tiver um de verdade)
smtpd_tls_cert_file = /etc/ssl/certs/ssl-cert-snakeoil.pem
smtpd_tls_key_file = /etc/ssl/private/ssl-cert-snakeoil.key
smtpd_tls_security_level = may
smtp_tls_security_level = may
```

Habilitar a porta de envio autenticado (587 = submission), editando
`/etc/postfix/master.cf` e descomentando/ajustando o bloco `submission`:

```
submission inet n       -       y       -       -       smtpd
  -o syslog_name=postfix/submission
  -o smtpd_tls_security_level=encrypt
  -o smtpd_sasl_auth_enable=yes
  -o smtpd_reject_unlisted_recipient=no
  -o smtpd_recipient_restrictions=permit_sasl_authenticated,reject
```

Reiniciar:
```bash
sudo systemctl restart postfix
```

## 4. Testar localmente

```bash
sudo tail -f /var/log/mail.log
```

Em outro terminal, teste o envio com o próprio script:
```bash
python send_emails.py --config config.env --test seuemail_pessoal@gmail.com
```

Acompanhe o log — deve mostrar `status=sent`. Se aparecer erro de
autenticação, revise o passo 2 e 3.

## 5. Melhorar a entregabilidade (fundamental, não pule)

Sem isso, a maioria dos e-mails vai para spam ou é rejeitada:

### SPF
No DNS do seu domínio, crie um registro TXT:
```
v=spf1 ip4:SEU_IP_PUBLICO ~all
```

### DKIM
```bash
sudo apt install opendkim opendkim-tools -y
sudo opendkim-genkey -D /etc/opendkim/keys -d seudominio.com.br -s mail
```
Isso gera uma chave. Publique a chave pública (`mail.txt`) como registro TXT
no DNS (`mail._domainkey.seudominio.com.br`) e configure o Postfix para
assinar as mensagens com `opendkim` (integração via `/etc/postfix/main.cf`
apontando `smtpd_milters` e `non_smtpd_milters` para o socket do opendkim).

### DMARC
Outro registro TXT no DNS:
```
_dmarc.seudominio.com.br  TXT  "v=DMARC1; p=none; rua=mailto:seu@email.com"
```

### PTR (reverse DNS)
O IP do seu servidor precisa resolver de volta para o seu domínio. Isso é
configurado no seu provedor de hospedagem/VPS (não no Postfix), geralmente
num painel chamado "Reverse DNS" ou "PTR Record".

### Verificar tudo
Depois de configurado, use https://www.mail-tester.com para mandar um
e-mail de teste e ver sua nota de entregabilidade antes do disparo real.

---

## Resumo do que vai no `config.env`

```env
SMTP_HOST=localhost
SMTP_PORT=587
SMTP_USER=disparador@seudominio.com.br
SMTP_PASSWORD=<senha definida no saslpasswd2>
SMTP_USE_TLS=true
SMTP_VERIFY_CERT=false
```
