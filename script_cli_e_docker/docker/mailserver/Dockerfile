FROM debian:12-slim

ENV DEBIAN_FRONTEND=noninteractive

# Pré-seleciona respostas do instalador do Postfix (evita prompt interativo)
RUN echo "postfix postfix/main_mailer_type string 'Internet Site'" | debconf-set-selections && \
    echo "postfix postfix/mailname string localhost" | debconf-set-selections

RUN apt-get update && apt-get install -y --no-install-recommends \
        postfix \
        opendkim \
        opendkim-tools \
        sasl2-bin \
        libsasl2-modules \
        gettext-base \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY main.cf.template /etc/postfix/main.cf.template
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 25 587

ENTRYPOINT ["/entrypoint.sh"]
