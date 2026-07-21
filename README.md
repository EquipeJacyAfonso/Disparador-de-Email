# Disparador de E-mail — Pacote Completo

Este pacote contém **duas formas** de usar o disparador. Escolha uma
(não precisa das duas).

## 📦 Opção 1: App único com interface web (RECOMENDADO — mais fácil)

Pasta: `app_unico_com_interface/`

Um único arquivo Python que sobe uma página web local. Você configura
tudo direto pelo navegador, sem editar arquivo nenhum:

- Múltiplas contas de envio (Gmail, Outlook, etc.) com rotação automática
  e limite diário por conta
- Contatos editáveis na tela (ou upload de CSV), com **segmentação**
  (ex: enviar só para o segmento "vip")
- **Prévia do HTML** do e-mail antes de disparar
- **Upload de imagens** direto pela tela, inseridas automaticamente no HTML
- **Rastreamento de abertura** (mostra quantos e-mails foram abertos)

```bash
cd app_unico_com_interface
pip install flask --break-system-packages
python email_dispatcher_app.py
```

Abra: **http://localhost:5000**

⚠️ Rastreio de abertura e imagens no e-mail só funcionam de verdade
(para quem recebe) se o servidor tiver uma URL pública configurada —
veja o README da pasta para detalhes.

## 🐳 Opção 1B: O mesmo app, rodando em Docker

Pasta: `app_unico_com_interface_docker/`

Exatamente o mesmo app da Opção 1, empacotado pra rodar num container
Docker — ideal se for hospedar numa VPS (aí sim rastreio de abertura e
imagens funcionam de verdade, com IP público).

```bash
cd app_unico_com_interface_docker
docker compose up -d --build
```

Abra http://localhost:5000 — igual à versão local.

## 🐳 Opção 2: Script CLI + Docker (servidor de e-mail próprio do zero)

Pasta: `script_cli_e_docker/`

Se você **ainda não tem** nenhum servidor de e-mail e quer subir um
Postfix próprio (com DKIM configurado automaticamente) usando Docker,
use esta opção. Ela inclui:

- `send_emails.py` — script de linha de comando (alternativa ao app com interface)
- `docker-compose.yml` + `docker/` — sobe um Postfix próprio em container
- `POSTFIX_SETUP.md` — guia para configurar Postfix sem Docker (direto na VPS)
- `DOCKER_SETUP.md` — guia para configurar com Docker Compose
- `README.md` — instruções gerais do script CLI

Comece pelo `script_cli_e_docker/DOCKER_SETUP.md` (se for usar Docker) ou
`script_cli_e_docker/POSTFIX_SETUP.md` (se for instalar Postfix direto na
máquina, sem container). Isso só faz sentido se você tiver domínio próprio.

## Combinando as opções

Depois de subir o servidor de e-mail próprio pela Opção 2 (Postfix +
Docker), você pode usar o **app com interface da Opção 1** para
configurar e disparar — é só cadastrar uma "conta" na tela apontando
para o servidor Postfix (host, porta, usuário/senha que você criou no
`.env` do Docker da Opção 2).

Ou seja: Opção 2 = infraestrutura de envio (se precisar criar do zero).
Opção 1 = interface para configurar, segmentar e disparar (sempre
recomendado, com ou sem a Opção 2).

## Aviso importante

Envie apenas para contatos que autorizaram o recebimento. Se estiver
usando servidor/domínio próprio e novo, lembre-se do "aquecimento"
gradual de IP: comece com lotes pequenos (algumas centenas) e vá
aumentando aos poucos, mesmo com SPF/DKIM/DMARC configurados.
