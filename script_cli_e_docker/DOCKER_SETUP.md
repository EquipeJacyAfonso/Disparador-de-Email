# Rodando com Docker Compose

Sobe um Postfix próprio (com DKIM já configurado) + o script de disparo,
tudo em containers, na sua VPS.

## Estrutura

```
email_dispatcher/
├── docker-compose.yml
├── .env                      <- você cria (domínio + credenciais)
├── config.docker.env         <- você cria (config do script)
├── contatos.csv              <- você cria (seus contatos)
├── template.html             <- edite com seu conteúdo
├── docker/
│   ├── mailserver/           <- Postfix + OpenDKIM
│   └── dispatcher/           <- container do script Python
```

## 1. Configurar variáveis do domínio

```bash
cp .env.example .env
nano .env
```

Preencha `MAIL_DOMAIN`, `SASL_USER` e `SASL_PASSWORD`. Esse é o
usuário/senha que o script vai usar para autenticar no seu próprio Postfix.

## 2. Configurar o script

```bash
cp config.docker.env.example config.docker.env
nano config.docker.env
```

Mantenha `SMTP_HOST=mailserver` (nome do serviço Docker, resolve sozinho).
Ajuste `SMTP_USER` e `SMTP_PASSWORD` para bater exatamente com o que você
colocou no `.env` (formato `usuario@dominio`).

## 3. Preparar contatos e template

```bash
cp contatos.example.csv contatos.csv
nano contatos.csv       # seus e-mails reais
nano template.html      # seu conteúdo real
```

## 4. Subir o servidor de e-mail

```bash
docker compose up -d --build mailserver
docker compose logs -f mailserver
```

Na primeira subida, o log vai mostrar os **registros DNS que você precisa
cadastrar** (SPF, DKIM, DMARC) — copie exatamente o que aparecer lá, pois a
chave DKIM é gerada automaticamente e é única para o seu domínio.

Depois de configurar o DNS (pode levar algumas horas para propagar), também
configure o **PTR (reverse DNS)** do IP da sua VPS no painel do provedor
(isso não é feito pelo Docker).

## 5. Testar antes do disparo real

```bash
docker compose run --rm dispatcher --config /app/config.env --test seuemail@gmail.com
```

Verifique se caiu na caixa de entrada (não spam). Se quiser, valide a nota
de entregabilidade em https://www.mail-tester.com antes de ir a produção.

## 6. Disparar

```bash
docker compose run --rm dispatcher
```

Isso processa um lote (`BATCH_SIZE` do `config.docker.env`). Rode de novo
quando quiser continuar — o volume `sent_log` lembra quem já recebeu, então
nunca duplica envio, mesmo reiniciando os containers.

Pra mandar um lote de tamanho diferente pontualmente:
```bash
docker compose run --rm dispatcher --config /app/config.env --limit 200
```

## Persistência

Os volumes nomeados (`mail_dkim`, `mail_tls`, `mail_spool`, `sent_log`)
garantem que a chave DKIM, o certificado TLS e o histórico de envios
sobrevivem a `docker compose down` / restarts. Só some se você rodar
`docker compose down -v` (que apaga os volumes).

## Comandos úteis

```bash
# Ver logs do Postfix em tempo real
docker compose logs -f mailserver

# Reiniciar só o mailserver (ex: depois de mudar algo no .env)
docker compose restart mailserver

# Entrar no container do Postfix pra debugar
docker compose exec mailserver bash

# Parar tudo
docker compose down
```

## Lembrete importante

Assim como no setup sem Docker, um domínio/IP novo precisa de "aquecimento"
— comece com lotes pequenos (algumas centenas por dia) e vá aumentando aos
poucos, mesmo com SPF/DKIM/DMARC/PTR todos corretos. Reputação de envio se
constrói com tempo e histórico, não é algo que a configuração resolve
instantaneamente.
