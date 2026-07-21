#!/usr/bin/env python3
"""
Disparador de e-mail em massa para contatos autorizados.

Funciona com qualquer provedor SMTP (Amazon SES, SendGrid, Brevo, Mailgun, etc.)
Lê contatos de CSV ou banco de dados (PostgreSQL/MySQL).
Evita duplicidade entre execuções usando um log local (SQLite).
Envia em lotes controlados, com pausa entre envios e novas tentativas em caso de falha.

USO:
    python send_emails.py --config config.env                 # envia próximo lote
    python send_emails.py --config config.env --test seu@email.com   # envia 1 e-mail de teste
    python send_emails.py --config config.env --limit 100     # força tamanho do lote
    python send_emails.py --config config.env --dry-run       # simula sem enviar
    python send_emails.py --config config.env --reset-log     # limpa o histórico de enviados
"""

import argparse
import csv
import smtplib
import sqlite3
import sys
import time
from dataclasses import dataclass
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

from dotenv import dotenv_values


@dataclass
class Contato:
    email: str
    nome: str = ""


# ----------------------------------------------------------------------
# Configuração
# ----------------------------------------------------------------------

def carregar_config(caminho: str) -> dict:
    if not Path(caminho).exists():
        sys.exit(
            f"Arquivo de configuração '{caminho}' não encontrado.\n"
            f"Copie 'config.example.env' para '{caminho}' e preencha os dados."
        )
    cfg = dotenv_values(caminho)
    obrigatorios = ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "FROM_EMAIL"]
    faltando = [k for k in obrigatorios if not cfg.get(k)]
    if faltando:
        sys.exit(f"Faltam variáveis obrigatórias no config: {', '.join(faltando)}")
    return cfg


# ----------------------------------------------------------------------
# Log de envios (evita mandar duas vezes para a mesma pessoa)
# ----------------------------------------------------------------------

class LogEnvios:
    def __init__(self, caminho_db: str):
        self.conn = sqlite3.connect(caminho_db)
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS enviados (
                email TEXT PRIMARY KEY,
                enviado_em TEXT DEFAULT CURRENT_TIMESTAMP,
                status TEXT
            )
            """
        )
        self.conn.commit()

    def ja_enviado(self, email: str) -> bool:
        cur = self.conn.execute(
            "SELECT 1 FROM enviados WHERE email = ? AND status = 'sucesso'", (email,)
        )
        return cur.fetchone() is not None

    def registrar(self, email: str, status: str):
        self.conn.execute(
            "INSERT OR REPLACE INTO enviados (email, status) VALUES (?, ?)",
            (email, status),
        )
        self.conn.commit()

    def resetar(self):
        self.conn.execute("DELETE FROM enviados")
        self.conn.commit()

    def total_enviados_sucesso(self) -> int:
        cur = self.conn.execute("SELECT COUNT(*) FROM enviados WHERE status = 'sucesso'")
        return cur.fetchone()[0]

    def fechar(self):
        self.conn.close()


# ----------------------------------------------------------------------
# Leitura de contatos
# ----------------------------------------------------------------------

def ler_contatos_csv(cfg: dict) -> list[Contato]:
    caminho = cfg["CSV_PATH"]
    col_email = cfg.get("CSV_EMAIL_COLUMN", "email")
    col_autorizado = cfg.get("CSV_AUTHORIZED_COLUMN", "autorizado")
    col_nome = cfg.get("CSV_NAME_COLUMN", "nome")

    if not Path(caminho).exists():
        sys.exit(f"Arquivo CSV '{caminho}' não encontrado.")

    contatos = []
    with open(caminho, newline="", encoding="utf-8") as f:
        leitor = csv.DictReader(f)
        for linha in leitor:
            autorizado = str(linha.get(col_autorizado, "1")).strip().lower()
            if autorizado not in ("1", "true", "sim", "yes"):
                continue
            email = (linha.get(col_email) or "").strip()
            if not email or "@" not in email:
                continue
            nome = (linha.get(col_nome) or "").strip()
            contatos.append(Contato(email=email, nome=nome))
    return contatos


def ler_contatos_db(cfg: dict) -> list[Contato]:
    db_type = cfg.get("DB_TYPE", "postgresql").lower()
    query = cfg["DB_QUERY"]

    if db_type in ("postgresql", "postgres"):
        import psycopg2

        conn = psycopg2.connect(
            host=cfg["DB_HOST"],
            port=cfg.get("DB_PORT", 5432),
            dbname=cfg["DB_NAME"],
            user=cfg["DB_USER"],
            password=cfg["DB_PASSWORD"],
        )
    elif db_type == "mysql":
        import mysql.connector

        conn = mysql.connector.connect(
            host=cfg["DB_HOST"],
            port=cfg.get("DB_PORT", 3306),
            database=cfg["DB_NAME"],
            user=cfg["DB_USER"],
            password=cfg["DB_PASSWORD"],
        )
    else:
        sys.exit(f"DB_TYPE '{db_type}' não suportado. Use 'postgresql' ou 'mysql'.")

    cur = conn.cursor()
    cur.execute(query)
    colunas = [desc[0] for desc in cur.description]
    contatos = []
    for linha in cur.fetchall():
        registro = dict(zip(colunas, linha))
        email = (registro.get("email") or "").strip()
        if not email or "@" not in email:
            continue
        autorizado = registro.get("autorizado", True)
        if autorizado in (0, "0", False, "false", None):
            continue
        nome = (registro.get("nome") or "").strip()
        contatos.append(Contato(email=email, nome=nome))
    cur.close()
    conn.close()
    return contatos


def carregar_contatos(cfg: dict) -> list[Contato]:
    origem = cfg.get("SOURCE_TYPE", "csv").lower()
    if origem == "csv":
        return ler_contatos_csv(cfg)
    elif origem == "db":
        return ler_contatos_db(cfg)
    else:
        sys.exit(f"SOURCE_TYPE '{origem}' inválido. Use 'csv' ou 'db'.")


# ----------------------------------------------------------------------
# Montagem e envio do e-mail
# ----------------------------------------------------------------------

def montar_email(cfg: dict, contato: Contato) -> MIMEMultipart:
    template_path = cfg.get("EMAIL_TEMPLATE_PATH", "template.html")
    if not Path(template_path).exists():
        sys.exit(f"Template '{template_path}' não encontrado.")

    html = Path(template_path).read_text(encoding="utf-8")
    assunto = cfg.get("EMAIL_SUBJECT", "")

    saudacao_nome = f", {contato.nome}" if contato.nome else ""
    html = (
        html.replace("{{assunto}}", assunto)
        .replace("{{nome}}", contato.nome)
        .replace("{{saudacao_nome}}", saudacao_nome)
    )

    msg = MIMEMultipart("alternative")
    msg["Subject"] = assunto
    msg["From"] = f"{cfg.get('FROM_NAME', '')} <{cfg['FROM_EMAIL']}>"
    msg["To"] = contato.email
    msg.attach(MIMEText(html, "html", "utf-8"))
    return msg


def enviar_um(servidor: smtplib.SMTP, cfg: dict, contato: Contato, max_tentativas: int) -> bool:
    msg = montar_email(cfg, contato)
    for tentativa in range(1, max_tentativas + 1):
        try:
            servidor.sendmail(cfg["FROM_EMAIL"], [contato.email], msg.as_string())
            return True
        except smtplib.SMTPException as e:
            print(f"  [tentativa {tentativa}/{max_tentativas}] falhou para {contato.email}: {e}")
            time.sleep(2 * tentativa)
    return False


def conectar_smtp(cfg: dict) -> smtplib.SMTP:
    import ssl

    servidor = smtplib.SMTP(cfg["SMTP_HOST"], int(cfg["SMTP_PORT"]), timeout=30)
    servidor.set_debuglevel(0)

    usar_tls = str(cfg.get("SMTP_USE_TLS", "true")).strip().lower() in ("1", "true", "sim", "yes")
    verificar_certificado = str(cfg.get("SMTP_VERIFY_CERT", "true")).strip().lower() in ("1", "true", "sim", "yes")

    if usar_tls:
        if verificar_certificado:
            contexto = ssl.create_default_context()
        else:
            # Necessário para servidores locais com certificado autoassinado
            contexto = ssl._create_unverified_context()
        servidor.starttls(context=contexto)

    usuario = cfg.get("SMTP_USER", "")
    senha = cfg.get("SMTP_PASSWORD", "")
    if usuario and senha:
        servidor.login(usuario, senha)

    return servidor


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Disparador de e-mail em massa")
    parser.add_argument("--config", default="config.env", help="Caminho do arquivo de configuração")
    parser.add_argument("--limit", type=int, default=None, help="Sobrescreve BATCH_SIZE do config")
    parser.add_argument("--test", metavar="EMAIL", help="Envia apenas 1 e-mail de teste para este endereço")
    parser.add_argument("--dry-run", action="store_true", help="Simula o envio sem realmente enviar")
    parser.add_argument("--reset-log", action="store_true", help="Limpa o histórico de e-mails já enviados")
    args = parser.parse_args()

    cfg = carregar_config(args.config)
    log = LogEnvios(cfg.get("SENT_LOG_DB", "sent_log.sqlite"))

    if args.reset_log:
        log.resetar()
        print("Histórico de envios limpo.")
        log.fechar()
        return

    # ---- Modo teste: manda 1 e-mail e sai ----
    if args.test:
        print(f"Enviando e-mail de teste para {args.test} ...")
        contato_teste = Contato(email=args.test, nome="Teste")
        if args.dry_run:
            print("(dry-run) E-mail NÃO enviado de verdade.")
            print(montar_email(cfg, contato_teste).as_string()[:500])
        else:
            servidor = conectar_smtp(cfg)
            ok = enviar_um(servidor, cfg, contato_teste, int(cfg.get("MAX_RETRIES", 3)))
            servidor.quit()
            print("Sucesso!" if ok else "Falhou.")
        log.fechar()
        return

    # ---- Carrega contatos autorizados ----
    print("Carregando contatos...")
    contatos = carregar_contatos(cfg)
    print(f"Total de contatos autorizados encontrados: {len(contatos)}")

    pendentes = [c for c in contatos if not log.ja_enviado(c.email)]
    print(f"Já enviados anteriormente: {len(contatos) - len(pendentes)}")
    print(f"Pendentes de envio: {len(pendentes)}")

    tamanho_lote = args.limit or int(cfg.get("BATCH_SIZE", 500))
    lote = pendentes[:tamanho_lote]
    print(f"Enviando lote de {len(lote)} e-mails nesta execução...\n")

    if not lote:
        print("Nada a enviar. Fim.")
        log.fechar()
        return

    if args.dry_run:
        print("(dry-run) Nenhum e-mail será enviado de verdade. Lista de destinatários:")
        for c in lote:
            print(f"  - {c.email} ({c.nome})")
        log.fechar()
        return

    delay = float(cfg.get("DELAY_BETWEEN_EMAILS", 0.5))
    max_tentativas = int(cfg.get("MAX_RETRIES", 3))

    servidor = conectar_smtp(cfg)
    sucessos, falhas = 0, 0
    try:
        for i, contato in enumerate(lote, 1):
            ok = enviar_um(servidor, cfg, contato, max_tentativas)
            log.registrar(contato.email, "sucesso" if ok else "falha")
            if ok:
                sucessos += 1
                print(f"[{i}/{len(lote)}] OK  -> {contato.email}")
            else:
                falhas += 1
                print(f"[{i}/{len(lote)}] FALHOU -> {contato.email}")
            time.sleep(delay)
    finally:
        servidor.quit()

    print(f"\nConcluído. Sucesso: {sucessos} | Falhas: {falhas}")
    print(f"Total histórico enviado com sucesso: {log.total_enviados_sucesso()}")
    log.fechar()


if __name__ == "__main__":
    main()
