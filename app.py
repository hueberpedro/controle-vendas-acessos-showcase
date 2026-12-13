"""Controle de Vendas de Acessos — Empresa de Portaria (exemplo)."""
import csv
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import backup
import db
import rede

FORMAS_PAGAMENTO = ["Pix", "Dinheiro", "Cartão", "Transferência", "Boleto", "Outro"]
EXT_PERMITIDAS = {".pdf", ".png", ".jpg", ".jpeg", ".webp"}
PLACA_RE = re.compile(r"^[A-Z]{3}[0-9][A-Z0-9][0-9]{2}$")  # antiga (ABC1234) e Mercosul (ABC1D23)


def criar_app(testando: bool = False) -> Flask:
    app = Flask(__name__)
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    db.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    chave = db.DATA_DIR / "secret.key"
    if not chave.exists():
        chave.write_text(secrets.token_hex(32))
    app.secret_key = chave.read_text().strip()
    app.config.update(MAX_CONTENT_LENGTH=10 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE="Lax", TESTING=testando,
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=10))
    with db.connect() as c:
        db.init_db(c)

    # ------------------------------------------------------------ infraestrutura
    @app.before_request
    def antes():
        g.db = db.connect()
        g.user = None
        if session.get("uid"):
            u = g.db.execute("SELECT * FROM usuarios WHERE id=? AND ativo=1", (session["uid"],)).fetchone()
            g.user = u
            if not u:
                session.clear()
        if (request.path == "/backup/restaurar" and g.user and g.user["admin"]) or (
                request.path == "/primeiro-acesso/restaurar" and not g.db.execute("SELECT 1 FROM usuarios LIMIT 1").fetchone()):
            request.max_content_length = 500 * 1024 * 1024  # envio de backup (administrador, ou instalação ainda sem usuários)
        if request.method == "POST":
            if not secrets.compare_digest(request.form.get("_csrf", ""), session.get("csrf", "x")):
                abort(400, "Sessão expirada ou formulário inválido. Volte e tente de novo.")
        if g.user and not app.config["TESTING"]:
            _backup_automatico()

    @app.teardown_request
    def depois(_exc):
        c = g.pop("db", None)
        if c:
            c.close()

    trava_backup = threading.Lock()

    def _backup_automatico():
        ultimo = backup.ultimo_backup_em()
        if ultimo is None or datetime.now(db.TZ) - ultimo > timedelta(hours=24):
            # com várias estações, só uma requisição por vez faz o backup (as outras seguem sem esperar)
            if not trava_backup.acquire(blocking=False):
                return
            try:
                ultimo = backup.ultimo_backup_em()
                if ultimo is None or datetime.now(db.TZ) - ultimo > timedelta(hours=24):
                    backup.fazer_backup()
            except Exception as e:  # nunca derruba o sistema por causa do backup
                app.logger.error("Backup automático falhou: %s", e)
            finally:
                trava_backup.release()

    @app.route("/saude")
    def saude():
        """Teste rápido de conexão a partir de outra estação (não exige login nem mostra dados)."""
        return Response("ok", mimetype="text/plain")

    @app.context_processor
    def globais():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return dict(EMPRESA=db.EMPRESA, TITULO=db.TITULO, csrf=session["csrf"], user=g.get("user"))

    @app.template_filter("brl")
    def brl(centavos):
        v = (centavos or 0) / 100
        return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

    @app.template_filter("datebr")
    def datebr(s):
        if not s:
            return ""
        try:
            return datetime.fromisoformat(s).strftime("%d/%m/%Y" + (" %H:%M" if len(s) > 10 else ""))
        except ValueError:
            return s

    def login_obrigatorio(f):
        @wraps(f)
        def w(*a, **k):
            if not g.user:
                return redirect(url_for("login", next=request.path))
            return f(*a, **k)
        return w

    def admin_obrigatorio(f):
        @wraps(f)
        @login_obrigatorio
        def w(*a, **k):
            if not g.user["admin"]:
                abort(403)
            return f(*a, **k)
        return w

    def log(acao, entidade, entidade_id=None, detalhes=None):
        db.registrar_log(g.db, g.user, acao, entidade, entidade_id, detalhes, request.remote_addr)

    def valor_para_centavos(txt):
        t = (txt or "").strip().replace("R$", "").replace(" ", "")
        if not t:
            return None
        if "," in t:
            t = t.replace(".", "").replace(",", ".")
        try:
            v = round(float(t) * 100)
            return v if v >= 0 else None
        except ValueError:
            return None

    def so_digitos(t):
        return re.sub(r"\D", "", t or "")

    def limpa(campo):
        return (request.form.get(campo) or "").strip()

    # ------------------------------------------------------------ login
    @app.route("/primeiro-acesso", methods=["GET", "POST"])
    def primeiro_acesso():
        """Só funciona enquanto não existe nenhum usuário: cria o administrador pelo navegador."""
        if g.db.execute("SELECT 1 FROM usuarios LIMIT 1").fetchone():
            return redirect(url_for("login"))
        if request.method == "POST":
            nome, lg, senha = limpa("nome"), limpa("login"), request.form.get("senha", "")
            if not nome or not lg or len(senha) < 8:
                flash("Informe nome, login e senha com no mínimo 8 caracteres.", "erro")
            elif senha != request.form.get("senha2", ""):
                flash("As senhas não conferem.", "erro")
            else:
                cur = g.db.execute("INSERT INTO usuarios(nome,login,senha_hash,admin,criado_em) VALUES (?,?,?,1,?)",
                                   (nome, lg, generate_password_hash(senha), db.agora()))
                db.registrar_log(g.db, None, "criar", "usuario", cur.lastrowid, {"login": lg, "admin": True, "via": "primeiro acesso"}, request.remote_addr)
                g.db.commit()
                flash("Administrador criado. Entre com o seu login.", "ok")
                return redirect(url_for("login"))
        return render_template("primeiro_acesso.html")

    @app.route("/primeiro-acesso/restaurar", methods=["POST"])
    def primeiro_acesso_restaurar():
        """Instalação nova (ainda sem usuários): permite trazer um backup antes de criar o administrador."""
        if g.db.execute("SELECT 1 FROM usuarios LIMIT 1").fetchone():
            abort(403)
        enviado = request.files.get("arquivo")
        ext = Path(enviado.filename).suffix.lower() if enviado and enviado.filename else ""
        if ext not in (".zip", ".db"):
            flash("Escolha o arquivo .zip de backup (ou o controle.db).", "erro")
            return redirect(url_for("primeiro_acesso"))
        tmp_dir = tempfile.mkdtemp(prefix="restaurar_")
        try:
            caminho = Path(tmp_dir) / ("enviado" + ext)
            enviado.save(caminho)
            g.db.close()
            try:
                r = backup.restaurar(caminho)
            except Exception as e:
                g.db = db.connect()
                flash(f"Não foi possível restaurar: {e}", "erro")
                return redirect(url_for("primeiro_acesso"))
            c = db.connect()
            db.registrar_log(c, None, "restaurar_backup", "sistema", None,
                             {"arquivo": enviado.filename, "via": "primeiro acesso", "comprovantes": r["comprovantes"]}, request.remote_addr)
            c.commit()
            c.close()
            g.db = db.connect()
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        flash("Backup restaurado. Entre com o seu usuário de antes.", "ok")
        return redirect(url_for("login"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not g.db.execute("SELECT 1 FROM usuarios LIMIT 1").fetchone():
            return redirect(url_for("primeiro_acesso"))
        if request.method == "POST":
            lg, senha = limpa("login"), request.form.get("senha", "")
            u = g.db.execute("SELECT * FROM usuarios WHERE login=? AND ativo=1", (lg,)).fetchone()
            if u and check_password_hash(u["senha_hash"], senha):
                session.clear()
                session.permanent = True
                session["uid"] = u["id"]
                g.user = u
                log("login", "usuario", u["id"])
                g.db.commit()
                prox = request.args.get("next") or url_for("vendas")
                return redirect(prox if prox.startswith("/") and not prox.startswith("//") else url_for("vendas"))
            db.registrar_log(g.db, None, "login_falhou", "usuario", None, {"login": lg}, request.remote_addr)
            g.db.commit()
            flash("Usuário ou senha inválidos.", "erro")
        return render_template("login.html")

    @app.route("/sair", methods=["POST"])
    def sair():
        if g.user:
            log("logout", "usuario", g.user["id"])
            g.db.commit()
        session.clear()
        return redirect(url_for("login"))

    @app.route("/")
    @login_obrigatorio
    def index():
        return redirect(url_for("vendas"))

    # ------------------------------------------------------------ condomínios
    CAMPOS_COND = ["nome", "cep", "logradouro", "numero", "complemento", "bairro", "cidade", "uf", "telefone", "zelador"]

    @app.route("/cadastros")
    @login_obrigatorio
    def cadastros():
        return redirect(url_for("condominios"))

    @app.route("/cadastros/condominios", methods=["GET", "POST"])
    @login_obrigatorio
    def condominios():
        edit = None
        if request.method == "POST":
            cid = request.form.get("id")
            d = {c: limpa(c) for c in CAMPOS_COND}
            d["uf"] = d["uf"].upper()
            d["cep"] = so_digitos(d["cep"])
            d["telefone"] = so_digitos(d["telefone"])
            erros = []
            for obrig, rot in [("nome", "Nome do condomínio"), ("logradouro", "Rua/Avenida"), ("numero", "Número"),
                               ("bairro", "Bairro"), ("cidade", "Cidade"), ("uf", "UF"), ("zelador", "Nome do zelador")]:
                if not d[obrig]:
                    erros.append(f"{rot} é obrigatório.")
            if len(d["cep"]) != 8:
                erros.append("CEP deve ter 8 dígitos.")
            if len(d["uf"]) != 2:
                erros.append("UF deve ter 2 letras.")
            if len(d["telefone"]) not in (10, 11):
                erros.append("Telefone deve ter DDD + número (10 ou 11 dígitos).")
            if erros:
                for e in erros:
                    flash(e, "erro")
                d["id"] = cid
                edit = d
            else:
                try:
                    now = db.agora()
                    if cid:
                        antes_ = g.db.execute("SELECT * FROM condominios WHERE id=?", (cid,)).fetchone()
                        if not antes_:
                            abort(404)
                        g.db.execute(
                            "UPDATE condominios SET " + ",".join(f"{c}=?" for c in CAMPOS_COND) + ",atualizado_em=? WHERE id=?",
                            [d[c] for c in CAMPOS_COND] + [now, cid])
                        mud = {c: [antes_[c], d[c]] for c in CAMPOS_COND if antes_[c] != d[c]}
                        log("atualizar", "condominio", int(cid), mud)
                        flash("Condomínio atualizado.", "ok")
                    else:
                        cur = g.db.execute(
                            f"INSERT INTO condominios({','.join(CAMPOS_COND)},criado_em,atualizado_em) VALUES ({','.join('?' * len(CAMPOS_COND))},?,?)",
                            [d[c] for c in CAMPOS_COND] + [now, now])
                        log("criar", "condominio", cur.lastrowid, d)
                        flash("Condomínio cadastrado.", "ok")
                    g.db.commit()
                    return redirect(url_for("condominios"))
                except sqlite3.IntegrityError:
                    g.db.rollback()
                    flash("Já existe um condomínio com esse nome.", "erro")
                    d["id"] = cid
                    edit = d
        elif request.args.get("editar"):
            edit = g.db.execute("SELECT * FROM condominios WHERE id=?", (request.args["editar"],)).fetchone()
        lista = g.db.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM tags t WHERE t.condominio_id=c.id) AS qtd_tags "
            "FROM condominios c ORDER BY c.nome").fetchall()
        return render_template("condominios.html", lista=lista, edit=edit, aba="condominios")

    @app.route("/cadastros/condominios/<int:cid>/apagar", methods=["POST"])
    @admin_obrigatorio
    def condominio_apagar(cid):
        c = g.db.execute("SELECT * FROM condominios WHERE id=?", (cid,)).fetchone()
        if not c:
            abort(404)
        if g.db.execute("SELECT 1 FROM tags WHERE condominio_id=?", (cid,)).fetchone():
            flash("Não é possível apagar: há tags vinculadas a este condomínio.", "erro")
        else:
            g.db.execute("DELETE FROM condominios WHERE id=?", (cid,))
            log("apagar", "condominio", cid, dict(c))
            g.db.commit()
            flash("Condomínio apagado.", "ok")
        return redirect(url_for("condominios"))

    # ------------------------------------------------------------ tipos / valores
    @app.route("/cadastros/tipos", methods=["GET", "POST"])
    @login_obrigatorio
    def tipos():
        if request.method == "POST":
            if not g.user["admin"]:
                abort(403)
            for t in g.db.execute("SELECT * FROM tipos_acesso").fetchall():
                novo = valor_para_centavos(request.form.get(f"valor_{t['id']}"))
                if novo is None:
                    flash(f"Valor inválido para {t['nome']}.", "erro")
                    g.db.rollback()
                    return redirect(url_for("tipos"))
                if novo != t["valor_centavos"]:
                    g.db.execute("UPDATE tipos_acesso SET valor_centavos=? WHERE id=?", (novo, t["id"]))
                    log("alterar_valor", "tipo_acesso", t["id"], {"tipo": t["nome"], "de": t["valor_centavos"], "para": novo})
            g.db.commit()
            flash("Valores salvos. Vendas já feitas mantêm o valor da época.", "ok")
            return redirect(url_for("tipos"))
        lista = g.db.execute("SELECT * FROM tipos_acesso ORDER BY id").fetchall()
        return render_template("tipos.html", lista=lista, aba="tipos")

    # ------------------------------------------------------------ usuários
    @app.route("/cadastros/usuarios", methods=["GET", "POST"])
    @admin_obrigatorio
    def usuarios():
        if request.method == "POST":
            nome, lg, senha = limpa("nome"), limpa("login"), request.form.get("senha", "")
            if not nome or not lg or len(senha) < 8:
                flash("Informe nome, login e senha com no mínimo 8 caracteres.", "erro")
            else:
                try:
                    cur = g.db.execute(
                        "INSERT INTO usuarios(nome,login,senha_hash,admin,criado_em) VALUES (?,?,?,?,?)",
                        (nome, lg, generate_password_hash(senha), 1 if request.form.get("admin") else 0, db.agora()))
                    log("criar", "usuario", cur.lastrowid, {"nome": nome, "login": lg, "admin": bool(request.form.get("admin"))})
                    g.db.commit()
                    flash("Usuário criado.", "ok")
                except sqlite3.IntegrityError:
                    g.db.rollback()
                    flash("Esse login já existe.", "erro")
            return redirect(url_for("usuarios"))
        lista = g.db.execute("SELECT * FROM usuarios ORDER BY nome").fetchall()
        return render_template("usuarios.html", lista=lista, aba="usuarios")

    @app.route("/cadastros/usuarios/<int:uid>/<acao>", methods=["POST"])
    @admin_obrigatorio
    def usuario_acao(uid, acao):
        u = g.db.execute("SELECT * FROM usuarios WHERE id=?", (uid,)).fetchone()
        if not u:
            abort(404)
        if acao == "alternar":
            if uid == g.user["id"]:
                flash("Você não pode desativar o próprio usuário.", "erro")
            else:
                g.db.execute("UPDATE usuarios SET ativo=? WHERE id=?", (0 if u["ativo"] else 1, uid))
                log("desativar" if u["ativo"] else "ativar", "usuario", uid, {"login": u["login"]})
                g.db.commit()
        elif acao == "senha":
            nova = request.form.get("senha", "")
            if len(nova) < 8:
                flash("A senha precisa ter no mínimo 8 caracteres.", "erro")
            else:
                g.db.execute("UPDATE usuarios SET senha_hash=? WHERE id=?", (generate_password_hash(nova), uid))
                log("trocar_senha", "usuario", uid, {"login": u["login"]})
                g.db.commit()
                flash("Senha alterada.", "ok")
        else:
            abort(404)
        return redirect(url_for("usuarios"))

    # ------------------------------------------------------------ tags
    def _opcoes():
        return (g.db.execute("SELECT id, nome FROM condominios ORDER BY nome").fetchall(),
                g.db.execute("SELECT * FROM tipos_acesso ORDER BY id").fetchall())

    def _parse_numeros(txt):
        """Aceita números separados por linha, espaço, vírgula ou ponto e vírgula; remove repetidos."""
        vistos, ordem = set(), []
        for n in re.split(r"[\s,;]+", (txt or "").upper()):
            if n and n not in vistos:
                vistos.add(n)
                ordem.append(n)
        return ordem

    @app.route("/cadastros/tags", methods=["GET", "POST"])
    @login_obrigatorio
    def tags():
        conds, tps = _opcoes()
        edit = None
        if request.method == "POST":
            tid = request.form.get("id")
            d = dict(tipo_id=limpa("tipo_id"), condominio_id=limpa("condominio_id"), data_levada=limpa("data_levada"),
                     levado_por=limpa("levado_por"), observacao=limpa("observacao"))
            tipo = g.db.execute("SELECT * FROM tipos_acesso WHERE id=?", (d["tipo_id"],)).fetchone() if d["tipo_id"].isdigit() else None
            cond = g.db.execute("SELECT * FROM condominios WHERE id=?", (d["condominio_id"],)).fetchone() if d["condominio_id"].isdigit() else None
            erros = []
            if not tipo:
                erros.append("Escolha o tipo de acesso.")
            if not cond:
                erros.append("Escolha o condomínio.")
            if not d["levado_por"]:
                erros.append("Informe o nome da pessoa responsável por levar as tags ao condomínio.")
            try:
                if datetime.strptime(d["data_levada"], "%Y-%m-%d").date() > datetime.now(db.TZ).date():
                    erros.append("A data em que foi levada não pode ser no futuro.")
            except ValueError:
                erros.append("Informe a data em que as tags foram levadas.")
            nums = []
            if tid:
                d["numero"] = limpa("numero").upper()
                if not d["numero"]:
                    erros.append("Informe o número da tag/controle.")
            else:
                d["numeros"] = request.form.get("numeros", "")
                nums = _parse_numeros(d["numeros"])
                if not nums:
                    erros.append("Informe ao menos um número de tag/controle.")
                if len(nums) > 500:
                    erros.append("No máximo 500 tags por vez.")
                if tipo and not erros:
                    repetidas = [n for n in nums if g.db.execute("SELECT 1 FROM tags WHERE numero=? AND tipo_id=?", (n, tipo["id"])).fetchone()]
                    if repetidas:
                        erros.append("Estas já estão cadastradas para este tipo de acesso (nada foi gravado): "
                                     + ", ".join(repetidas[:20]) + ("…" if len(repetidas) > 20 else ""))
            if erros:
                for e in erros:
                    flash(e, "erro")
                d["id"] = tid
                edit = d
            else:
                try:
                    now = db.agora()
                    if tid:
                        antes_ = g.db.execute("SELECT * FROM tags WHERE id=?", (tid,)).fetchone()
                        if not antes_:
                            abort(404)
                        if antes_["status"] != "disponivel" and (tipo["id"] != antes_["tipo_id"] or cond["id"] != antes_["condominio_id"]):
                            flash("Tag com venda ativa: não é possível trocar tipo ou condomínio.", "erro")
                            return redirect(url_for("tags", editar=tid))
                        g.db.execute("UPDATE tags SET numero=?,tipo_id=?,condominio_id=?,data_levada=?,levado_por=?,observacao=?,atualizado_em=? WHERE id=?",
                                     (d["numero"], tipo["id"], cond["id"], d["data_levada"], d["levado_por"], d["observacao"], now, tid))
                        campos = ["numero", "tipo_id", "condominio_id", "data_levada", "levado_por", "observacao"]
                        mud = {c: [antes_[c], d[c]] for c in campos if str(antes_[c] or "") != str(d[c] or "")}
                        log("atualizar", "tag", int(tid), mud)
                        flash("Tag atualizada.", "ok")
                    else:
                        for n in nums:
                            cur = g.db.execute(
                                "INSERT INTO tags(numero,tipo_id,condominio_id,data_levada,levado_por,cadastrado_por,observacao,criado_em,atualizado_em) VALUES (?,?,?,?,?,?,?,?,?)",
                                (n, tipo["id"], cond["id"], d["data_levada"], d["levado_por"], g.user["id"], d["observacao"], now, now))
                            log("criar", "tag", cur.lastrowid, {"numero": n, "tipo": tipo["nome"], "condominio": cond["nome"],
                                                               "levado_por": d["levado_por"], "data_levada": d["data_levada"]})
                        log("criar_lote", "tag", None, {"quantidade": len(nums), "tipo": tipo["nome"], "condominio": cond["nome"],
                                                        "levado_por": d["levado_por"], "data_levada": d["data_levada"], "numeros": nums})
                        flash(f"{len(nums)} tag(s) registrada(s) e já disponível(is) para venda em {cond['nome']}.", "ok")
                    g.db.commit()
                    return redirect(url_for("tags"))
                except sqlite3.IntegrityError:
                    g.db.rollback()
                    flash("Alguma dessas tags já está cadastrada para esse tipo de acesso.", "erro")
                    d["id"] = tid
                    edit = d
        elif request.args.get("editar"):
            edit = g.db.execute("SELECT * FROM tags WHERE id=?", (request.args["editar"],)).fetchone()
        filtro_c, filtro_s, q = request.args.get("condominio", ""), request.args.get("status", ""), request.args.get("q", "").strip()
        sql = ("SELECT t.*, c.nome AS condominio, ta.nome AS tipo, u.nome AS cadastrador FROM tags t "
               "JOIN condominios c ON c.id=t.condominio_id JOIN tipos_acesso ta ON ta.id=t.tipo_id "
               "JOIN usuarios u ON u.id=t.cadastrado_por WHERE 1=1")
        params = []
        if filtro_c.isdigit():
            sql += " AND t.condominio_id=?"; params.append(filtro_c)
        if filtro_s in ("disponivel", "reservada", "vendida"):
            sql += " AND t.status=?"; params.append(filtro_s)
        if q:
            sql += " AND (t.numero LIKE ? OR t.levado_por LIKE ?)"; params += [f"%{q}%"] * 2
        sql += " ORDER BY c.nome, t.numero LIMIT 500"
        lista = g.db.execute(sql, params).fetchall()
        return render_template("tags.html", lista=lista, edit=edit, conds=conds, tps=tps, aba="tags",
                               filtro_c=filtro_c, filtro_s=filtro_s, q=q, hoje=db.agora()[:10])

    @app.route("/cadastros/tags/<int:tid>/apagar", methods=["POST"])
    @admin_obrigatorio
    def tag_apagar(tid):
        t = g.db.execute("SELECT * FROM tags WHERE id=?", (tid,)).fetchone()
        if not t:
            abort(404)
        if g.db.execute("SELECT 1 FROM vendas WHERE tag_id=?", (tid,)).fetchone():
            flash("Esta tag possui histórico de venda e não pode ser apagada (o histórico é preservado).", "erro")
        else:
            g.db.execute("DELETE FROM tags WHERE id=?", (tid,))
            log("apagar", "tag", tid, dict(t))
            g.db.commit()
            flash("Tag apagada.", "ok")
        return redirect(url_for("tags"))

    # ------------------------------------------------------------ vendas
    SQL_VENDA = ("SELECT v.*, t.numero AS tag_numero, t.condominio_id, c.nome AS condominio, "
                 "ta.nome AS tipo, op.nome AS operador, lib.nome AS liberador, can.nome AS cancelador "
                 "FROM vendas v JOIN tags t ON t.id=v.tag_id JOIN condominios c ON c.id=t.condominio_id "
                 "JOIN tipos_acesso ta ON ta.id=t.tipo_id JOIN usuarios op ON op.id=v.operador_id "
                 "LEFT JOIN usuarios lib ON lib.id=v.liberada_por LEFT JOIN usuarios can ON can.id=v.cancelada_por ")

    @app.route("/vendas")
    @login_obrigatorio
    def vendas():
        status, cond, q = request.args.get("status", ""), request.args.get("condominio", ""), request.args.get("q", "").strip()
        data_de, data_ate = request.args.get("de", ""), request.args.get("ate", "")
        for nome, valor in (("inicial", data_de), ("final", data_ate)):
            if valor:
                try:
                    datetime.strptime(valor, "%Y-%m-%d")
                except ValueError:
                    if nome == "inicial":
                        data_de = ""
                    else:
                        data_ate = ""
        sql, params = SQL_VENDA + "WHERE 1=1", []
        if status in ("pendente", "liberada", "cancelada"):
            sql += " AND v.status=?"; params.append(status)
        if cond.isdigit():
            sql += " AND t.condominio_id=?"; params.append(cond)
        if data_de:
            sql += " AND substr(v.criado_em,1,10)>=?"; params.append(data_de)
        if data_ate:
            sql += " AND substr(v.criado_em,1,10)<=?"; params.append(data_ate)
        if q:
            sql += " AND (v.placa LIKE ? OR t.numero LIKE ? OR v.solicitante_nome LIKE ? OR v.apartamento LIKE ? OR v.comprovante_numero LIKE ? OR v.modelo LIKE ?)"
            params += [f"%{q}%"] * 6
        from_clause = SQL_VENDA[SQL_VENDA.index("FROM"):]
        total = g.db.execute("SELECT COUNT(*) " + from_clause + sql[len(SQL_VENDA):], params).fetchone()[0]
        por_pagina = 50
        paginas = max(1, (total + por_pagina - 1) // por_pagina)
        pagina_txt = request.args.get("p", "1")
        pagina = int(pagina_txt) if pagina_txt.isdigit() else 1
        pagina = min(max(1, pagina), paginas)
        lista = g.db.execute(sql + " ORDER BY v.id DESC LIMIT ? OFFSET ?", params + [por_pagina, (pagina - 1) * por_pagina]).fetchall()
        resumo = g.db.execute("SELECT status, COUNT(*) n, COALESCE(SUM(valor_centavos),0) total FROM vendas GROUP BY status").fetchall()
        conds = g.db.execute("SELECT id, nome FROM condominios ORDER BY nome").fetchall()
        return render_template("vendas.html", lista=lista, resumo={r["status"]: r for r in resumo}, conds=conds,
                               status=status, cond=cond, q=q, data_de=data_de, data_ate=data_ate,
                               total=total, pagina=pagina, paginas=paginas)

    def _salvar_comprovante_arquivo(arq):
        """Valida e grava o arquivo. Retorna (nome_gravado, original, sha256) ou (None,)*3."""
        if not arq or not arq.filename:
            return None, None, None
        ext = ("." + arq.filename.rsplit(".", 1)[-1].lower()) if "." in arq.filename else ""
        if ext not in EXT_PERMITIDAS:
            raise ValueError("Comprovante deve ser PDF ou imagem (png, jpg, webp).")
        conteudo = arq.read()
        if not conteudo:
            raise ValueError("O arquivo do comprovante está vazio.")
        cabeca = conteudo[:8]
        if not (cabeca.startswith(b"%PDF") or cabeca.startswith(b"\x89PNG") or cabeca[:3] == b"\xff\xd8\xff" or (cabeca[:4] == b"RIFF")):
            raise ValueError("O conteúdo do arquivo não parece PDF ou imagem válida.")
        sha = hashlib.sha256(conteudo).hexdigest()
        nome = f"{sha[:24]}{ext}"
        (db.UPLOAD_DIR / nome).write_bytes(conteudo)
        return nome, arq.filename, sha

    def _comprovantes_disponiveis():
        return g.db.execute("SELECT * FROM comprovantes ORDER BY id DESC").fetchall()

    def _obter_comprovante_formulario():
        """Retorna (comprovante, novo) e exige uma escolha sem campos conflitantes."""
        cid = limpa("comprovante_id")
        arq = request.files.get("comprovante_arquivo")
        numero = re.sub(r"\s+", "", limpa("comprovante_numero")).upper() or None
        if cid:
            if not cid.isdigit():
                raise ValueError("Selecione um comprovante válido.")
            comprovante = g.db.execute("SELECT * FROM comprovantes WHERE id=?", (cid,)).fetchone()
            if not comprovante:
                raise ValueError("O comprovante selecionado não existe mais.")
            if numero or (arq and arq.filename):
                raise ValueError("Escolha um comprovante existente ou informe um novo, não os dois.")
            return dict(comprovante), False

        arquivo, original, sha = _salvar_comprovante_arquivo(arq)
        if not numero and not arquivo:
            return None, False
        return {
            "data_pagamento": limpa("data_pagamento") or None,
            "forma_pagamento": limpa("forma_pagamento") or None,
            "comprovante_numero": numero,
            "comprovante_arquivo": arquivo,
            "comprovante_original": original,
            "comprovante_sha256": sha,
        }, True

    def _gravar_comprovante(comprovante, novo, agora):
        if not comprovante:
            return None
        if not novo:
            return comprovante["id"]
        cur = g.db.execute(
            "INSERT INTO comprovantes(data_pagamento,forma_pagamento,comprovante_numero,comprovante_arquivo,"
            "comprovante_original,comprovante_sha256,criado_por,criado_em) VALUES (?,?,?,?,?,?,?,?)",
            (comprovante["data_pagamento"], comprovante["forma_pagamento"], comprovante["comprovante_numero"],
             comprovante["comprovante_arquivo"], comprovante["comprovante_original"], comprovante["comprovante_sha256"],
             g.user["id"], agora),
        )
        return cur.lastrowid

    def _validar_dados_venda(tipo, exigir_comprovante, comprovante=None):
        """Valida pagamento, veículo e quem solicitou. Retorna (erros, dados)."""
        erros, d = [], {}
        d["data_pagamento"] = (comprovante or {}).get("data_pagamento") or limpa("data_pagamento")
        d["forma_pagamento"] = (comprovante or {}).get("forma_pagamento") or limpa("forma_pagamento")
        d["comprovante_numero"] = ((comprovante or {}).get("comprovante_numero")
                                   or re.sub(r"\s+", "", limpa("comprovante_numero")).upper() or None)
        d["placa"] = re.sub(r"[\s-]", "", limpa("placa")).upper()
        d["modelo"], d["cor"], d["observacao"] = limpa("modelo"), limpa("cor"), limpa("observacao")
        d["apartamento"], d["bloco"], d["solicitante_nome"] = limpa("apartamento"), limpa("bloco"), limpa("solicitante_nome")
        if not d["apartamento"]:
            erros.append("Informe o apartamento.")
        if not d["solicitante_nome"]:
            erros.append("Informe o nome da pessoa que solicitou o acesso.")
        if d["data_pagamento"]:
            try:
                if datetime.strptime(d["data_pagamento"], "%Y-%m-%d").date() > datetime.now(db.TZ).date():
                    erros.append("Data do pagamento não pode ser no futuro.")
            except ValueError:
                erros.append("Data do pagamento inválida.")
        elif exigir_comprovante:
            erros.append("Informe a data do pagamento.")
        if d["forma_pagamento"] and d["forma_pagamento"] not in FORMAS_PAGAMENTO:
            erros.append("Forma de pagamento inválida.")
        if exigir_comprovante and not d["forma_pagamento"]:
            erros.append("Informe a forma de pagamento.")
        if tipo["exige_veiculo"] or d["placa"]:
            if not PLACA_RE.match(d["placa"]):
                erros.append("Placa inválida (use o formato ABC1234 ou ABC1D23).")
            if tipo["exige_veiculo"] and (not d["modelo"] or not d["cor"]):
                erros.append("Informe modelo e cor do veículo.")
        return erros, d

    def _solicitacao(sid):
        if not str(sid or "").isdigit():
            return None
        return g.db.execute(
            "SELECT s.*, c.nome AS condominio, (SELECT COUNT(*) FROM vendas v WHERE v.solicitacao_id=s.id AND v.status<>'cancelada') AS atendidas "
            "FROM solicitacoes s JOIN condominios c ON c.id=s.condominio_id WHERE s.id=?", (sid,)).fetchone()

    def _recalcula_solicitacao(sid):
        """Atualiza o status da solicitação conforme as vendas vinculadas (cancelada manualmente não muda)."""
        s_ = _solicitacao(sid)
        if not s_ or s_["status"] == "cancelada":
            return
        novo = "atendida" if s_["atendidas"] >= s_["quantidade"] else ("em_atendimento" if s_["atendidas"] > 0 else "aberta")
        if novo != s_["status"]:
            g.db.execute("UPDATE solicitacoes SET status=?, atualizado_em=? WHERE id=?", (novo, db.agora(), sid))
            log("status_automatico", "solicitacao", sid, {"de": s_["status"], "para": novo, "vendas": s_["atendidas"], "quantidade": s_["quantidade"]})

    @app.route("/vendas/nova", methods=["GET", "POST"])
    @login_obrigatorio
    def venda_nova():
        disponiveis = g.db.execute(
            "SELECT t.id, t.numero, t.condominio_id, t.tipo_id, c.nome AS condominio, ta.nome AS tipo, ta.valor_centavos "
            "FROM tags t JOIN condominios c ON c.id=t.condominio_id JOIN tipos_acesso ta ON ta.id=t.tipo_id "
            "WHERE t.status='disponivel' ORDER BY c.nome, ta.nome, t.numero").fetchall()
        conds = g.db.execute("SELECT id, nome FROM condominios ORDER BY nome").fetchall()
        tipos_disponiveis = g.db.execute(
            "SELECT DISTINCT ta.id, ta.nome FROM tags t JOIN tipos_acesso ta ON ta.id=t.tipo_id "
            "WHERE t.status='disponivel' ORDER BY ta.nome").fetchall()
        comprovantes = _comprovantes_disponiveis()
        form, sol = {}, None

        def render_form():
            selecionadas = form.getlist("tag_ids") if hasattr(form, "getlist") else []
            if not selecionadas and form.get("tag_id"):
                selecionadas = [form.get("tag_id")]
            return render_template(
                "venda_nova.html", disponiveis=disponiveis, conds=conds, tipos_disponiveis=tipos_disponiveis,
                comprovantes=comprovantes, selecionadas=selecionadas, form=form, sol=sol, formas=FORMAS_PAGAMENTO,
            )

        if request.method == "GET" and request.args.get("solicitacao"):
            sol = _solicitacao(request.args["solicitacao"])
            if not sol or sol["status"] not in ("aberta", "em_atendimento") or sol["atendidas"] >= sol["quantidade"]:
                flash("Solicitação não encontrada ou já encerrada.", "erro")
                sol = None
            else:
                form = dict(apartamento=sol["apartamento"], bloco=sol["bloco"], solicitante_nome=sol["solicitante_nome"],
                            solicitacao_id=sol["id"], filtro_cond=str(sol["condominio_id"]))
        if request.method == "POST":
            form = request.form
            sid = request.form.get("solicitacao_id", "")
            if sid:
                sol = _solicitacao(sid)
            enviados = request.form.getlist("tag_ids") or ([request.form.get("tag_id")] if request.form.get("tag_id") else [])
            if not enviados or any(not str(tag_id).isdigit() for tag_id in enviados):
                flash("Selecione pelo menos uma tag disponível.", "erro")
                return render_form()
            tag_ids = list(dict.fromkeys(int(tag_id) for tag_id in enviados))
            marcas = ",".join("?" for _ in tag_ids)
            tags = g.db.execute(
                "SELECT t.*, ta.exige_veiculo, ta.valor_centavos FROM tags t "
                "JOIN tipos_acesso ta ON ta.id=t.tipo_id WHERE t.id IN (" + marcas + ") ORDER BY t.id",
                tag_ids,
            ).fetchall()
            if len(tags) != len(tag_ids) or any(tag["status"] != "disponivel" for tag in tags):
                flash("Escolha uma tag disponível. Uma ou mais tags selecionadas não estão disponíveis.", "erro")
            elif sid and (not sol or sol["status"] not in ("aberta", "em_atendimento")):
                flash("A solicitação informada não existe ou já foi atendida/cancelada.", "erro")
            elif sol and sol["atendidas"] + len(tags) > sol["quantidade"]:
                flash("A quantidade de tags excede o saldo da solicitação.", "erro")
            elif any(tag["condominio_id"] != tags[0]["condominio_id"] for tag in tags):
                flash("Uma única operação deve conter tags do mesmo condomínio.", "erro")
            elif sol and any(sol["condominio_id"] != tag["condominio_id"] for tag in tags):
                flash("A tag escolhida é de outro condomínio que o da solicitação.", "erro")
            else:
                try:
                    comprovante, comprovante_novo = _obter_comprovante_formulario()
                except ValueError as e:
                    flash(str(e), "erro")
                    return render_form()
                tem_comp = bool(comprovante)
                tipo_validar = next((tag for tag in tags if tag["exige_veiculo"]), tags[0])
                erros, d = _validar_dados_venda(tipo_validar, exigir_comprovante=tem_comp, comprovante=comprovante)
                if erros:
                    for e in erros:
                        flash(e, "erro")
                else:
                    status = "liberada" if tem_comp else "pendente"
                    try:
                        g.db.execute("BEGIN IMMEDIATE")
                        tags = g.db.execute(
                            "SELECT t.*, ta.exige_veiculo, ta.valor_centavos FROM tags t "
                            "JOIN tipos_acesso ta ON ta.id=t.tipo_id WHERE t.id IN (" + marcas + ") ORDER BY t.id",
                            tag_ids,
                        ).fetchall()
                        if len(tags) != len(tag_ids) or any(tag["status"] != "disponivel" for tag in tags):
                            g.db.rollback()
                            flash("Uma ou mais tags acabaram de ser vendidas por outra estação. Atualize a tela e tente novamente.", "erro")
                            return render_form()
                        if any(tag["condominio_id"] != tags[0]["condominio_id"] for tag in tags):
                            g.db.rollback()
                            flash("Uma única operação deve conter tags do mesmo condomínio.", "erro")
                            return render_form()
                        if sid:
                            sol = _solicitacao(sid)
                            if (not sol or sol["status"] not in ("aberta", "em_atendimento")
                                    or sol["atendidas"] + len(tags) > sol["quantidade"]
                                    or any(sol["condominio_id"] != tag["condominio_id"] for tag in tags)):
                                g.db.rollback()
                                flash("A solicitação mudou ou não tem saldo para todos os itens; atualize a tela e tente novamente.", "erro")
                                return render_form()
                        tipo_validar = next((tag for tag in tags if tag["exige_veiculo"]), tags[0])
                        erros, d = _validar_dados_venda(tipo_validar, exigir_comprovante=tem_comp, comprovante=comprovante)
                        if erros:
                            g.db.rollback()
                            for erro in erros:
                                flash(erro, "erro")
                            return render_form()
                        now = db.agora()
                        comprovante_id = _gravar_comprovante(comprovante, comprovante_novo, now)
                        operacao = g.db.execute(
                            "INSERT INTO venda_operacoes(solicitacao_id,comprovante_id,operador_id,criado_em) VALUES (?,?,?,?)",
                            (sol["id"] if sol else None, comprovante_id, g.user["id"], now),
                        )
                        operacao_id = operacao.lastrowid
                        log("criar", "operacao_venda", operacao_id, {
                            "solicitacao_id": sol["id"] if sol else None, "itens": len(tags),
                            "comprovante_id": comprovante_id,
                        })
                        vendas_ids = []
                        for tag in tags:
                            venda = g.db.execute(
                                "INSERT INTO vendas(tag_id,operacao_id,comprovante_id,valor_centavos,status,data_pagamento,forma_pagamento,"
                                "comprovante_numero,comprovante_arquivo,comprovante_original,comprovante_sha256,placa,modelo,cor,apartamento,"
                                "bloco,solicitante_nome,solicitacao_id,operador_id,liberada_por,liberada_em,observacao,criado_em,atualizado_em) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (tag["id"], operacao_id, comprovante_id, tag["valor_centavos"], status,
                                 d["data_pagamento"] or None, d["forma_pagamento"] or None,
                                 (comprovante or {}).get("comprovante_numero"), (comprovante or {}).get("comprovante_arquivo"),
                                 (comprovante or {}).get("comprovante_original"), (comprovante or {}).get("comprovante_sha256"),
                                 d["placa"] or None, d["modelo"] or None, d["cor"] or None, d["apartamento"], d["bloco"] or None,
                                 d["solicitante_nome"], sol["id"] if sol else None, g.user["id"],
                                 g.user["id"] if status == "liberada" else None, now if status == "liberada" else None,
                                 d["observacao"] or None, now, now),
                            )
                            vendas_ids.append(venda.lastrowid)
                            g.db.execute(
                                "UPDATE tags SET status=?, atualizado_em=? WHERE id=?",
                                ("vendida" if status == "liberada" else "reservada", now, tag["id"]),
                            )
                            log("criar", "venda", venda.lastrowid, {
                                **d, "tag": tag["numero"], "status": status, "valor_centavos": tag["valor_centavos"],
                                "operacao_id": operacao_id, "solicitacao_id": sol["id"] if sol else None,
                                "comprovante_arquivo": (comprovante or {}).get("comprovante_original"),
                            })
                            if status == "liberada":
                                log("liberar", "venda", venda.lastrowid, {"liberada_por": g.user["login"]})
                        if sol:
                            _recalcula_solicitacao(sol["id"])
                        g.db.commit()
                        total_centavos = sum(tag["valor_centavos"] for tag in tags)
                        msg = "Venda liberada." if status == "liberada" else "Venda registrada como PENDENTE: falta o comprovante para liberar."
                        if len(tags) > 1:
                            msg = f"Venda com {len(tags)} itens registrada. Total: R$ {total_centavos / 100:,.2f}."
                            msg = msg.replace(",", "X").replace(".", ",").replace("X", ".")
                        flash(msg, "ok")
                        return redirect(url_for("venda_detalhe", vid=vendas_ids[0]))
                    except sqlite3.IntegrityError as e:
                        g.db.rollback()
                        flash("Uma das tags foi vendida por outra estação; nenhuma venda deste lote foi gravada."
                              if "UNIQUE" in str(e) else "Não foi possível gravar a venda.", "erro")
        return render_form()

    @app.route("/vendas/<int:vid>")
    @login_obrigatorio
    def venda_detalhe(vid):
        v = g.db.execute(SQL_VENDA + "WHERE v.id=?", (vid,)).fetchone()
        if not v:
            abort(404)
        if v["operacao_id"]:
            itens = g.db.execute(SQL_VENDA + "WHERE v.operacao_id=? ORDER BY v.id", (v["operacao_id"],)).fetchall()
        else:
            itens = [v]
        total_operacao = sum(item["valor_centavos"] for item in itens)
        hist = g.db.execute("SELECT * FROM log WHERE entidade='venda' AND entidade_id=? ORDER BY id", (vid,)).fetchall()
        return render_template("venda.html", v=v, itens=itens, total_operacao=total_operacao, hist=hist,
                               formas=FORMAS_PAGAMENTO, comprovantes=_comprovantes_disponiveis())

    @app.route("/vendas/<int:vid>/comprovante", methods=["POST"])
    @login_obrigatorio
    def venda_comprovante(vid):
        v = g.db.execute(SQL_VENDA + "WHERE v.id=?", (vid,)).fetchone()
        if not v:
            abort(404)
        if v["status"] != "pendente":
            flash("Só é possível alterar uma venda pendente.", "erro")
            return redirect(url_for("venda_detalhe", vid=vid))
        tipo = g.db.execute("SELECT ta.* FROM tags t JOIN tipos_acesso ta ON ta.id=t.tipo_id WHERE t.id=?", (v["tag_id"],)).fetchone()
        try:
            comprovante, comprovante_novo = _obter_comprovante_formulario()
        except ValueError as e:
            flash(str(e), "erro")
            return redirect(url_for("venda_detalhe", vid=vid))
        tem = bool(comprovante)
        erros, d = _validar_dados_venda(tipo, exigir_comprovante=tem, comprovante=comprovante)
        if not tem:
            erros.append("Informe o número do comprovante ou anexe o arquivo.")
        if erros:
            for e in erros:
                flash(e, "erro")
        else:
            try:
                g.db.execute("BEGIN IMMEDIATE")
                now = db.agora()
                comprovante_id = _gravar_comprovante(comprovante, comprovante_novo, now)
                if v["operacao_id"]:
                    g.db.execute("UPDATE venda_operacoes SET comprovante_id=? WHERE id=?", (comprovante_id, v["operacao_id"]))
                    filtro, chave = "operacao_id=?", v["operacao_id"]
                else:
                    filtro, chave = "id=?", vid
                g.db.execute(
                    "UPDATE vendas SET comprovante_id=?,data_pagamento=?,forma_pagamento=?,comprovante_numero=?,comprovante_arquivo=?,"
                    "comprovante_original=?,comprovante_sha256=?,placa=?,modelo=?,cor=?,apartamento=?,bloco=?,solicitante_nome=?,"
                    "observacao=?,atualizado_em=? WHERE " + filtro,
                    (comprovante_id, d["data_pagamento"] or None, d["forma_pagamento"] or None,
                     comprovante["comprovante_numero"], comprovante["comprovante_arquivo"], comprovante["comprovante_original"],
                     comprovante["comprovante_sha256"], d["placa"] or None, d["modelo"] or None, d["cor"] or None,
                     d["apartamento"], d["bloco"] or None, d["solicitante_nome"], d["observacao"] or None, now, chave),
                )
                log("anexar_comprovante", "venda", vid, {
                    **d, "comprovante_arquivo": comprovante["comprovante_original"], "comprovante_id": comprovante_id,
                })
                g.db.commit()
                flash("Comprovante associado à operação. Confira e libere cada item pendente.", "ok")
            except sqlite3.IntegrityError:
                g.db.rollback()
                flash("Não foi possível associar o comprovante à venda.", "erro")
        return redirect(url_for("venda_detalhe", vid=vid))

    @app.route("/vendas/<int:vid>/liberar", methods=["POST"])
    @login_obrigatorio
    def venda_liberar(vid):
        v = g.db.execute(SQL_VENDA + "WHERE v.id=?", (vid,)).fetchone()
        if not v:
            abort(404)
        if v["status"] != "pendente":
            flash("Esta venda não está pendente.", "erro")
        elif not (v["comprovante_numero"] or v["comprovante_arquivo"]) or not v["data_pagamento"]:
            flash("Sem comprovante e data do pagamento a venda não pode ser liberada.", "erro")
        elif not request.form.get("conferi"):
            flash("Marque a confirmação de que conferiu o comprovante.", "erro")
        else:
            now = db.agora()
            g.db.execute("UPDATE vendas SET status='liberada', liberada_por=?, liberada_em=?, atualizado_em=? WHERE id=?", (g.user["id"], now, now, vid))
            g.db.execute("UPDATE tags SET status='vendida', atualizado_em=? WHERE id=?", (now, v["tag_id"]))
            log("liberar", "venda", vid, {"liberada_por": g.user["login"]})
            g.db.commit()
            flash("Venda liberada.", "ok")
        return redirect(url_for("venda_detalhe", vid=vid))

    @app.route("/vendas/<int:vid>/cancelar", methods=["POST"])
    @login_obrigatorio
    def venda_cancelar(vid):
        v = g.db.execute(SQL_VENDA + "WHERE v.id=?", (vid,)).fetchone()
        if not v:
            abort(404)
        motivo = limpa("motivo")
        if v["status"] == "cancelada":
            flash("Venda já cancelada.", "erro")
        elif v["status"] == "liberada" and not g.user["admin"]:
            flash("Somente administrador cancela uma venda já liberada.", "erro")
        elif len(motivo) < 5:
            flash("Informe o motivo do cancelamento.", "erro")
        else:
            now = db.agora()
            g.db.execute("UPDATE vendas SET status='cancelada', cancelada_por=?, cancelada_em=?, motivo_cancelamento=?, atualizado_em=? WHERE id=?",
                         (g.user["id"], now, motivo, now, vid))
            g.db.execute("UPDATE tags SET status='disponivel', atualizado_em=? WHERE id=?", (now, v["tag_id"]))
            log("cancelar", "venda", vid, {"motivo": motivo, "status_anterior": v["status"]})
            if v["solicitacao_id"]:
                _recalcula_solicitacao(v["solicitacao_id"])
            g.db.commit()
            flash("Venda cancelada. A tag voltou para disponível.", "ok")
        return redirect(url_for("venda_detalhe", vid=vid))

    @app.route("/comprovantes/<int:vid>")
    @login_obrigatorio
    def comprovante_baixar(vid):
        v = g.db.execute("SELECT comprovante_arquivo, comprovante_original FROM vendas WHERE id=?", (vid,)).fetchone()
        if not v or not v["comprovante_arquivo"]:
            abort(404)
        caminho = db.UPLOAD_DIR / v["comprovante_arquivo"]
        if not caminho.is_file():
            abort(404)
        log("ver_comprovante", "venda", vid)
        g.db.commit()
        return send_file(caminho, download_name=v["comprovante_original"], as_attachment=False)

    # ------------------------------------------------------------ solicitações de acesso
    STATUS_SOL = [("aberta", "Aberta"), ("em_atendimento", "Em atendimento"), ("atendida", "Atendida"), ("cancelada", "Cancelada")]

    @app.route("/solicitacoes", methods=["GET", "POST"])
    @login_obrigatorio
    def solicitacoes():
        conds = g.db.execute("SELECT id, nome FROM condominios ORDER BY nome").fetchall()
        edit = None
        if request.method == "POST":
            sid = request.form.get("id")
            d = dict(condominio_id=limpa("condominio_id"), apartamento=limpa("apartamento"), bloco=limpa("bloco"),
                     solicitante_nome=limpa("solicitante_nome"), quantidade=limpa("quantidade"), motivo=limpa("motivo"))
            erros = []
            if not d["condominio_id"].isdigit() or not g.db.execute("SELECT 1 FROM condominios WHERE id=?", (d["condominio_id"],)).fetchone():
                erros.append("Escolha o condomínio.")
            if not d["apartamento"]:
                erros.append("Informe o apartamento.")
            if not d["solicitante_nome"]:
                erros.append("Informe o nome do morador solicitante.")
            if not d["quantidade"].isdigit() or not 1 <= int(d["quantidade"]) <= 50:
                erros.append("Quantidade de acessos deve ser um número de 1 a 50.")
            if len(d["motivo"]) < 3:
                erros.append("Informe o motivo da solicitação.")
            antes_ = None
            if sid:
                antes_ = _solicitacao(sid)
                if not antes_:
                    abort(404)
                if not erros and d["quantidade"].isdigit() and int(d["quantidade"]) < antes_["atendidas"]:
                    erros.append(f"Já existem {antes_['atendidas']} venda(s) ligadas a esta solicitação; a quantidade não pode ser menor.")
            if erros:
                for e in erros:
                    flash(e, "erro")
                d["id"] = sid
                edit = d
            else:
                now = db.agora()
                if sid:
                    g.db.execute("UPDATE solicitacoes SET condominio_id=?,apartamento=?,bloco=?,solicitante_nome=?,quantidade=?,motivo=?,atualizado_em=? WHERE id=?",
                                 (d["condominio_id"], d["apartamento"], d["bloco"] or None, d["solicitante_nome"], int(d["quantidade"]), d["motivo"], now, sid))
                    mud = {c: [antes_[c], d[c]] for c in d if str(antes_[c] or "") != str(d[c] or "")}
                    log("atualizar", "solicitacao", int(sid), mud)
                    _recalcula_solicitacao(int(sid))
                    flash("Solicitação atualizada.", "ok")
                else:
                    cur = g.db.execute(
                        "INSERT INTO solicitacoes(condominio_id,apartamento,bloco,solicitante_nome,quantidade,motivo,criado_por,criado_em,atualizado_em) VALUES (?,?,?,?,?,?,?,?,?)",
                        (d["condominio_id"], d["apartamento"], d["bloco"] or None, d["solicitante_nome"], int(d["quantidade"]), d["motivo"], g.user["id"], now, now))
                    log("criar", "solicitacao", cur.lastrowid, d)
                    flash("Solicitação registrada.", "ok")
                g.db.commit()
                return redirect(url_for("solicitacoes"))
        elif request.args.get("editar"):
            edit = g.db.execute("SELECT * FROM solicitacoes WHERE id=?", (request.args["editar"],)).fetchone()
        status, cond, q = request.args.get("status", ""), request.args.get("condominio", ""), request.args.get("q", "").strip()
        sql = ("SELECT s.*, c.nome AS condominio, u.nome AS criador, "
               "(SELECT COUNT(*) FROM vendas v WHERE v.solicitacao_id=s.id AND v.status<>'cancelada') AS atendidas "
               "FROM solicitacoes s JOIN condominios c ON c.id=s.condominio_id JOIN usuarios u ON u.id=s.criado_por WHERE 1=1")
        params = []
        if status in dict(STATUS_SOL):
            sql += " AND s.status=?"; params.append(status)
        if cond.isdigit():
            sql += " AND s.condominio_id=?"; params.append(cond)
        if q:
            sql += " AND (s.solicitante_nome LIKE ? OR s.apartamento LIKE ? OR s.motivo LIKE ?)"; params += [f"%{q}%"] * 3
        sql += " ORDER BY CASE s.status WHEN 'aberta' THEN 0 WHEN 'em_atendimento' THEN 1 ELSE 2 END, s.id DESC LIMIT 300"
        lista = g.db.execute(sql, params).fetchall()
        contagem = {r["status"]: r["n"] for r in g.db.execute("SELECT status, COUNT(*) n FROM solicitacoes GROUP BY status")}
        return render_template("solicitacoes.html", lista=lista, edit=edit, conds=conds, status_opts=STATUS_SOL,
                               status=status, cond=cond, q=q, contagem=contagem)

    @app.route("/solicitacoes/<int:sid>/status", methods=["POST"])
    @login_obrigatorio
    def solicitacao_status(sid):
        s_ = _solicitacao(sid)
        if not s_:
            abort(404)
        novo, motivo = limpa("status"), limpa("motivo")
        if novo not in dict(STATUS_SOL):
            abort(400)
        if novo == s_["status"]:
            return redirect(url_for("solicitacoes"))
        if novo == "cancelada" and len(motivo) < 5:
            flash("Para cancelar, informe o motivo (mín. 5 letras).", "erro")
            return redirect(url_for("solicitacoes", editar=sid))
        g.db.execute("UPDATE solicitacoes SET status=?, motivo_cancelamento=?, atualizado_em=? WHERE id=?",
                     (novo, motivo if novo == "cancelada" else None, db.agora(), sid))
        log("alterar_status", "solicitacao", sid, {"de": s_["status"], "para": novo, "motivo": motivo or None})
        g.db.commit()
        flash(f"Status alterado para {dict(STATUS_SOL)[novo]}.", "ok")
        return redirect(url_for("solicitacoes"))

    # ------------------------------------------------------------ consulta de placa (serviço externo)
    def _achar(obj, nomes, prof=0):
        """Procura, em qualquer nível do JSON, o primeiro campo cujo nome (sem acento/maiúscula) esteja em `nomes`."""
        if prof > 4:
            return None
        if isinstance(obj, dict):
            baixo = {re.sub(r"[^a-z0-9]", "", str(k).lower()): v for k, v in obj.items()}
            for n in nomes:
                v = baixo.get(n)
                if isinstance(v, (str, int)) and str(v).strip():
                    return str(v).strip()
            for v in obj.values():
                r = _achar(v, nomes, prof + 1)
                if r:
                    return r
        elif isinstance(obj, list):
            for v in obj:
                r = _achar(v, nomes, prof + 1)
                if r:
                    return r
        return None

    def consultar_placa_externo(placa):
        """Chama o provedor configurado em APP_PLACA_URL. Retorna dict(marca, modelo, cor, ano) ou levanta ValueError(mensagem)."""
        url_tpl = os.environ.get("APP_PLACA_URL", "").strip()
        if not url_tpl:
            raise LookupError("nao_configurada")
        token = os.environ.get("APP_PLACA_TOKEN", "")
        url = url_tpl.replace("{placa}", placa).replace("{token}", token)
        headers = {"Accept": "application/json", "User-Agent": "WE-Controle-Acessos/1.0"}
        try:
            for k, v in json.loads(os.environ.get("APP_PLACA_HEADERS", "{}") or "{}").items():
                headers[k] = str(v).replace("{token}", token)
        except ValueError:
            raise ValueError("Configuração APP_PLACA_HEADERS inválida (precisa ser JSON).")
        try:
            with urlrequest.urlopen(urlrequest.Request(url, headers=headers), timeout=10) as r:
                dados = json.loads(r.read().decode("utf-8", "replace"))
        except urlerror.HTTPError as e:
            if e.code in (404, 422):
                raise ValueError("Placa não encontrada no serviço de consulta.")
            if e.code in (401, 403):
                raise ValueError("Serviço de consulta recusou o acesso (verifique o token).")
            if e.code == 429 or e.code == 402:
                raise ValueError("Limite/saldo do serviço de consulta esgotado.")
            raise ValueError(f"Serviço de consulta respondeu erro {e.code}.")
        except (urlerror.URLError, TimeoutError, OSError):
            raise ValueError("Serviço de consulta indisponível no momento.")
        except ValueError:
            raise ValueError("Resposta inesperada do serviço de consulta.")
        r = dict(marca=_achar(dados, ["marca", "brand", "make"]), modelo=_achar(dados, ["modelo", "model"]),
                 cor=_achar(dados, ["cor", "color", "colour"]), ano=_achar(dados, ["anomodelo", "ano", "year", "anofabricacao"]))
        if not r["modelo"]:
            r["modelo"] = _achar(dados, ["marcamodelo", "veiculo", "descricao"])
        if not (r["modelo"] or r["marca"] or r["cor"]):
            raise ValueError("O serviço não retornou dados para esta placa.")
        return r

    @app.route("/api/placa/<placa>")
    @login_obrigatorio
    def api_placa(placa):
        placa = re.sub(r"[^A-Za-z0-9]", "", placa).upper()
        if not PLACA_RE.match(placa):
            return jsonify(erro="Placa inválida."), 400
        c = g.db.execute("SELECT * FROM placas_consulta WHERE placa=?", (placa,)).fetchone()
        if c and c["consultado_em"] > (datetime.now(db.TZ) - timedelta(days=90)).strftime("%Y-%m-%d %H:%M:%S"):
            return jsonify(placa=placa, marca=c["marca"], modelo=c["modelo"], cor=c["cor"], ano=c["ano"], fonte="cache")
        uma_hora = (datetime.now(db.TZ) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
        if g.db.execute("SELECT COUNT(*) FROM log WHERE acao='consultar_placa' AND usuario=? AND quando>?", (g.user["login"], uma_hora)).fetchone()[0] >= 60:
            return jsonify(erro="Muitas consultas na última hora. Preencha manualmente."), 429
        try:
            r = consultar_placa_externo(placa)
        except LookupError:
            return jsonify(erro="Consulta automática de placa não está configurada. Preencha modelo e cor manualmente.", configurada=False), 501
        except ValueError as e:
            log("consultar_placa", "venda", None, {"placa": placa, "resultado": "falha", "motivo": str(e)})
            g.db.commit()
            return jsonify(erro=str(e)), 502
        g.db.execute("INSERT OR REPLACE INTO placas_consulta(placa,marca,modelo,cor,ano,consultado_em) VALUES (?,?,?,?,?,?)",
                     (placa, r["marca"], r["modelo"], r["cor"], r["ano"], db.agora()))
        log("consultar_placa", "venda", None, {"placa": placa, "resultado": "ok"})
        g.db.commit()
        return jsonify(placa=placa, fonte="servico", **r)

    # ------------------------------------------------------------ log
    @app.route("/log")
    @login_obrigatorio
    def ver_log():
        entidade, usuario, q = request.args.get("entidade", ""), request.args.get("usuario", ""), request.args.get("q", "").strip()
        pagina = max(1, int(request.args.get("p", 1) if request.args.get("p", "1").isdigit() else 1))
        where, params = "WHERE 1=1", []
        if entidade:
            where += " AND entidade=?"; params.append(entidade)
        if usuario:
            where += " AND usuario=?"; params.append(usuario)
        if q:
            where += " AND (detalhes LIKE ? OR acao LIKE ?)"; params += [f"%{q}%"] * 2
        if request.args.get("csv"):
            rows = g.db.execute(f"SELECT * FROM log {where} ORDER BY id DESC", params).fetchall()
            out = io.StringIO()
            w = csv.writer(out, delimiter=";")
            w.writerow(["quando", "usuario", "acao", "entidade", "entidade_id", "detalhes", "ip"])
            for r in rows:
                w.writerow([r["quando"], r["usuario"], r["acao"], r["entidade"], r["entidade_id"], r["detalhes"], r["ip"]])
            return Response("﻿" + out.getvalue(), mimetype="text/csv",
                            headers={"Content-Disposition": "attachment; filename=log.csv"})
        total = g.db.execute(f"SELECT COUNT(*) FROM log {where}", params).fetchone()[0]
        rows = g.db.execute(f"SELECT * FROM log {where} ORDER BY id DESC LIMIT 100 OFFSET ?", params + [(pagina - 1) * 100]).fetchall()
        usuarios_ = [r[0] for r in g.db.execute("SELECT DISTINCT usuario FROM log WHERE usuario IS NOT NULL ORDER BY 1")]
        return render_template("log.html", rows=rows, total=total, pagina=pagina, entidade=entidade, usuario=usuario, q=q, usuarios=usuarios_)

    # ------------------------------------------------------------ backup
    @app.route("/backup", methods=["GET", "POST"])
    @login_obrigatorio
    def pagina_backup():
        if request.method == "POST":
            if not g.user["admin"]:
                abort(403)
            try:
                arq = backup.fazer_backup("backup")
                log("backup", "sistema", None, {"arquivo": arq.name})
                g.db.commit()
                flash(f"Backup criado: {arq.name}", "ok")
            except Exception as e:
                flash(f"Falha no backup: {e}", "erro")
            return redirect(url_for("pagina_backup"))
        arqs = [(f.name, f.stat().st_size, datetime.fromtimestamp(f.stat().st_mtime, db.TZ)) for f in backup.listar()]
        porta = int(os.environ.get("APP_PORT", 5000))
        return render_template("backup.html", arqs=arqs, pasta=str(db.BACKUP_DIR), enderecos=rede.enderecos(porta),
                               aqui=request.host, porta=porta)

    @app.route("/backup/<nome>")
    @admin_obrigatorio
    def backup_baixar(nome):
        if not re.fullmatch(r"[A-Za-z0-9_]+\.zip", nome):
            abort(404)
        caminho = db.BACKUP_DIR / nome
        if not caminho.is_file():
            abort(404)
        log("baixar_backup", "sistema", None, {"arquivo": nome})
        g.db.commit()
        return send_file(caminho, as_attachment=True)

    @app.route("/backup/restaurar", methods=["POST"])
    @admin_obrigatorio
    def backup_restaurar():
        """Restaura o banco a partir de um backup existente ou de um .zip enviado. Exige senha e confirmação."""
        voltar = redirect(url_for("pagina_backup"))
        if limpa("confirmacao").upper() != "RESTAURAR":
            flash("Digite RESTAURAR para confirmar.", "erro")
            return voltar
        if not check_password_hash(g.user["senha_hash"], request.form.get("senha", "")):
            log("restaurar_backup_negado", "sistema", None, {"motivo": "senha incorreta"})
            g.db.commit()
            flash("Senha incorreta. Nada foi restaurado.", "erro")
            return voltar
        enviado = request.files.get("arquivo")
        nome = limpa("nome")
        tmp_dir = None
        try:
            if enviado and enviado.filename:
                ext = Path(enviado.filename).suffix.lower()
                if ext not in (".zip", ".db"):
                    flash("Envie o arquivo .zip gerado pelo backup (ou o controle.db).", "erro")
                    return voltar
                tmp_dir = tempfile.mkdtemp(prefix="restaurar_")
                caminho = Path(tmp_dir) / ("enviado" + ext)
                enviado.save(caminho)
                origem = enviado.filename
            else:
                if not re.fullmatch(r"[A-Za-z0-9_]+\.zip", nome) or not (db.BACKUP_DIR / nome).is_file():
                    flash("Escolha um backup da lista ou envie um arquivo .zip.", "erro")
                    return voltar
                caminho, origem = db.BACKUP_DIR / nome, nome
            usuario, ip = g.user, request.remote_addr
            g.db.close()
            try:
                r = backup.restaurar(caminho)
            except Exception as e:
                g.db = db.connect()
                log("restaurar_backup_falhou", "sistema", None, {"arquivo": origem, "erro": str(e)})
                g.db.commit()
                flash(f"Não foi possível restaurar (os dados atuais foram mantidos): {e}", "erro")
                return voltar
            # o log da restauração é gravado no banco já restaurado (o log antigo volta ao estado do backup)
            c = db.connect()
            db.registrar_log(c, usuario, "restaurar_backup", "sistema", None,
                             {"arquivo": origem, "seguranca": r["seguranca"], "comprovantes": r["comprovantes"]}, ip)
            c.commit()
            c.close()
            g.db = db.connect()
        finally:
            if tmp_dir:
                shutil.rmtree(tmp_dir, ignore_errors=True)
        session.clear()  # os usuários podem ser outros no backup: todos entram de novo
        flash(f"Backup restaurado ({origem}). Entre novamente. Estado anterior guardado em {r['seguranca']}.", "ok")
        return redirect(url_for("login"))

    return app


if __name__ == "__main__":
    import threading as _t
    import webbrowser

    # 0.0.0.0 = aceita conexões das outras estações da rede. Para usar só neste computador: APP_HOST=127.0.0.1
    host, porta = os.environ.get("APP_HOST", "0.0.0.0"), int(os.environ.get("APP_PORT", 5000))
    print(f"\n  {db.EMPRESA} — {db.TITULO}")
    print(f"  Neste computador:        http://127.0.0.1:{porta}")
    if host != "127.0.0.1":
        for url, _ in rede.enderecos(porta):
            print(f"  Outras estações da rede: {url}")
    print("  (feche esta janela para encerrar o sistema)\n")
    if not os.environ.get("APP_NO_BROWSER"):
        _t.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{porta}")).start()
    aplicacao = criar_app()
    try:
        from waitress import serve  # servidor próprio para uso por várias pessoas ao mesmo tempo
        serve(aplicacao, host=host, port=porta, threads=int(os.environ.get("APP_THREADS", 8)),
              max_request_body_size=520 * 1024 * 1024)
    except ImportError:
        print("  Aviso: 'waitress' não instalado; usando o servidor simples (rode: pip install -r requirements.txt)")
        aplicacao.run(host=host, port=porta, threaded=True)
