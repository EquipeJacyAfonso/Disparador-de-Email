#!/usr/bin/env python3
"""
Disparador de E-mail — aplicação única com interface web.

    pip install flask --break-system-packages
    python email_dispatcher_app.py
    # depois abra http://localhost:5000

Recursos:
- Múltiplas contas de envio (Gmail, Outlook, etc.) com rotação e limite diário
- Contatos editáveis direto na tela (além de upload de CSV), com segmentação
- Prévia do HTML do e-mail
- Upload de imagens para usar no corpo do e-mail
- Rastreamento de abertura (pixel invisível) — só funciona de verdade se o
  servidor for acessível publicamente (veja campo "URL pública" na tela)
"""

import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import quote

from flask import Flask, request, jsonify, Response, send_from_directory
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR))
DATA_DIR.mkdir(parents=True, exist_ok=True)

CONFIG_PATH = DATA_DIR / "config.json"
BANCO_PATH = DATA_DIR / "sent_log.sqlite"
PASTA_IMAGENS = DATA_DIR / "imagens"
PASTA_IMAGENS.mkdir(parents=True, exist_ok=True)

PIXEL_GIF_1X1 = bytes.fromhex(
    "47494638396101000100800000ffffff00000021f90401000000002c00000000010001000002024401003b"
)

DEFAULT_CONFIG = {
    "contas": [],
    "email_subject": "Assunto do seu e-mail",
    "email_body_html": (
        "<h2>Olá{{saudacao_nome}}!</h2>"
        "<p>Este é o conteúdo do seu e-mail. Edite este texto na tela de configuração.</p>"
    ),
    "batch_size": 500,
    "delay_between_emails": 0.5,
    "max_retries": 3,
    "url_publica_base": "",
    "chave_secreta_unsub": "",
}

REGEX_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

PROVEDORES_CONHECIDOS = {
    "gmail.com": {"host": "smtp.gmail.com", "port": 587},
    "outlook.com": {"host": "smtp.office365.com", "port": 587},
    "hotmail.com": {"host": "smtp.office365.com", "port": 587},
    "yahoo.com": {"host": "smtp.mail.yahoo.com", "port": 587},
}

EXTENSOES_IMAGEM_PERMITIDAS = {"png", "jpg", "jpeg", "gif", "webp"}

app = Flask(__name__)

PROGRESSO = {
    "rodando": False,
    "total_lote": 0,
    "enviados": 0,
    "falhas": 0,
    "log": [],
    "concluido": False,
    "parado_por_limite": False,
}
PROGRESSO_LOCK = threading.Lock()


@dataclass
class Contato:
    email: str
    nome: str = ""
    segmento: str = ""


def carregar_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            dados = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            cfg = dict(DEFAULT_CONFIG)
            cfg.update(dados)
        except (json.JSONDecodeError, OSError):
            cfg = dict(DEFAULT_CONFIG)
    else:
        cfg = dict(DEFAULT_CONFIG)

    if not cfg.get("chave_secreta_unsub"):
        cfg["chave_secreta_unsub"] = secrets.token_hex(16)
        salvar_config(cfg)

    return cfg


def salvar_config(cfg: dict):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def gerar_token_unsub(cfg: dict, email: str) -> str:
    chave = cfg["chave_secreta_unsub"].encode()
    return hmac.new(chave, email.strip().lower().encode(), hashlib.sha256).hexdigest()[:32]


def verificar_token_unsub(cfg: dict, email: str, token: str) -> bool:
    esperado = gerar_token_unsub(cfg, email)
    return hmac.compare_digest(esperado, token or "")


def validar_formato_email(email: str) -> bool:
    return bool(REGEX_EMAIL.match(email.strip()))


def detectar_provedor(email: str) -> dict:
    dominio = email.split("@")[-1].lower().strip()
    return PROVEDORES_CONHECIDOS.get(dominio, {"host": "", "port": 587})


def conectar_bd() -> sqlite3.Connection:
    conn = sqlite3.connect(BANCO_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS contatos (
            email TEXT PRIMARY KEY, nome TEXT DEFAULT '', segmento TEXT DEFAULT '',
            autorizado INTEGER DEFAULT 1)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS enviados (
            email TEXT PRIMARY KEY, enviado_em TEXT DEFAULT CURRENT_TIMESTAMP,
            status TEXT, conta_usada TEXT)"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS envios_diarios (
            conta_email TEXT, data TEXT, quantidade INTEGER DEFAULT 0,
            PRIMARY KEY (conta_email, data))"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS rastreio_abertura (
            token TEXT PRIMARY KEY, email TEXT, enviado_em TEXT DEFAULT CURRENT_TIMESTAMP,
            aberto_em TEXT)"""
    )
    conn.commit()
    return conn


def contato_upsert(conn, email, nome="", segmento="", autorizado=True):
    conn.execute(
        """INSERT INTO contatos (email, nome, segmento, autorizado) VALUES (?, ?, ?, ?)
        ON CONFLICT(email) DO UPDATE SET nome=excluded.nome, segmento=excluded.segmento,
        autorizado=excluded.autorizado""",
        (email.strip(), nome.strip(), segmento.strip(), 1 if autorizado else 0),
    )
    conn.commit()


def contato_remover(conn, email):
    conn.execute("DELETE FROM contatos WHERE email = ?", (email,))
    conn.commit()


def marcar_desautorizado(conn, email: str) -> bool:
    cur = conn.execute("SELECT 1 FROM contatos WHERE email = ?", (email,))
    if cur.fetchone() is None:
        # contato pode ter vindo só de um envio (não estar na tabela de contatos ainda)
        conn.execute(
            "INSERT INTO contatos (email, nome, segmento, autorizado) VALUES (?, '', '', 0)",
            (email,),
        )
    else:
        conn.execute("UPDATE contatos SET autorizado = 0 WHERE email = ?", (email,))
    conn.commit()
    return True


def listar_contatos(conn, segmento=None, apenas_autorizados=True):
    query = "SELECT email, nome, segmento FROM contatos WHERE 1=1"
    params = []
    if apenas_autorizados:
        query += " AND autorizado = 1"
    if segmento and segmento != "__todos__":
        query += " AND segmento = ?"
        params.append(segmento)
    query += " ORDER BY email"
    cur = conn.execute(query, params)
    return [Contato(email=r[0], nome=r[1] or "", segmento=r[2] or "") for r in cur.fetchall()]


def listar_segmentos(conn):
    cur = conn.execute("SELECT DISTINCT segmento FROM contatos WHERE segmento != '' ORDER BY segmento")
    return [r[0] for r in cur.fetchall()]


def ja_enviado(conn, email):
    cur = conn.execute("SELECT 1 FROM enviados WHERE email = ? AND status = 'sucesso'", (email,))
    return cur.fetchone() is not None


def registrar_envio(conn, email, status, conta_usada=""):
    conn.execute(
        "INSERT OR REPLACE INTO enviados (email, status, conta_usada) VALUES (?, ?, ?)",
        (email, status, conta_usada),
    )
    conn.commit()


def resetar_log(conn):
    conn.execute("DELETE FROM enviados")
    conn.execute("DELETE FROM rastreio_abertura")
    conn.commit()


def contagem_hoje(conn, conta_email):
    hoje = date.today().isoformat()
    cur = conn.execute(
        "SELECT quantidade FROM envios_diarios WHERE conta_email = ? AND data = ?", (conta_email, hoje)
    )
    linha = cur.fetchone()
    return linha[0] if linha else 0


def incrementar_contagem_hoje(conn, conta_email):
    hoje = date.today().isoformat()
    conn.execute(
        """INSERT INTO envios_diarios (conta_email, data, quantidade) VALUES (?, ?, 1)
        ON CONFLICT(conta_email, data) DO UPDATE SET quantidade = quantidade + 1""",
        (conta_email, hoje),
    )
    conn.commit()


def criar_token_rastreio(conn, email):
    token = uuid.uuid4().hex
    conn.execute("INSERT INTO rastreio_abertura (token, email) VALUES (?, ?)", (token, email))
    conn.commit()
    return token


def marcar_aberto(conn, token):
    cur = conn.execute("SELECT aberto_em FROM rastreio_abertura WHERE token = ?", (token,))
    linha = cur.fetchone()
    if linha is None:
        return False
    if linha[0] is None:
        conn.execute("UPDATE rastreio_abertura SET aberto_em = CURRENT_TIMESTAMP WHERE token = ?", (token,))
        conn.commit()
    return True


def estatisticas_abertura(conn):
    total = conn.execute("SELECT COUNT(*) FROM rastreio_abertura").fetchone()[0]
    abertos = conn.execute("SELECT COUNT(*) FROM rastreio_abertura WHERE aberto_em IS NOT NULL").fetchone()[0]
    return {"total_enviados_rastreados": total, "total_abertos": abertos}


def listar_rastreio(conn, limite=200):
    cur = conn.execute(
        "SELECT email, enviado_em, aberto_em FROM rastreio_abertura ORDER BY enviado_em DESC LIMIT ?",
        (limite,),
    )
    return [{"email": r[0], "enviado_em": r[1], "aberto_em": r[2]} for r in cur.fetchall()]


def parsear_csv(conteudo_texto):
    """Retorna (contatos_validos_unicos, emails_invalidos, quantidade_duplicados)."""
    leitor = csv.DictReader(io.StringIO(conteudo_texto))
    colunas = {c.lower().strip(): c for c in (leitor.fieldnames or [])}
    col_email = colunas.get("email")
    col_nome = colunas.get("nome")
    col_segmento = colunas.get("segmento") or colunas.get("grupo") or colunas.get("tag")
    col_autorizado = colunas.get("autorizado")
    if not col_email:
        raise ValueError("O CSV precisa ter pelo menos uma coluna 'email'.")

    vistos = {}
    invalidos = []
    duplicados = 0

    for linha in leitor:
        email = (linha.get(col_email) or "").strip()
        if not email:
            continue
        if not validar_formato_email(email):
            invalidos.append(email)
            continue
        if col_autorizado:
            autorizado_txt = str(linha.get(col_autorizado, "1")).strip().lower()
            if autorizado_txt not in ("1", "true", "sim", "yes"):
                continue
        nome = (linha.get(col_nome) or "").strip() if col_nome else ""
        segmento = (linha.get(col_segmento) or "").strip() if col_segmento else ""
        chave = email.lower()
        if chave in vistos:
            duplicados += 1
        vistos[chave] = Contato(email=email, nome=nome, segmento=segmento)

    return list(vistos.values()), invalidos, duplicados


def montar_email(cfg, conta, contato, token_rastreio=None):
    html = cfg["email_body_html"]
    assunto = cfg["email_subject"]
    saudacao_nome = f", {contato.nome}" if contato.nome else ""
    html = (
        html.replace("{{assunto}}", assunto)
        .replace("{{nome}}", contato.nome)
        .replace("{{saudacao_nome}}", saudacao_nome)
    )
    url_base = (cfg.get("url_publica_base") or "").rstrip("/")

    token_unsub = gerar_token_unsub(cfg, contato.email)
    link_unsub = f"{url_base}/unsubscribe?email={quote(contato.email)}&token={token_unsub}"
    html += (
        '<hr style="margin-top:32px;border:none;border-top:1px solid #ddd;">'
        '<p style="font-size:11px;color:#888;">'
        f'Não deseja mais receber nossos e-mails? '
        f'<a href="{link_unsub}" style="color:#888;">Cancelar inscrição</a></p>'
    )

    if token_rastreio and url_base:
        html += f'<img src="{url_base}/track/{token_rastreio}.gif" width="1" height="1" style="display:none" alt="">'
    msg = MIMEMultipart("alternative")
    msg["Subject"] = assunto
    nome_remetente = conta.get("nome_remetente") or ""
    msg["From"] = f"{nome_remetente} <{conta['email']}>" if nome_remetente else conta["email"]
    msg["To"] = contato.email
    msg.attach(MIMEText(html, "html", "utf-8"))
    return msg


def conectar_smtp(conta):
    servidor = smtplib.SMTP(conta["smtp_host"], int(conta["smtp_port"]), timeout=30)
    if conta.get("smtp_use_tls", True):
        contexto = ssl.create_default_context() if conta.get("smtp_verify_cert", True) else ssl._create_unverified_context()
        servidor.starttls(context=contexto)
    servidor.login(conta["email"], conta["senha"])
    return servidor


def enviar_um(servidor, cfg, conta, contato, max_tentativas, token_rastreio=None):
    msg = montar_email(cfg, conta, contato, token_rastreio)
    for tentativa in range(1, max_tentativas + 1):
        try:
            servidor.sendmail(conta["email"], [contato.email], msg.as_string())
            return True
        except smtplib.SMTPException:
            time.sleep(1.5 * tentativa)
    return False


def worker_envio_lote(cfg, contas, lote):
    conn = conectar_bd()
    delay = float(cfg.get("delay_between_emails", 0.5))
    max_tentativas = int(cfg.get("max_retries", 3))
    rastreio_ativo = bool((cfg.get("url_publica_base") or "").strip())

    conexoes = {}
    for conta in contas:
        try:
            conexoes[conta["email"]] = conectar_smtp(conta)
        except Exception as e:
            with PROGRESSO_LOCK:
                PROGRESSO["log"].append(f"AVISO: não foi possível conectar em {conta['email']}: {e}")

    if not conexoes:
        with PROGRESSO_LOCK:
            PROGRESSO["log"].append("ERRO: nenhuma conta conseguiu conectar. Envio abortado.")
            PROGRESSO["rodando"] = False
            PROGRESSO["concluido"] = True
        conn.close()
        return

    indice_conta = 0
    contas_disponiveis = [c for c in contas if c["email"] in conexoes]

    try:
        for contato in lote:
            conta_escolhida = None
            tentativas_rodada = 0
            while tentativas_rodada < len(contas_disponiveis):
                candidata = contas_disponiveis[indice_conta % len(contas_disponiveis)]
                indice_conta += 1
                tentativas_rodada += 1
                limite = int(candidata.get("limite_diario", 400))
                if contagem_hoje(conn, candidata["email"]) < limite:
                    conta_escolhida = candidata
                    break
            if conta_escolhida is None:
                with PROGRESSO_LOCK:
                    PROGRESSO["log"].append(
                        "Limite diário de todas as contas atingido. Parando por hoje — "
                        "continue amanhã clicando em Disparar novamente."
                    )
                    PROGRESSO["parado_por_limite"] = True
                break

            token = criar_token_rastreio(conn, contato.email) if rastreio_ativo else None
            servidor = conexoes[conta_escolhida["email"]]
            ok = enviar_um(servidor, cfg, conta_escolhida, contato, max_tentativas, token)
            registrar_envio(conn, contato.email, "sucesso" if ok else "falha", conta_escolhida["email"])
            if ok:
                incrementar_contagem_hoje(conn, conta_escolhida["email"])
            with PROGRESSO_LOCK:
                if ok:
                    PROGRESSO["enviados"] += 1
                    PROGRESSO["log"].append(f"OK   -> {contato.email}  (via {conta_escolhida['email']})")
                else:
                    PROGRESSO["falhas"] += 1
                    PROGRESSO["log"].append(f"FALHOU -> {contato.email}  (via {conta_escolhida['email']})")
                PROGRESSO["log"] = PROGRESSO["log"][-300:]
            time.sleep(delay)
    finally:
        for servidor in conexoes.values():
            try:
                servidor.quit()
            except Exception:
                pass
        conn.close()
        with PROGRESSO_LOCK:
            PROGRESSO["rodando"] = False
            PROGRESSO["concluido"] = True


@app.route("/api/contas", methods=["GET"])
def api_listar_contas():
    cfg = carregar_config()
    conn = conectar_bd()
    contas = []
    for c in cfg.get("contas", []):
        c2 = dict(c)
        c2["senha"] = "•" * 8 if c2.get("senha") else ""
        c2["enviados_hoje"] = contagem_hoje(conn, c["email"])
        contas.append(c2)
    conn.close()
    return jsonify(contas)


@app.route("/api/contas", methods=["POST"])
def api_adicionar_conta():
    dados = request.get_json(force=True)
    email = (dados.get("email") or "").strip()
    senha = (dados.get("senha") or "").strip()
    if not email or "@" not in email or not senha:
        return jsonify({"ok": False, "erro": "E-mail e senha são obrigatórios."}), 400
    provedor = detectar_provedor(email)
    conta = {
        "email": email,
        "senha": senha,
        "nome_remetente": (dados.get("nome_remetente") or "").strip(),
        "smtp_host": (dados.get("smtp_host") or provedor.get("host") or "").strip(),
        "smtp_port": int(dados.get("smtp_port") or provedor.get("port") or 587),
        "smtp_use_tls": dados.get("smtp_use_tls", True),
        "smtp_verify_cert": dados.get("smtp_verify_cert", True),
        "limite_diario": int(dados.get("limite_diario") or 400),
    }
    if not conta["smtp_host"]:
        return jsonify({"ok": False, "erro": "Não reconheci o provedor. Preencha o servidor SMTP manualmente."}), 400
    cfg = carregar_config()
    contas = [c for c in cfg.get("contas", []) if c["email"].lower() != email.lower()]
    contas.append(conta)
    cfg["contas"] = contas
    salvar_config(cfg)
    return jsonify({"ok": True})


@app.route("/api/contas/<email>", methods=["DELETE"])
def api_remover_conta(email):
    cfg = carregar_config()
    cfg["contas"] = [c for c in cfg.get("contas", []) if c["email"].lower() != email.lower()]
    salvar_config(cfg)
    return jsonify({"ok": True})


@app.route("/api/config", methods=["GET"])
def api_get_config():
    cfg = carregar_config()
    return jsonify({k: v for k, v in cfg.items() if k != "contas"})


@app.route("/api/config", methods=["POST"])
def api_salvar_config():
    cfg = carregar_config()
    novos = request.get_json(force=True)
    novos.pop("contas", None)
    cfg.update(novos)
    salvar_config(cfg)
    return jsonify({"ok": True})


@app.route("/api/contatos", methods=["GET"])
def api_listar_contatos():
    segmento = request.args.get("segmento") or "__todos__"
    conn = conectar_bd()
    contatos = listar_contatos(conn, segmento=segmento, apenas_autorizados=False)
    resultado = []
    for c in contatos:
        enviado = ja_enviado(conn, c.email)
        resultado.append({"email": c.email, "nome": c.nome, "segmento": c.segmento, "ja_enviado": enviado})
    conn.close()
    return jsonify(resultado)


@app.route("/api/contatos", methods=["POST"])
def api_adicionar_contato():
    dados = request.get_json(force=True)
    email = (dados.get("email") or "").strip()
    if not email or "@" not in email:
        return jsonify({"ok": False, "erro": "E-mail inválido."}), 400
    conn = conectar_bd()
    contato_upsert(conn, email, nome=dados.get("nome", ""), segmento=dados.get("segmento", ""), autorizado=dados.get("autorizado", True))
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/contatos/<email>", methods=["DELETE"])
def api_remover_contato(email):
    conn = conectar_bd()
    contato_remover(conn, email)
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/upload-csv", methods=["POST"])
def api_upload_csv():
    if "arquivo" not in request.files:
        return jsonify({"ok": False, "erro": "Nenhum arquivo enviado."}), 400
    arquivo = request.files["arquivo"]
    conteudo = arquivo.read().decode("utf-8-sig", errors="replace")
    try:
        contatos, invalidos, duplicados = parsear_csv(conteudo)
    except ValueError as e:
        return jsonify({"ok": False, "erro": str(e)}), 400
    conn = conectar_bd()
    for c in contatos:
        contato_upsert(conn, c.email, nome=c.nome, segmento=c.segmento, autorizado=True)
    conn.close()
    return jsonify({
        "ok": True,
        "total": len(contatos),
        "invalidos": len(invalidos),
        "lista_invalidos": invalidos[:30],
        "duplicados": duplicados,
    })


@app.route("/api/segmentos", methods=["GET"])
def api_listar_segmentos():
    conn = conectar_bd()
    segmentos = listar_segmentos(conn)
    conn.close()
    return jsonify(segmentos)


@app.route("/api/resumo", methods=["GET"])
def api_resumo():
    segmento = request.args.get("segmento") or "__todos__"
    conn = conectar_bd()
    contatos = listar_contatos(conn, segmento=segmento, apenas_autorizados=True)
    enviados = sum(1 for c in contatos if ja_enviado(conn, c.email))
    conn.close()
    return jsonify({"total_autorizados": len(contatos), "ja_enviados": enviados, "pendentes": len(contatos) - enviados})


@app.route("/api/reset-log", methods=["POST"])
def api_reset_log():
    conn = conectar_bd()
    resetar_log(conn)
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/upload-imagem", methods=["POST"])
def api_upload_imagem():
    if "arquivo" not in request.files:
        return jsonify({"ok": False, "erro": "Nenhuma imagem enviada."}), 400
    arquivo = request.files["arquivo"]
    nome_original = secure_filename(arquivo.filename or "")
    extensao = nome_original.rsplit(".", 1)[-1].lower() if "." in nome_original else ""
    if extensao not in EXTENSOES_IMAGEM_PERMITIDAS:
        return jsonify({"ok": False, "erro": "Formato não suportado (use png, jpg, jpeg, gif ou webp)."}), 400
    nome_arquivo = f"{uuid.uuid4().hex}.{extensao}"
    arquivo.save(PASTA_IMAGENS / nome_arquivo)
    cfg = carregar_config()
    url_base = (cfg.get("url_publica_base") or "").rstrip("/")
    url = f"{url_base}/imagens/{nome_arquivo}" if url_base else f"/imagens/{nome_arquivo}"
    return jsonify({"ok": True, "url": url, "aviso_local": not bool(url_base)})


@app.route("/imagens/<nome_arquivo>")
def servir_imagem(nome_arquivo):
    return send_from_directory(PASTA_IMAGENS, nome_arquivo)


@app.route("/unsubscribe")
def unsubscribe():
    email = (request.args.get("email") or "").strip()
    token = request.args.get("token") or ""
    cfg = carregar_config()

    if not email or not verificar_token_unsub(cfg, email, token):
        return Response(
            "<h3>Link inválido ou expirado.</h3>", mimetype="text/html", status=400
        )

    conn = conectar_bd()
    marcar_desautorizado(conn, email)
    conn.close()

    return Response(
        f"""<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8">
        <title>Descadastro confirmado</title></head>
        <body style="font-family:sans-serif; max-width:480px; margin:60px auto; text-align:center; color:#333;">
        <h2>Inscrição cancelada</h2>
        <p>O e-mail <b>{email}</b> não receberá mais nossas mensagens.</p>
        </body></html>""",
        mimetype="text/html",
    )


@app.route("/track/<token>.gif")
def track_abertura(token):
    conn = conectar_bd()
    marcar_aberto(conn, token)
    conn.close()
    return Response(PIXEL_GIF_1X1, mimetype="image/gif")


@app.route("/api/rastreio", methods=["GET"])
def api_rastreio():
    conn = conectar_bd()
    stats = estatisticas_abertura(conn)
    itens = listar_rastreio(conn)
    conn.close()
    return jsonify({"estatisticas": stats, "itens": itens})


@app.route("/api/test-send", methods=["POST"])
def api_test_send():
    corpo = request.get_json(force=True)
    email_teste = (corpo.get("email") or "").strip()
    conta_email = (corpo.get("conta_email") or "").strip()
    if not email_teste or "@" not in email_teste:
        return jsonify({"ok": False, "erro": "E-mail de teste inválido."}), 400
    cfg = carregar_config()
    contas = cfg.get("contas", [])
    if not contas:
        return jsonify({"ok": False, "erro": "Cadastre ao menos uma conta de envio primeiro."}), 400
    conta = next((c for c in contas if c["email"] == conta_email), contas[0])
    contato = Contato(email=email_teste, nome="Teste")
    try:
        servidor = conectar_smtp(conta)
        ok = enviar_um(servidor, cfg, conta, contato, int(cfg.get("max_retries", 3)))
        servidor.quit()
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)}), 500
    return jsonify({"ok": True}) if ok else (jsonify({"ok": False, "erro": "Falha ao enviar."}), 500)


@app.route("/api/start-send", methods=["POST"])
def api_start_send():
    with PROGRESSO_LOCK:
        if PROGRESSO["rodando"]:
            return jsonify({"ok": False, "erro": "Já existe um envio em andamento."}), 409
    cfg = carregar_config()
    contas = cfg.get("contas", [])
    if not contas:
        return jsonify({"ok": False, "erro": "Cadastre ao menos uma conta de envio primeiro."}), 400
    corpo = request.get_json(silent=True) or {}
    segmento = corpo.get("segmento") or "__todos__"
    conn = conectar_bd()
    contatos = listar_contatos(conn, segmento=segmento, apenas_autorizados=True)
    pendentes = [c for c in contatos if not ja_enviado(conn, c.email)]
    conn.close()
    if not pendentes:
        return jsonify({"ok": False, "erro": "Nada pendente para enviar (nesse segmento)."}), 400
    tamanho_lote = int(corpo.get("limit") or cfg.get("batch_size", 500))
    lote = pendentes[:tamanho_lote]
    with PROGRESSO_LOCK:
        PROGRESSO["rodando"] = True
        PROGRESSO["concluido"] = False
        PROGRESSO["parado_por_limite"] = False
        PROGRESSO["total_lote"] = len(lote)
        PROGRESSO["enviados"] = 0
        PROGRESSO["falhas"] = 0
        PROGRESSO["log"] = [f"Iniciando envio de {len(lote)} e-mails usando {len(contas)} conta(s)..."]
    thread = threading.Thread(target=worker_envio_lote, args=(cfg, contas, lote), daemon=True)
    thread.start()
    return jsonify({"ok": True, "total_lote": len(lote)})


@app.route("/api/status", methods=["GET"])
def api_status():
    with PROGRESSO_LOCK:
        return jsonify(dict(PROGRESSO))


@app.route("/api/exportar-relatorio", methods=["GET"])
def api_exportar_relatorio():
    segmento = request.args.get("segmento") or "__todos__"
    conn = conectar_bd()

    query = """
        SELECT c.email, c.nome, c.segmento, c.autorizado,
               e.status, e.enviado_em, e.conta_usada,
               (SELECT COUNT(*) FROM rastreio_abertura r WHERE r.email = c.email AND r.aberto_em IS NOT NULL) AS vezes_aberto,
               (SELECT MAX(aberto_em) FROM rastreio_abertura r WHERE r.email = c.email) AS ultimo_aberto_em
        FROM contatos c
        LEFT JOIN enviados e ON e.email = c.email
        WHERE 1=1
    """
    params = []
    if segmento and segmento != "__todos__":
        query += " AND c.segmento = ?"
        params.append(segmento)
    query += " ORDER BY c.email"

    linhas = conn.execute(query, params).fetchall()
    conn.close()

    saida = io.StringIO()
    escritor = csv.writer(saida)
    escritor.writerow([
        "email", "nome", "segmento", "autorizado", "status_envio",
        "enviado_em", "conta_usada", "aberto", "aberto_em"
    ])
    for r in linhas:
        email, nome, segmento_c, autorizado, status, enviado_em, conta_usada, vezes_aberto, ultimo_aberto_em = r
        escritor.writerow([
            email,
            nome or "",
            segmento_c or "",
            "sim" if autorizado else "nao",
            status or "nao_enviado",
            enviado_em or "",
            conta_usada or "",
            "sim" if vezes_aberto else "nao",
            ultimo_aberto_em or "",
        ])

    resposta = Response(saida.getvalue(), mimetype="text/csv")
    resposta.headers["Content-Disposition"] = "attachment; filename=relatorio_envio.csv"
    return resposta


PAGINA_HTML = r"""
<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<title>Disparador de E-mail</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link href="https://cdn.jsdelivr.net/npm/quill@2.0.2/dist/quill.snow.css" rel="stylesheet">
<style>
  :root {
    --bg:#0f1115; --card:#171a21; --border:#2a2f3a; --text:#e6e8eb;
    --muted:#8b93a1; --accent:#4f7cff; --accent-hover:#3d68ec; --ok:#2ecc71; --erro:#e74c3c;
  }
  * { box-sizing: border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;
    background:var(--bg); color:var(--text); padding:24px; }
  .container { max-width: 960px; margin: 0 auto; }
  h1 { font-size: 22px; margin-bottom: 4px; }
  .subtitulo { color: var(--muted); margin-bottom: 24px; font-size: 14px; }
  .card { background:var(--card); border:1px solid var(--border); border-radius:10px; padding:20px; margin-bottom:18px; }
  .card h2 { font-size: 15px; margin: 0 0 14px 0; }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .grid3 { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 12px; }
  label { display:block; font-size:12px; color:var(--muted); margin-bottom:4px; }
  input[type=text], input[type=email], input[type=number], input[type=password], textarea, select {
    width:100%; padding:8px 10px; border-radius:6px; border:1px solid var(--border);
    background:#10131a; color:var(--text); font-size:13px; font-family:inherit;
  }
  textarea { resize: vertical; min-height: 90px; }
  .campo { margin-bottom: 12px; }
  .checkbox-linha { display:flex; align-items:center; gap:8px; font-size:13px; }
  .checkbox-linha input { width:auto; }
  button { background:var(--accent); color:white; border:none; padding:9px 16px; border-radius:6px;
    font-size:13px; cursor:pointer; font-weight:600; }
  button:hover { background: var(--accent-hover); }
  button.secundario { background:transparent; border:1px solid var(--border); color:var(--text); }
  button.secundario:hover { background: #1f2430; }
  button.perigo { background: transparent; border: 1px solid var(--erro); color: var(--erro); padding: 4px 10px; font-size: 12px; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  .linha-botoes { display:flex; gap:10px; flex-wrap:wrap; margin-top:6px; align-items: center; }
  .upload-area { border:2px dashed var(--border); border-radius:8px; padding:16px; text-align:center;
    color:var(--muted); font-size:13px; cursor:pointer; }
  .upload-area.arrastando { border-color: var(--accent); color: var(--text); }
  input[type=file] { display: none; }
  .resumo { display:flex; gap:24px; margin-top:14px; flex-wrap:wrap; }
  .resumo .item { font-size: 13px; }
  .resumo .item b { display: block; font-size: 20px; color: var(--text); }
  .resumo .item span { color: var(--muted); font-size: 11px; text-transform: uppercase; }
  .barra-progresso { width:100%; height:10px; background:#10131a; border-radius:5px; overflow:hidden;
    margin:12px 0; border:1px solid var(--border); }
  .barra-progresso .preenchido { height:100%; background:var(--accent); width:0%; transition:width 0.3s; }
  #log-envio { background:#0b0d12; border:1px solid var(--border); border-radius:6px; padding:10px;
    font-family:"SF Mono",Consolas,monospace; font-size:11.5px; height:180px; overflow-y:auto;
    white-space:pre-wrap; color:var(--muted); }
  .aviso { background:#2a1f10; border:1px solid #4a3520; color:#e0b060; padding:10px 12px;
    border-radius:6px; font-size:12.5px; margin-bottom:14px; }
  .toast { position:fixed; bottom:20px; right:20px; background:var(--card); border:1px solid var(--border);
    padding:12px 16px; border-radius:8px; font-size:13px; display:none; max-width:320px; z-index: 999;}
  .toast.ok { border-color: var(--ok); }
  .toast.erro { border-color: var(--erro); }
  table.tabela-geral { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }
  table.tabela-geral th { text-align:left; color:var(--muted); font-size:11px; text-transform:uppercase;
    padding: 6px 8px; border-bottom: 1px solid var(--border); }
  table.tabela-geral td { padding: 8px; border-bottom: 1px solid var(--border); }
  details { margin-top: 8px; }
  summary { cursor: pointer; color: var(--muted); font-size: 12.5px; }
  .barra-limite { width: 60px; height: 6px; background: #10131a; border-radius: 3px; overflow: hidden; display: inline-block; vertical-align: middle; margin-left: 6px; }
  .barra-limite div { height: 100%; background: var(--accent); }
  .abas { display: flex; gap: 8px; margin-bottom: 14px; }
  .abas button { background: transparent; border: 1px solid var(--border); color: var(--muted); }
  .abas button.ativa { background: var(--accent); color: white; border-color: var(--accent); }
  #preview-html { background: white; border-radius: 6px; width: 100%; height: 320px; border: 1px solid var(--border); }
  #editor-quill { background: white; color: #222; border-radius: 0 0 6px 6px; min-height: 240px; }
  .ql-toolbar.ql-snow { background: #1f2430; border-color: var(--border) !important; border-radius: 6px 6px 0 0; }
  .ql-container.ql-snow { border-color: var(--border) !important; }
  .ql-snow .ql-stroke { stroke: var(--muted); }
  .ql-snow .ql-picker { color: var(--muted); }
  .tabela-scroll { max-height: 280px; overflow-y: auto; }
  .badge { display:inline-block; padding:2px 7px; border-radius:10px; font-size:11px; }
  .badge.sim { background: rgba(46,204,113,0.15); color: var(--ok); }
  .badge.nao { background: rgba(255,255,255,0.06); color: var(--muted); }
  .thumb-imagem { max-width: 90px; max-height: 60px; border-radius: 4px; border: 1px solid var(--border); cursor: pointer; }
  .grade-imagens { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
</style>
</head>
<body>
<div class="container">
  <h1>Disparador de E-mail</h1>
  <p class="subtitulo">Contas de envio, contatos, segmentacao, HTML com imagens e rastreio de abertura.</p>

  <div class="aviso">
    Envie apenas para contatos que autorizaram o recebimento. O rastreio de abertura e as
    imagens no corpo do e-mail so funcionam de verdade se o campo "URL publica" (secao 2) estiver
    preenchido com um endereco acessivel pela internet.
  </div>

  <div class="card">
    <h2>1. Contas de envio</h2>
    <div class="grid">
      <div class="campo"><label>E-mail</label><input type="text" id="nova-conta-email" placeholder="voce@gmail.com"></div>
      <div class="campo"><label>Senha de app</label><input type="password" id="nova-conta-senha" placeholder="senha de app de 16 caracteres"></div>
      <div class="campo"><label>Nome do remetente (opcional)</label><input type="text" id="nova-conta-nome" placeholder="Sua Empresa"></div>
      <div class="campo"><label>Limite de envios por dia</label><input type="number" id="nova-conta-limite" value="400"></div>
    </div>
    <details>
      <summary>Configuracao avancada do servidor</summary>
      <div class="grid" style="margin-top:10px;">
        <div class="campo"><label>Servidor SMTP</label><input type="text" id="nova-conta-host" placeholder="detectado automaticamente"></div>
        <div class="campo"><label>Porta</label><input type="number" id="nova-conta-porta" value="587"></div>
      </div>
      <div class="checkbox-linha"><input type="checkbox" id="nova-conta-tls" checked> Usar STARTTLS</div>
      <div class="checkbox-linha"><input type="checkbox" id="nova-conta-verificar" checked> Validar certificado</div>
    </details>
    <div class="linha-botoes"><button onclick="adicionarConta()">+ Adicionar conta</button></div>
    <table class="tabela-geral" id="tabela-contas">
      <thead><tr><th>E-mail</th><th>Limite/dia</th><th>Enviados hoje</th><th></th></tr></thead>
      <tbody id="corpo-tabela-contas"></tbody>
    </table>
    <div class="linha-botoes" style="margin-top:14px;">
      <select id="select-conta-teste" style="width:220px;"></select>
      <input type="text" id="email-teste" placeholder="destinatario do teste" style="width:220px;">
      <button class="secundario" onclick="enviarTeste()">Enviar e-mail de teste</button>
    </div>
  </div>

  <div class="card">
    <h2>2. Configuracoes gerais</h2>
    <div class="campo">
      <label>URL publica do servidor (necessaria p/ rastreio de abertura e imagens)</label>
      <input type="text" id="url_publica_base" placeholder="https://seudominio.com.br">
    </div>
    <div class="linha-botoes"><button onclick="salvarConfig()">Salvar</button></div>
  </div>

  <div class="card">
    <h2>3. Conteudo do e-mail</h2>
    <div class="campo"><label>Assunto</label><input type="text" id="email_subject"></div>
    <div class="campo">
      <label>Corpo do e-mail - use {{nome}} e {{saudacao_nome}} em qualquer lugar do texto para personalizar. O que voce ve aqui e o que a pessoa vai receber.</label>
      <div id="editor-quill"></div>
      <textarea id="email_body_html" style="display:none;"></textarea>
    </div>
    <div class="upload-area" id="upload-area-imagem" onclick="document.getElementById('imagem-input').click()">
      <div>Clique aqui ou arraste uma imagem para inserir no e-mail (tambem da pra usar o botao de imagem na barra acima)</div>
    </div>
    <input type="file" id="imagem-input" accept=".png,.jpg,.jpeg,.gif,.webp">
    <div class="grade-imagens" id="grade-imagens-recentes"></div>
    <div class="linha-botoes">
      <button onclick="salvarConfig()">Salvar conteudo</button>
      <button class="secundario" onclick="abrirPreviaExemplo()">Ver previa com dados de exemplo</button>
    </div>
  </div>

  <div class="card" id="card-previa-exemplo" style="display:none;">
    <h2>Previa (com "Maria" no lugar de {{nome}})</h2>
    <iframe id="preview-html"></iframe>
    <div class="linha-botoes"><button class="secundario" onclick="document.getElementById('card-previa-exemplo').style.display='none';">Fechar previa</button></div>
  </div>

  <div class="card">
    <h2>4. Contatos</h2>
    <div class="upload-area" id="upload-area-csv" onclick="document.getElementById('arquivo-input').click()">
      <div>Clique aqui ou arraste um .csv (colunas: email, nome, segmento, autorizado)</div>
    </div>
    <input type="file" id="arquivo-input" accept=".csv">
    <details style="margin-top: 12px;">
      <summary>+ Adicionar contato manualmente</summary>
      <div class="grid3" style="margin-top:10px;">
        <div class="campo"><label>E-mail</label><input type="text" id="novo-contato-email"></div>
        <div class="campo"><label>Nome</label><input type="text" id="novo-contato-nome"></div>
        <div class="campo"><label>Segmento (opcional)</label><input type="text" id="novo-contato-segmento" placeholder="ex: clientes-vip"></div>
      </div>
      <div class="linha-botoes"><button onclick="adicionarContato()">Adicionar</button></div>
    </details>
    <div class="linha-botoes" style="margin-top: 14px;">
      <label style="margin:0;">Filtrar por segmento:</label>
      <select id="select-segmento" onchange="atualizarResumo()"></select>
      <button class="secundario" onclick="carregarTabelaContatos()">Ver lista de contatos</button>
      <button class="secundario" onclick="exportarRelatorio()">Exportar relatorio (CSV)</button>
      <button class="secundario" onclick="resetarLog()">Limpar historico de enviados</button>
    </div>
    <div class="aviso" style="margin-top:12px;">
      Todo e-mail enviado inclui automaticamente um link de "Cancelar inscricao" no rodape.
      Quem clicar e marcado como nao-autorizado e nao recebe mais nada.
    </div>
    <div class="resumo" id="resumo">
      <div class="item"><b id="r-total">-</b><span>Autorizados (segmento)</span></div>
      <div class="item"><b id="r-enviados">-</b><span>Ja enviados</span></div>
      <div class="item"><b id="r-pendentes">-</b><span>Pendentes</span></div>
    </div>
    <div class="tabela-scroll">
      <table class="tabela-geral" id="tabela-contatos" style="display:none;">
        <thead><tr><th>E-mail</th><th>Nome</th><th>Segmento</th><th>Enviado</th><th></th></tr></thead>
        <tbody id="corpo-tabela-contatos"></tbody>
      </table>
    </div>
  </div>

  <div class="card">
    <h2>5. Parametros e disparo</h2>
    <div class="grid">
      <div class="campo"><label>Tamanho do lote</label><input type="number" id="batch_size"></div>
      <div class="campo"><label>Pausa entre e-mails (segundos)</label><input type="number" step="0.1" id="delay_between_emails"></div>
    </div>
    <div class="linha-botoes">
      <button onclick="salvarConfig()">Salvar parametros</button>
      <button id="btn-disparar" onclick="dispararLote()">Disparar lote (segmento selecionado)</button>
    </div>
    <div class="barra-progresso"><div class="preenchido" id="barra"></div></div>
    <div class="resumo">
      <div class="item"><b id="p-enviados">0</b><span>Enviados</span></div>
      <div class="item"><b id="p-falhas">0</b><span>Falhas</span></div>
      <div class="item"><b id="p-total">0</b><span>Total do lote</span></div>
    </div>
    <div id="log-envio"></div>
  </div>

  <div class="card">
    <h2>6. Rastreamento de abertura</h2>
    <div class="resumo" id="resumo-rastreio">
      <div class="item"><b id="ra-enviados">-</b><span>E-mails rastreados</span></div>
      <div class="item"><b id="ra-abertos">-</b><span>Abertos</span></div>
    </div>
    <div class="linha-botoes"><button class="secundario" onclick="carregarRastreio()">Atualizar</button></div>
    <div class="tabela-scroll">
      <table class="tabela-geral" id="tabela-rastreio">
        <thead><tr><th>E-mail</th><th>Enviado em</th><th>Aberto</th></tr></thead>
        <tbody id="corpo-tabela-rastreio"></tbody>
      </table>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
function mostrarToast(msg, tipo) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.className = 'toast ' + tipo; t.style.display = 'block';
  setTimeout(() => t.style.display = 'none', 4000);
}

let quill = null;

function inicializarEditor() {
  quill = new Quill('#editor-quill', {
    theme: 'snow',
    placeholder: 'Escreva o conteudo do seu e-mail aqui...',
    modules: {
      toolbar: [
        [{ header: [1, 2, 3, false] }],
        ['bold', 'italic', 'underline', 'strike'],
        [{ color: [] }, { background: [] }],
        [{ list: 'ordered' }, { list: 'bullet' }],
        [{ align: [] }],
        ['link', 'image'],
        ['clean'],
      ],
    },
  });
  // mantem o textarea oculto sempre sincronizado (e' o que e' salvo/enviado)
  quill.on('text-change', () => {
    document.getElementById('email_body_html').value = quill.root.innerHTML;
  });
  // botao de imagem da propria barra do Quill usa nosso upload
  const botaoImagem = document.querySelector('.ql-image');
  if (botaoImagem) botaoImagem.addEventListener('click', () => document.getElementById('imagem-input').click());
}

async function carregarConfig() {
  const r = await fetch('/api/config');
  const cfg = await r.json();
  document.getElementById('email_subject').value = cfg.email_subject || '';
  document.getElementById('email_body_html').value = cfg.email_body_html || '';
  quill.root.innerHTML = cfg.email_body_html || '';
  document.getElementById('batch_size').value = cfg.batch_size || 500;
  document.getElementById('delay_between_emails').value = cfg.delay_between_emails ?? 0.5;
  document.getElementById('url_publica_base').value = cfg.url_publica_base || '';
}

async function salvarConfig() {
  const corpoHtml = quill ? quill.root.innerHTML : document.getElementById('email_body_html').value;
  const cfg = {
    email_subject: document.getElementById('email_subject').value,
    email_body_html: corpoHtml,
    batch_size: parseInt(document.getElementById('batch_size').value || '500'),
    delay_between_emails: parseFloat(document.getElementById('delay_between_emails').value || '0.5'),
    url_publica_base: document.getElementById('url_publica_base').value.trim(),
  };
  const r = await fetch('/api/config', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(cfg)});
  const d = await r.json();
  if (d.ok) mostrarToast('Salvo.', 'ok');
}

function abrirPreviaExemplo() {
  const html = quill.root.innerHTML
    .replaceAll('{{nome}}', 'Maria').replaceAll('{{saudacao_nome}}', ', Maria');
  document.getElementById('preview-html').srcdoc = html;
  document.getElementById('card-previa-exemplo').style.display = 'block';
  document.getElementById('card-previa-exemplo').scrollIntoView({behavior: 'smooth'});
}

async function carregarContas() {
  const r = await fetch('/api/contas');
  const contas = await r.json();
  const corpo = document.getElementById('corpo-tabela-contas');
  const select = document.getElementById('select-conta-teste');
  corpo.innerHTML = ''; select.innerHTML = '';
  contas.forEach(c => {
    const pct = Math.min(100, Math.round((c.enviados_hoje / c.limite_diario) * 100));
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${c.email}</td><td>${c.limite_diario}</td>
      <td>${c.enviados_hoje} <span class="barra-limite"><div style="width:${pct}%"></div></span></td>
      <td><button class="perigo" onclick="removerConta('${c.email}')">Remover</button></td>`;
    corpo.appendChild(tr);
    const opt = document.createElement('option'); opt.value = c.email; opt.textContent = c.email;
    select.appendChild(opt);
  });
  if (contas.length === 0) corpo.innerHTML = '<tr><td colspan="4" style="color:var(--muted);">Nenhuma conta cadastrada.</td></tr>';
}

async function adicionarConta() {
  const email = document.getElementById('nova-conta-email').value.trim();
  const senha = document.getElementById('nova-conta-senha').value.trim();
  const nome_remetente = document.getElementById('nova-conta-nome').value.trim();
  const limite_diario = parseInt(document.getElementById('nova-conta-limite').value || '400');
  const smtp_host = document.getElementById('nova-conta-host').value.trim();
  const smtp_port = parseInt(document.getElementById('nova-conta-porta').value || '587');
  const smtp_use_tls = document.getElementById('nova-conta-tls').checked;
  const smtp_verify_cert = document.getElementById('nova-conta-verificar').checked;
  if (!email || !senha) { mostrarToast('Preencha e-mail e senha.', 'erro'); return; }
  const r = await fetch('/api/contas', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({email, senha, nome_remetente, limite_diario, smtp_host, smtp_port, smtp_use_tls, smtp_verify_cert})});
  const d = await r.json();
  if (d.ok) {
    mostrarToast('Conta adicionada.', 'ok');
    document.getElementById('nova-conta-email').value = '';
    document.getElementById('nova-conta-senha').value = '';
    document.getElementById('nova-conta-nome').value = '';
    carregarContas();
  } else mostrarToast('Erro: ' + d.erro, 'erro');
}

async function removerConta(email) {
  if (!confirm('Remover a conta ' + email + '?')) return;
  await fetch('/api/contas/' + encodeURIComponent(email), {method:'DELETE'});
  carregarContas();
}

async function enviarTeste() {
  const email = document.getElementById('email-teste').value.trim();
  const conta_email = document.getElementById('select-conta-teste').value;
  if (!email) { mostrarToast('Informe o destinatario do teste.', 'erro'); return; }
  mostrarToast('Enviando teste...', 'ok');
  const r = await fetch('/api/test-send', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({email, conta_email})});
  const d = await r.json();
  mostrarToast(d.ok ? 'E-mail de teste enviado!' : 'Erro: ' + d.erro, d.ok ? 'ok' : 'erro');
}

async function enviarImagem(arquivo) {
  const formData = new FormData();
  formData.append('arquivo', arquivo);
  const r = await fetch('/api/upload-imagem', {method:'POST', body: formData});
  const d = await r.json();
  if (!d.ok) { mostrarToast('Erro: ' + d.erro, 'erro'); return; }
  const range = quill.getSelection(true) || {index: quill.getLength()};
  quill.insertEmbed(range.index, 'image', d.url, 'user');
  quill.setSelection(range.index + 1);
  if (d.aviso_local) mostrarToast('Imagem inserida (so aparece na previa local; configure "URL publica" para funcionar de verdade).', 'ok');
  else mostrarToast('Imagem inserida.', 'ok');
  atualizarGradeImagens(d.url);
}

function atualizarGradeImagens(url) {
  const grade = document.getElementById('grade-imagens-recentes');
  const img = document.createElement('img');
  img.src = url; img.className = 'thumb-imagem';
  img.title = 'Clique para inserir novamente';
  img.onclick = () => {
    const range = quill.getSelection(true) || {index: quill.getLength()};
    quill.insertEmbed(range.index, 'image', url, 'user');
    quill.setSelection(range.index + 1);
    mostrarToast('Imagem inserida.', 'ok');
  };
  grade.prepend(img);
}

document.getElementById('imagem-input').addEventListener('change', (e) => {
  if (e.target.files[0]) enviarImagem(e.target.files[0]);
});
const areaImagem = document.getElementById('upload-area-imagem');
areaImagem.addEventListener('dragover', (e) => { e.preventDefault(); areaImagem.classList.add('arrastando'); });
areaImagem.addEventListener('dragleave', () => areaImagem.classList.remove('arrastando'));
areaImagem.addEventListener('drop', (e) => {
  e.preventDefault(); areaImagem.classList.remove('arrastando');
  if (e.dataTransfer.files[0]) enviarImagem(e.dataTransfer.files[0]);
});

document.getElementById('arquivo-input').addEventListener('change', async (e) => {
  const arquivo = e.target.files[0];
  if (!arquivo) return;
  const formData = new FormData(); formData.append('arquivo', arquivo);
  const r = await fetch('/api/upload-csv', {method:'POST', body: formData});
  const d = await r.json();
  if (d.ok) {
    let msg = d.total + ' contatos validos carregados/atualizados.';
    if (d.duplicados > 0) msg += ' ' + d.duplicados + ' linha(s) duplicada(s) foram mescladas.';
    if (d.invalidos > 0) msg += ' ' + d.invalidos + ' e-mail(s) invalido(s) foram ignorados.';
    mostrarToast(msg, 'ok');
    if (d.invalidos > 0 && d.lista_invalidos.length > 0) {
      console.warn('E-mails invalidos ignorados:', d.lista_invalidos);
    }
    carregarSegmentos(); atualizarResumo(); carregarTabelaContatos();
  }
  else mostrarToast('Erro: ' + d.erro, 'erro');
});

function exportarRelatorio() {
  const segmento = document.getElementById('select-segmento').value;
  const url = segmento && segmento !== '__todos__'
    ? `/api/exportar-relatorio?segmento=${encodeURIComponent(segmento)}`
    : '/api/exportar-relatorio';
  window.location.href = url;
}
const areaCsv = document.getElementById('upload-area-csv');
areaCsv.addEventListener('dragover', (e) => { e.preventDefault(); areaCsv.classList.add('arrastando'); });
areaCsv.addEventListener('dragleave', () => areaCsv.classList.remove('arrastando'));
areaCsv.addEventListener('drop', (e) => {
  e.preventDefault(); areaCsv.classList.remove('arrastando');
  if (e.dataTransfer.files[0]) {
    document.getElementById('arquivo-input').files = e.dataTransfer.files;
    document.getElementById('arquivo-input').dispatchEvent(new Event('change'));
  }
});

async function adicionarContato() {
  const email = document.getElementById('novo-contato-email').value.trim();
  const nome = document.getElementById('novo-contato-nome').value.trim();
  const segmento = document.getElementById('novo-contato-segmento').value.trim();
  if (!email) { mostrarToast('Informe o e-mail.', 'erro'); return; }
  const r = await fetch('/api/contatos', {method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({email, nome, segmento, autorizado: true})});
  const d = await r.json();
  if (d.ok) {
    mostrarToast('Contato adicionado.', 'ok');
    document.getElementById('novo-contato-email').value = '';
    document.getElementById('novo-contato-nome').value = '';
    document.getElementById('novo-contato-segmento').value = '';
    carregarSegmentos(); atualizarResumo(); carregarTabelaContatos();
  } else mostrarToast('Erro: ' + d.erro, 'erro');
}

async function removerContato(email) {
  if (!confirm('Remover ' + email + '?')) return;
  await fetch('/api/contatos/' + encodeURIComponent(email), {method:'DELETE'});
  carregarTabelaContatos(); atualizarResumo();
}

async function carregarSegmentos() {
  const r = await fetch('/api/segmentos');
  const segmentos = await r.json();
  const select = document.getElementById('select-segmento');
  const atual = select.value;
  select.innerHTML = '<option value="__todos__">Todos os contatos</option>';
  segmentos.forEach(s => {
    const opt = document.createElement('option'); opt.value = s; opt.textContent = s;
    select.appendChild(opt);
  });
  if (atual) select.value = atual;
}

async function carregarTabelaContatos() {
  const segmento = document.getElementById('select-segmento').value;
  const url = segmento && segmento !== '__todos__' ? `/api/contatos?segmento=${encodeURIComponent(segmento)}` : '/api/contatos';
  const r = await fetch(url);
  const contatos = await r.json();
  const tabela = document.getElementById('tabela-contatos');
  const corpo = document.getElementById('corpo-tabela-contatos');
  corpo.innerHTML = '';
  contatos.forEach(c => {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${c.email}</td><td>${c.nome || '-'}</td><td>${c.segmento || '-'}</td>
      <td><span class="badge ${c.ja_enviado ? 'sim' : 'nao'}">${c.ja_enviado ? 'Sim' : 'Nao'}</span></td>
      <td><button class="perigo" onclick="removerContato('${c.email}')">Remover</button></td>`;
    corpo.appendChild(tr);
  });
  tabela.style.display = 'table';
}

async function atualizarResumo() {
  const segmento = document.getElementById('select-segmento').value;
  const url = segmento && segmento !== '__todos__' ? `/api/resumo?segmento=${encodeURIComponent(segmento)}` : '/api/resumo';
  const r = await fetch(url);
  const d = await r.json();
  document.getElementById('r-total').textContent = d.total_autorizados;
  document.getElementById('r-enviados').textContent = d.ja_enviados;
  document.getElementById('r-pendentes').textContent = d.pendentes;
}

async function resetarLog() {
  if (!confirm('Isso vai apagar o historico de e-mails ja enviados e o rastreio de abertura. Continuar?')) return;
  await fetch('/api/reset-log', {method:'POST'});
  mostrarToast('Historico limpo.', 'ok');
  atualizarResumo(); carregarTabelaContatos(); carregarRastreio();
}

let polling = null;
async function dispararLote() {
  const btn = document.getElementById('btn-disparar');
  btn.disabled = true;
  const segmento = document.getElementById('select-segmento').value;
  const r = await fetch('/api/start-send', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({segmento})});
  const d = await r.json();
  if (!d.ok) { mostrarToast('Erro: ' + d.erro, 'erro'); btn.disabled = false; return; }
  document.getElementById('p-total').textContent = d.total_lote;
  document.getElementById('log-envio').textContent = '';
  polling = setInterval(atualizarStatus, 800);
}

async function atualizarStatus() {
  const r = await fetch('/api/status');
  const s = await r.json();
  document.getElementById('p-enviados').textContent = s.enviados;
  document.getElementById('p-falhas').textContent = s.falhas;
  document.getElementById('p-total').textContent = s.total_lote;
  const pct = s.total_lote ? Math.round(((s.enviados + s.falhas) / s.total_lote) * 100) : 0;
  document.getElementById('barra').style.width = pct + '%';
  document.getElementById('log-envio').textContent = s.log.join('\n');
  const logDiv = document.getElementById('log-envio'); logDiv.scrollTop = logDiv.scrollHeight;
  if (!s.rodando && s.concluido) {
    clearInterval(polling);
    document.getElementById('btn-disparar').disabled = false;
    mostrarToast('Concluido: ' + s.enviados + ' enviados, ' + s.falhas + ' falhas.', 'ok');
    atualizarResumo(); carregarContas(); carregarTabelaContatos();
  }
}

async function carregarRastreio() {
  const r = await fetch('/api/rastreio');
  const d = await r.json();
  document.getElementById('ra-enviados').textContent = d.estatisticas.total_enviados_rastreados;
  document.getElementById('ra-abertos').textContent = d.estatisticas.total_abertos;
  const corpo = document.getElementById('corpo-tabela-rastreio');
  corpo.innerHTML = '';
  d.itens.forEach(item => {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${item.email}</td><td>${item.enviado_em || '-'}</td>
      <td><span class="badge ${item.aberto_em ? 'sim' : 'nao'}">${item.aberto_em ? 'Sim (' + item.aberto_em + ')' : 'Ainda nao'}</span></td>`;
    corpo.appendChild(tr);
  });
}

carregarContas();
carregarSegmentos().then(atualizarResumo);
carregarRastreio();
</script>
<script src="https://cdn.jsdelivr.net/npm/quill@2.0.2/dist/quill.js"></script>
<script>
inicializarEditor();
carregarConfig();
</script>
</body>
</html>
"""


@app.route("/")
def pagina_inicial():
    return Response(PAGINA_HTML, mimetype="text/html")


if __name__ == "__main__":
    print("Disparador de E-mail rodando em: http://localhost:5000")
    app.run(host="0.0.0.0", port=5000, debug=False)
