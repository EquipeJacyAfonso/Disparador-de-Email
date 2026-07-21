# Disparador de E-mail em Massa

Script Python para enviar e-mails para uma lista de contatos autorizados,
usando CSV ou banco de dados como fonte, e qualquer provedor SMTP de envio
(Amazon SES, SendGrid, Brevo, Mailgun, etc.).

## 1. Instalação

```bash
pip install -r requirements.txt
```

Se você só vai usar CSV (sem banco de dados), pode remover as linhas de
`psycopg2-binary` e `mysql-connector-python` do `requirements.txt`.

## 2. Configuração

```bash
cp config.example.env config.env
```

Edite `config.env` com:
- **Dados SMTP** do seu provedor (host, porta, usuário, senha/API key)
- **Remetente** (e-mail e nome que aparecerão)
- **Fonte dos dados**: `SOURCE_TYPE=csv` ou `SOURCE_TYPE=db`
- **Tamanho do lote** (`BATCH_SIZE`) — não precisa mandar para todo mundo de uma vez

### Escolhendo um provedor de envio (recomendado para 10 mil+ contatos)

Não envie e-mails em massa por SMTP comum (Gmail, Outlook) — você será
bloqueado rapidamente. Use um serviço feito para isso:

| Provedor    | Free tier aproximado | Observação |
|-------------|----------------------|------------|
| Amazon SES  | Baixíssimo custo (pago por milheiro) | Mais barato em volume, exige verificação de domínio |
| Brevo (ex-Sendinblue) | 300 e-mails/dia grátis | Fácil de configurar, boa opção para começar |
| SendGrid    | 100 e-mails/dia grátis | Popular, boa documentação |
| Mailgun     | Plano pago desde o início | Bom para transacional |

Todos eles fornecem credenciais SMTP compatíveis com este script.

## 3. Preparar os contatos

### Opção A: CSV
Copie `contatos.example.csv` para `contatos.csv` e preencha com suas colunas
`email`, `nome`, `autorizado` (1 = pode enviar, 0 = não enviar).

### Opção B: Banco de dados
Configure `DB_TYPE`, `DB_HOST`, `DB_NAME`, etc. no `config.env` e ajuste a
`DB_QUERY` para retornar as colunas `email`, `nome` (opcional) e `autorizado`.

## 4. Personalizar o e-mail

Edite `template.html`. Você pode usar:
- `{{assunto}}` → título/assunto
- `{{nome}}` → nome do destinatário
- `{{saudacao_nome}}` → ", Nome" (para usar em "Olá{{saudacao_nome}}!")

## 5. Testar antes de enviar de verdade

```bash
# Ver o que seria enviado, sem enviar nada:
python send_emails.py --config config.env --dry-run

# Mandar 1 e-mail real de teste para você mesmo:
python send_emails.py --config config.env --test seuemail@dominio.com
```

## 6. Disparar

```bash
python send_emails.py --config config.env
```

Isso envia um lote (`BATCH_SIZE` do config, ou `--limit N` para sobrescrever).
Rode o comando várias vezes para cobrir toda a base aos poucos — o script
lembra quem já recebeu (em `sent_log.sqlite`) e nunca manda duas vezes para o
mesmo e-mail.

Para forçar o reenvio a todos (ex: nova campanha), limpe o histórico:

```bash
python send_emails.py --config config.env --reset-log
```

## Boas práticas para não cair em spam / bloqueio

1. **Aqueça o domínio**: comece com lotes pequenos (algumas centenas) e vá
   aumentando ao longo dos dias.
2. **Autentique o domínio**: configure SPF, DKIM e DMARC no seu domínio de
   envio (o provedor SMTP escolhido dá o passo a passo).
3. **Respeite o opt-in**: só envie para quem realmente autorizou — é isso
   que o campo `autorizado` no CSV/DB garante.
4. **Ofereça descadastro**: o template já inclui uma linha de cancelamento;
   idealmente troque por um link de descadastro real.
5. **Ajuste `DELAY_BETWEEN_EMAILS`** conforme o limite de envios por segundo
   do seu provedor (cada um tem um limite diferente).

## Arquivos deste projeto

- `send_emails.py` — script principal
- `config.example.env` — modelo de configuração (copie para `config.env`)
- `contatos.example.csv` — modelo de planilha de contatos
- `template.html` — modelo do e-mail
- `requirements.txt` — dependências Python
