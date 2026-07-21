#!/bin/bash
set -e

: "${MAIL_DOMAIN:?Defina a variável MAIL_DOMAIN (ex: seudominio.com.br)}"
: "${SASL_USER:?Defina a variável SASL_USER (ex: disparador)}"
: "${SASL_PASSWORD:?Defina a variável SASL_PASSWORD}"

echo ">> Configurando Postfix para o domínio: $MAIL_DOMAIN"

# ---------------------------------------------------------------------
# 1. main.cf a partir do template
# ---------------------------------------------------------------------
export MAIL_DOMAIN
envsubst '${MAIL_DOMAIN}' < /etc/postfix/main.cf.template > /etc/postfix/main.cf

# ---------------------------------------------------------------------
# 2. Certificado TLS autoassinado (persistido em volume)
# ---------------------------------------------------------------------
mkdir -p /etc/postfix/tls
if [ ! -f /etc/postfix/tls/cert.pem ]; then
    echo ">> Gerando certificado TLS autoassinado..."
    openssl req -new -x509 -days 3650 -nodes \
        -out /etc/postfix/tls/cert.pem \
        -keyout /etc/postfix/tls/key.pem \
        -subj "/CN=mail.${MAIL_DOMAIN}" 2>/dev/null
fi

# ---------------------------------------------------------------------
# 3. Habilitar porta 587 (submission) no master.cf, se ainda não estiver
# ---------------------------------------------------------------------
if ! grep -q "^submission" /etc/postfix/master.cf; then
    cat >> /etc/postfix/master.cf <<'EOF'

submission inet n       -       n       -       -       smtpd
  -o syslog_name=postfix/submission
  -o smtpd_tls_security_level=encrypt
  -o smtpd_sasl_auth_enable=yes
  -o smtpd_reject_unlisted_recipient=no
  -o smtpd_recipient_restrictions=permit_sasl_authenticated,reject
EOF
fi

# ---------------------------------------------------------------------
# 4. SASL (usuário/senha para o script se autenticar)
# ---------------------------------------------------------------------
mkdir -p /etc/postfix/sasl
cat > /etc/postfix/sasl/smtpd.conf <<EOF
pwcheck_method: auxprop
auxprop_plugin: sasldb
mech_list: PLAIN LOGIN
EOF

echo "$SASL_PASSWORD" | saslpasswd2 -p -c -u "$MAIL_DOMAIN" "$SASL_USER"
chown postfix:sasl /etc/sasldb2 2>/dev/null || true
chmod 640 /etc/sasldb2 2>/dev/null || true

# ---------------------------------------------------------------------
# 5. DKIM (chave persistida em volume /etc/opendkim/keys)
# ---------------------------------------------------------------------
mkdir -p /etc/opendkim/keys
if [ ! -f "/etc/opendkim/keys/${MAIL_DOMAIN}/mail.private" ]; then
    echo ">> Gerando chave DKIM para ${MAIL_DOMAIN}..."
    mkdir -p "/etc/opendkim/keys/${MAIL_DOMAIN}"
    opendkim-genkey -D "/etc/opendkim/keys/${MAIL_DOMAIN}" -d "${MAIL_DOMAIN}" -s mail
fi
chown -R opendkim:opendkim /etc/opendkim/keys 2>/dev/null || chown -R root:root /etc/opendkim/keys

cat > /etc/opendkim/KeyTable <<EOF
mail._domainkey.${MAIL_DOMAIN} ${MAIL_DOMAIN}:mail:/etc/opendkim/keys/${MAIL_DOMAIN}/mail.private
EOF

cat > /etc/opendkim/SigningTable <<EOF
*@${MAIL_DOMAIN} mail._domainkey.${MAIL_DOMAIN}
EOF

cat > /etc/opendkim/TrustedHosts <<EOF
127.0.0.1
localhost
${MAIL_DOMAIN}
EOF

cat > /etc/opendkim.conf <<EOF
Syslog          no
LogWhy          yes
UMask           002
Domain          ${MAIL_DOMAIN}
KeyFile         /etc/opendkim/keys/${MAIL_DOMAIN}/mail.private
Selector        mail
Socket          inet:8891@localhost
PidFile         /var/run/opendkim/opendkim.pid
Mode            sv
KeyTable        /etc/opendkim/KeyTable
SigningTable    /etc/opendkim/SigningTable
ExternalIgnoreList  /etc/opendkim/TrustedHosts
InternalHosts       /etc/opendkim/TrustedHosts
EOF

mkdir -p /var/run/opendkim
chown opendkim:opendkim /var/run/opendkim 2>/dev/null || true

# ---------------------------------------------------------------------
# 6. Mostrar o registro DNS que falta configurar (uma vez só, é sempre o mesmo)
# ---------------------------------------------------------------------
echo ""
echo "=========================================================================="
echo " REGISTROS DNS NECESSARIOS (adicione no painel do seu domínio):"
echo "=========================================================================="
echo ""
echo "1) SPF (registro TXT em ${MAIL_DOMAIN}):"
echo "   v=spf1 ip4:SEU_IP_PUBLICO_AQUI ~all"
echo ""
echo "2) DKIM (registro TXT em mail._domainkey.${MAIL_DOMAIN}):"
if [ -f "/etc/opendkim/keys/${MAIL_DOMAIN}/mail.txt" ]; then
    cat "/etc/opendkim/keys/${MAIL_DOMAIN}/mail.txt"
fi
echo ""
echo "3) DMARC (registro TXT em _dmarc.${MAIL_DOMAIN}):"
echo "   v=DMARC1; p=none; rua=mailto:seu@email.com"
echo ""
echo "4) PTR (reverse DNS) do IP do servidor -> mail.${MAIL_DOMAIN}"
echo "   (configura-se no painel do seu provedor de VPS, não aqui)"
echo "=========================================================================="
echo ""

# ---------------------------------------------------------------------
# 7. Subir OpenDKIM em background e Postfix em foreground
# ---------------------------------------------------------------------
opendkim -f -x /etc/opendkim.conf &

echo ">> Iniciando Postfix..."
exec postfix start-fg
