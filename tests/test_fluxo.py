import io
import re
import sqlite3

import pytest
from werkzeug.security import generate_password_hash

import app as app_mod
import backup
import db


@pytest.fixture()
def cli(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "controle.db")
    monkeypatch.setattr(db, "UPLOAD_DIR", tmp_path / "data" / "comprovantes")
    monkeypatch.setattr(db, "BACKUP_DIR", tmp_path / "backups")
    a = app_mod.criar_app(testando=True)
    c = db.connect()
    c.execute("INSERT INTO usuarios(nome,login,senha_hash,admin,criado_em) VALUES ('Admin','admin',?,1,?)", (generate_password_hash("senha-de-teste-123"), db.agora()))
    c.execute("INSERT INTO usuarios(nome,login,senha_hash,admin,criado_em) VALUES ('Operador','op',?,0,?)", (generate_password_hash("senha-de-teste-123"), db.agora()))
    c.commit(); c.close()
    return a.test_client()


def csrf(cli):
    cli.get("/login", follow_redirects=True)  # com banco vazio redireciona para /primeiro-acesso
    with cli.session_transaction() as s:
        return s["csrf"]


def post(cli, url, data=None, **kw):
    d = dict(data or {}); d["_csrf"] = csrf(cli)
    return cli.post(url, data=d, follow_redirects=True, **kw)


def entrar(cli, login="admin"):
    r = post(cli, "/login", {"login": login, "senha": "senha-de-teste-123"})
    assert r.status_code == 200
    return cli


V = dict(apartamento="23", bloco="4", solicitante_nome="Maria Moradora")
COND = dict(nome="Condominio Exemplo", cep="13000-000", logradouro="Rua A", numero="10", bairro="Centro", cidade="Campinas", uf="sp",
            telefone="(19) 99999-9999", zelador="Seu João")


def prepara(cli):
    entrar(cli)
    post(cli, "/cadastros/condominios", COND)
    c = db.connect()
    cid = c.execute("SELECT id FROM condominios").fetchone()[0]
    tipo = c.execute("SELECT id FROM tipos_acesso WHERE codigo='tag_veicular_controlid'").fetchone()[0]
    c.execute("UPDATE tipos_acesso SET valor_centavos=3500 WHERE id=?", (tipo,)); c.commit(); c.close()
    r = post(cli, "/cadastros/tags", dict(numeros="193CA7\n193CA8", tipo_id=tipo, condominio_id=cid, levado_por="Carlos Entregador", data_levada="2026-10-01"))
    assert "2 tag(s) registrada(s)" in r.get_data(as_text=True)
    return cid, tipo


def test_csrf_obrigatorio(cli):
    assert cli.post("/login", data={"login": "admin", "senha": "senha-de-teste-123"}).status_code == 400


def test_login_errado_registra_log(cli):
    r = post(cli, "/login", {"login": "admin", "senha": "errada"})
    assert "inválidos" in r.get_data(as_text=True)
    assert db.connect().execute("SELECT COUNT(*) FROM log WHERE acao='login_falhou'").fetchone()[0] == 1


def test_condominio_salvar_atualizar_apagar(cli):
    entrar(cli)
    assert "cadastrado" in post(cli, "/cadastros/condominios", COND).get_data(as_text=True)
    c = db.connect()
    row = c.execute("SELECT * FROM condominios").fetchone()
    assert row["uf"] == "SP" and row["telefone"] == "19999999999"
    r = post(cli, "/cadastros/condominios", {**COND, "id": row["id"], "zelador": "Novo Zelador"})
    assert "atualizado" in r.get_data(as_text=True)
    assert c.execute("SELECT zelador FROM condominios").fetchone()[0] == "Novo Zelador"
    post(cli, f"/cadastros/condominios/{row['id']}/apagar")
    assert c.execute("SELECT COUNT(*) FROM condominios").fetchone()[0] == 0
    acoes = [r[0] for r in c.execute("SELECT acao FROM log WHERE entidade='condominio' ORDER BY id")]
    assert acoes == ["criar", "atualizar", "apagar"]


def test_condominio_com_tags_nao_apaga(cli):
    cid, _ = prepara(cli)
    r = post(cli, f"/cadastros/condominios/{cid}/apagar")
    assert "há tags vinculadas" in r.get_data(as_text=True)


def test_venda_sem_comprovante_fica_pendente_e_nao_libera(cli):
    cid, _ = prepara(cli)
    c = db.connect()
    tag = c.execute("SELECT id FROM tags WHERE numero='193CA7'").fetchone()[0]
    post(cli, "/vendas/nova", dict(**V, tag_id=tag, placa="abc1d23", modelo="Civic", cor="Preto"), content_type="multipart/form-data")
    v = c.execute("SELECT * FROM vendas").fetchone()
    assert v["status"] == "pendente" and v["valor_centavos"] == 3500 and v["placa"] == "ABC1D23"
    assert c.execute("SELECT status FROM tags WHERE id=?", (tag,)).fetchone()[0] == "reservada"
    r = post(cli, f"/vendas/{v['id']}/liberar", {"conferi": "1"})
    assert "não pode ser liberada" in r.get_data(as_text=True)
    assert c.execute("SELECT status FROM vendas").fetchone()[0] == "pendente"
    # anexa comprovante e libera
    post(cli, f"/vendas/{v['id']}/comprovante", dict(**V, data_pagamento="2026-10-10", forma_pagamento="Pix", comprovante_numero="E123456789 ABC",
                                                      placa="ABC1D23", modelo="Civic", cor="Preto"), content_type="multipart/form-data")
    post(cli, f"/vendas/{v['id']}/liberar", {"conferi": "1"})
    assert c.execute("SELECT status, comprovante_numero FROM vendas").fetchone()[:] == ("liberada", "E123456789ABC")
    assert c.execute("SELECT status FROM tags WHERE id=?", (tag,)).fetchone()[0] == "vendida"


def test_comprovante_pode_ser_reutilizado_em_outra_venda(cli):
    cid, _ = prepara(cli)
    c = db.connect()
    t1, t2 = [r[0] for r in c.execute("SELECT id FROM tags ORDER BY id")]
    pdf = b"%PDF-1.4 comprovante de teste"
    base = dict(**V, data_pagamento="2026-10-10", forma_pagamento="Pix", placa="ABC1234", modelo="Gol", cor="Branco")
    post(cli, "/vendas/nova", {**base, "tag_id": t1, "comprovante_arquivo": (io.BytesIO(pdf), "comp.pdf")}, content_type="multipart/form-data")
    v = c.execute("SELECT * FROM vendas").fetchone()
    assert v["status"] == "liberada" and v["comprovante_sha256"] and (db.UPLOAD_DIR / v["comprovante_arquivo"]).is_file()
    assert cli.get(f"/comprovantes/{v['id']}").status_code == 200
    comprovante_id = v["comprovante_id"]
    # O mesmo arquivo cadastrado pode ser selecionado em outra operação sem novo upload.
    post(cli, "/vendas/nova", {**base, "tag_id": t2, "comprovante_id": str(comprovante_id)}, content_type="multipart/form-data")
    vendas = c.execute("SELECT comprovante_id, operacao_id, status FROM vendas ORDER BY id").fetchall()
    assert len(vendas) == 2
    assert [v["comprovante_id"] for v in vendas] == [comprovante_id, comprovante_id]
    assert vendas[0]["operacao_id"] != vendas[1]["operacao_id"]
    assert all(v["status"] == "liberada" for v in vendas)
    assert c.execute("SELECT COUNT(*) FROM comprovantes").fetchone()[0] == 1


def test_venda_com_varios_tipos_compartilha_comprovante(cli):
    cid, _ = prepara(cli)
    c = db.connect()
    tag_veicular = c.execute("SELECT id FROM tags ORDER BY id LIMIT 1").fetchone()[0]
    tipo_pedestre = c.execute("SELECT id FROM tipos_acesso WHERE codigo='tag_pedestre_nice'").fetchone()[0]
    c.execute("UPDATE tipos_acesso SET valor_centavos=1800 WHERE id=?", (tipo_pedestre,))
    c.execute(
        "INSERT INTO tags(numero,tipo_id,condominio_id,data_levada,levado_por,cadastrado_por,criado_em,atualizado_em) "
        "VALUES ('P-001',?,?,?,'Carlos',1,?,?)",
        (tipo_pedestre, cid, "2026-10-01", db.agora(), db.agora()),
    )
    tag_pedestre = c.execute("SELECT id FROM tags WHERE numero='P-001'").fetchone()[0]
    c.commit()
    base = dict(**V, data_pagamento="2026-10-10", forma_pagamento="Pix", placa="ABC1234", modelo="Gol", cor="Branco",
                comprovante_numero="E2E-LOTE-001")
    r = post(cli, "/vendas/nova", {**base, "tag_ids": [str(tag_veicular), str(tag_pedestre)]}, content_type="multipart/form-data")
    assert "2 itens" in r.get_data(as_text=True)
    vendas = c.execute("SELECT * FROM vendas ORDER BY id").fetchall()
    assert len(vendas) == 2
    assert len({v["operacao_id"] for v in vendas}) == 1
    assert len({v["comprovante_id"] for v in vendas}) == 1
    assert sum(v["valor_centavos"] for v in vendas) == 5300
    assert {v["status"] for v in vendas} == {"liberada"}
    assert {v["status"] for v in c.execute("SELECT status FROM tags WHERE id IN (?,?)", (tag_veicular, tag_pedestre))} == {"vendida"}
    detalhe = cli.get(f"/vendas/{vendas[0]['id']}").get_data(as_text=True)
    assert "Tag pedestre Nice" in detalhe and "R$ 53,00" in detalhe


def test_venda_lote_nao_excede_saldo_da_solicitacao(cli):
    cid, _ = prepara(cli)
    c = db.connect()
    r = post(cli, "/solicitacoes", dict(condominio_id=cid, apartamento="23", bloco="4",
                                        solicitante_nome="Maria Moradora", quantidade="1", motivo="Uma tag"))
    assert "Solicitação registrada" in r.get_data(as_text=True)
    sid = c.execute("SELECT id FROM solicitacoes").fetchone()[0]
    tag_ids = [str(row[0]) for row in c.execute("SELECT id FROM tags ORDER BY id")]
    base = dict(**V, solicitacao_id=str(sid), placa="ABC1234", modelo="Gol", cor="Branco")
    r = post(cli, "/vendas/nova", {**base, "tag_ids": tag_ids}, content_type="multipart/form-data")
    assert "excede o saldo" in r.get_data(as_text=True)
    assert c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 0
    assert {row[0] for row in c.execute("SELECT status FROM tags")} == {"disponivel"}


def test_validacoes_placa_e_arquivo(cli):
    cid, _ = prepara(cli)
    tag = db.connect().execute("SELECT id FROM tags").fetchone()[0]
    r = post(cli, "/vendas/nova", dict(**V, tag_id=tag, placa="XX", modelo="a", cor="b"), content_type="multipart/form-data")
    assert "Placa inválida" in r.get_data(as_text=True)
    r = post(cli, "/vendas/nova", dict(**V, tag_id=tag, placa="ABC1234", modelo="a", cor="b", comprovante_arquivo=(io.BytesIO(b"MZ exe"), "x.exe")),
             content_type="multipart/form-data")
    assert "PDF ou imagem" in r.get_data(as_text=True)
    assert db.connect().execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 0


def test_cancelar_devolve_tag_e_historico_fica(cli):
    cid, _ = prepara(cli)
    c = db.connect()
    tag = c.execute("SELECT id FROM tags").fetchone()[0]
    post(cli, "/vendas/nova", dict(**V, tag_id=tag, placa="ABC1234", modelo="a", cor="b"), content_type="multipart/form-data")
    vid = c.execute("SELECT id FROM vendas").fetchone()[0]
    post(cli, f"/vendas/{vid}/cancelar", {"motivo": "cliente desistiu"})
    assert c.execute("SELECT status FROM vendas").fetchone()[0] == "cancelada"
    assert c.execute("SELECT status FROM tags WHERE id=?", (tag,)).fetchone()[0] == "disponivel"
    r = post(cli, f"/cadastros/tags/{tag}/apagar")
    assert "histórico" in r.get_data(as_text=True)


def test_operador_nao_acessa_admin(cli):
    entrar(cli, "op")
    assert cli.get("/cadastros/usuarios").status_code == 403
    assert post(cli, "/backup").status_code == 403


def test_log_e_imutavel(cli):
    entrar(cli)
    c = db.connect()
    assert c.execute("SELECT COUNT(*) FROM log").fetchone()[0] >= 1
    with pytest.raises(sqlite3.DatabaseError):
        c.execute("UPDATE log SET acao='x'")
    with pytest.raises(sqlite3.DatabaseError):
        c.execute("DELETE FROM log")


def test_backup_verificar_restaurar(cli):
    cid, _ = prepara(cli)
    c = db.connect()
    tag = c.execute("SELECT id FROM tags").fetchone()[0]
    post(cli, "/vendas/nova", dict(**V, tag_id=tag, placa="ABC1234", modelo="a", cor="b", comprovante_numero="E1", data_pagamento="2026-10-10", forma_pagamento="Pix"),
         content_type="multipart/form-data")
    arq = backup.fazer_backup()
    assert backup.verificar(arq) == []
    # desastre: perde tudo
    c.close()
    for ext in ("", "-wal", "-shm"):
        p = db.Path(str(db.DB_PATH) + ext)
        p.exists() and p.unlink()
    backup.restaurar(arq)
    c2 = db.connect()
    assert c2.execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 1
    assert c2.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # backup adulterado é detectado
    import zipfile
    ruim = db.BACKUP_DIR / "backup_ruim.zip"
    with zipfile.ZipFile(arq) as zi, zipfile.ZipFile(ruim, "w") as zo:
        for n in zi.namelist():
            zo.writestr(n, zi.read(n) + (b"x" if n == "controle.db" else b""))
    assert backup.verificar(ruim)


def _venda_e_backup(cli):
    prepara(cli)
    tag = db.connect().execute("SELECT id FROM tags").fetchone()[0]
    post(cli, "/vendas/nova", dict(**V, tag_id=tag, placa="ABC1234", modelo="a", cor="b", comprovante_numero="E1", data_pagamento="2026-10-10", forma_pagamento="Pix"),
         content_type="multipart/form-data")
    return backup.fazer_backup()


def test_restaurar_pela_tela(cli):
    arq = _venda_e_backup(cli)
    c = db.connect()
    c.execute("DELETE FROM vendas"); c.commit(); c.close()  # "desastre" parcial
    ok = dict(nome=arq.name, senha="senha-de-teste-123", confirmacao="restaurar")
    # senha errada / sem confirmação: nada muda
    r = post(cli, "/backup/restaurar", {**ok, "senha": "errada123"})
    assert "Senha incorreta" in r.get_data(as_text=True)
    r = post(cli, "/backup/restaurar", {**ok, "confirmacao": "talvez"})
    assert "Digite RESTAURAR" in r.get_data(as_text=True)
    assert db.connect().execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 0
    # certo: dados voltam, estado anterior é guardado, sessão é encerrada e a ação fica no log
    r = post(cli, "/backup/restaurar", ok)
    assert "Backup restaurado" in r.get_data(as_text=True)
    c = db.connect()
    assert c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM log WHERE acao='restaurar_backup' AND usuario='admin'").fetchone()[0] == 1
    assert list(db.BACKUP_DIR.glob("antes_de_restaurar_*.zip"))
    assert cli.get("/vendas").status_code == 302  # precisa entrar de novo


def test_restaurar_enviando_zip_e_rejeita_adulterado(cli):
    arq = _venda_e_backup(cli)
    c = db.connect()
    c.execute("DELETE FROM vendas"); c.commit(); c.close()
    entrar(cli)
    ok = dict(senha="senha-de-teste-123", confirmacao="RESTAURAR")
    # zip adulterado: recusado, dados atuais mantidos
    import zipfile
    ruim = db.BACKUP_DIR / "backup_adulterado.zip"
    with zipfile.ZipFile(arq) as zi, zipfile.ZipFile(ruim, "w") as zo:
        for n in zi.namelist():
            zo.writestr(n, zi.read(n) + (b"x" if n == "controle.db" else b""))
    r = post(cli, "/backup/restaurar", {**ok, "arquivo": (io.BytesIO(ruim.read_bytes()), "x.zip")}, content_type="multipart/form-data")
    assert "dados atuais foram mantidos" in r.get_data(as_text=True)
    assert db.connect().execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 0
    # zip íntegro enviado: restaura
    r = post(cli, "/backup/restaurar", {**ok, "arquivo": (io.BytesIO(arq.read_bytes()), "backup.zip")}, content_type="multipart/form-data")
    assert "Backup restaurado" in r.get_data(as_text=True)
    assert db.connect().execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 1


def test_primeiro_acesso_restaura_backup_zip_e_db(tmp_path, monkeypatch):
    # sistema A gera o backup
    monkeypatch.setattr(db, "DATA_DIR", tmp_path / "A" / "data")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "A" / "data" / "controle.db")
    monkeypatch.setattr(db, "UPLOAD_DIR", tmp_path / "A" / "data" / "comprovantes")
    monkeypatch.setattr(db, "BACKUP_DIR", tmp_path / "A" / "backups")
    a = app_mod.criar_app(testando=True)
    c = db.connect()
    c.execute("INSERT INTO usuarios(nome,login,senha_hash,admin,criado_em) VALUES ('Admin','admin',?,1,?)", (generate_password_hash("senha-de-teste-123"), db.agora()))
    c.commit(); c.close()
    cli = a.test_client(); prepara(cli)
    zipado = backup.fazer_backup()
    solto = tmp_path / "controle.db"
    o, d = sqlite3.connect(db.DB_PATH), sqlite3.connect(solto)
    o.backup(d); d.close(); o.close()  # cópia consistente (copiar só o arquivo com o banco em uso pode vir incompleto)
    # instalação B, vazia: o campo aparece e restaura
    for nome, arq in (("zip", zipado), ("db", solto)):
        monkeypatch.setattr(db, "DATA_DIR", tmp_path / nome / "data")
        monkeypatch.setattr(db, "DB_PATH", tmp_path / nome / "data" / "controle.db")
        monkeypatch.setattr(db, "UPLOAD_DIR", tmp_path / nome / "data" / "comprovantes")
        monkeypatch.setattr(db, "BACKUP_DIR", tmp_path / nome / "backups")
        cb = app_mod.criar_app(testando=True).test_client()
        assert "Já tem um backup?" in cb.get("/primeiro-acesso").get_data(as_text=True)
        r = post(cb, "/primeiro-acesso/restaurar", {"arquivo": (io.BytesIO(arq.read_bytes()), arq.name)}, content_type="multipart/form-data")
        assert "Backup restaurado" in r.get_data(as_text=True)
        assert db.connect().execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 2
        # depois de existir usuário, a rota fica fechada
        r = cb.post("/primeiro-acesso/restaurar", data={"_csrf": csrf(cb)})
        assert r.status_code == 403
    # arquivo qualquer renomeado para .db é recusado
    lixo = tmp_path / "lixo.db"; lixo.write_bytes(b"nao sou um banco")
    with pytest.raises(RuntimeError):
        backup.restaurar(lixo)


def test_operador_nao_restaura(cli):
    arq = _venda_e_backup(cli)
    cli.post("/sair", data={"_csrf": csrf(cli)})
    entrar(cli, "op")
    r = post(cli, "/backup/restaurar", dict(nome=arq.name, senha="senha-de-teste-123", confirmacao="RESTAURAR"))
    assert r.status_code == 403
    assert "Restaurar backup" not in cli.get("/backup").get_data(as_text=True)


def test_primeiro_acesso_cria_admin_so_uma_vez(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "data" / "controle.db")
    monkeypatch.setattr(db, "UPLOAD_DIR", tmp_path / "data" / "comprovantes")
    monkeypatch.setattr(db, "BACKUP_DIR", tmp_path / "backups")
    cli = app_mod.criar_app(testando=True).test_client()
    r = cli.get("/login")
    assert r.status_code == 302 and "primeiro-acesso" in r.headers["Location"]
    r = post(cli, "/primeiro-acesso", dict(nome="Admin Teste", login="admin-teste", senha="senha-de-teste-123", senha2="senha-de-teste-123"))
    assert "Administrador criado" in r.get_data(as_text=True)
    assert db.connect().execute("SELECT admin FROM usuarios WHERE login='admin-teste'").fetchone()[0] == 1
    r = cli.get("/primeiro-acesso")  # depois de criado, não abre mais
    assert r.status_code == 302 and "primeiro-acesso" not in r.headers["Location"]



def test_lote_de_tags_disponiveis_e_log(cli):
    entrar(cli)
    post(cli, "/cadastros/condominios", COND)
    c = db.connect()
    cid = c.execute("SELECT id FROM condominios").fetchone()[0]
    tipo = c.execute("SELECT id FROM tipos_acesso WHERE codigo='tag_veicular_nice'").fetchone()[0]
    nums = "\n".join(f"N{i:03d}" for i in range(1, 11))
    r = post(cli, "/cadastros/tags", dict(numeros=nums, tipo_id=tipo, condominio_id=cid, levado_por="Carlos", data_levada="2026-10-05"))
    assert "10 tag(s) registrada(s)" in r.get_data(as_text=True)
    rows = c.execute("SELECT * FROM tags").fetchall()
    assert len(rows) == 10 and {r_["status"] for r_ in rows} == {"disponivel"} and {r_["levado_por"] for r_ in rows} == {"Carlos"}
    assert c.execute("SELECT COUNT(*) FROM log WHERE entidade='tag' AND acao='criar'").fetchone()[0] == 10
    assert c.execute("SELECT COUNT(*) FROM log WHERE acao='criar_lote'").fetchone()[0] == 1
    # as 10 aparecem para venda
    assert cli.get("/vendas/nova").get_data(as_text=True).count("data-cond=") == 10
    # lote com repetida: nada é gravado
    r = post(cli, "/cadastros/tags", dict(numeros="N001, N050; N051", tipo_id=tipo, condominio_id=cid, levado_por="Carlos", data_levada="2026-10-05"))
    assert "nada foi gravado" in r.get_data(as_text=True)
    assert c.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 10
    # separadores variados e repetidos na própria lista
    post(cli, "/cadastros/tags", dict(numeros="x1 x2,x3;x1\nx4", tipo_id=tipo, condominio_id=cid, levado_por="Ana", data_levada="2026-10-05"))
    assert c.execute("SELECT COUNT(*) FROM tags").fetchone()[0] == 14
    # sem responsável -> erro
    r = post(cli, "/cadastros/tags", dict(numeros="zz", tipo_id=tipo, condominio_id=cid, levado_por="", data_levada="2026-10-05"))
    assert "responsável" in r.get_data(as_text=True)


def test_venda_exige_apartamento_e_solicitante_e_guarda_vinculo(cli):
    cid, _ = prepara(cli)
    c = db.connect()
    tag = c.execute("SELECT id FROM tags").fetchone()[0]
    r = post(cli, "/vendas/nova", dict(tag_id=tag, placa="ABC1234", modelo="a", cor="b"), content_type="multipart/form-data")
    t = r.get_data(as_text=True)
    assert "Informe o apartamento" in t and "pessoa que solicitou" in t
    post(cli, "/vendas/nova", dict(**V, tag_id=tag, placa="ABC1234", modelo="Gol", cor="Prata"), content_type="multipart/form-data")
    v = c.execute("SELECT apartamento, bloco, solicitante_nome, placa FROM vendas").fetchone()
    assert tuple(v) == ("23", "4", "Maria Moradora", "ABC1234")
    assert "Maria Moradora" in cli.get("/vendas").get_data(as_text=True)


def test_solicitacao_fluxo_completo(cli):
    cid, tipo = prepara(cli)
    c = db.connect()
    r = post(cli, "/solicitacoes", dict(condominio_id=cid, apartamento="12", bloco="B", solicitante_nome="José", quantidade="2", motivo="Comprou carro novo"))
    assert "Solicitação registrada" in r.get_data(as_text=True)
    sol = c.execute("SELECT * FROM solicitacoes").fetchone()
    assert sol["status"] == "aberta" and sol["quantidade"] == 2
    # validações
    r = post(cli, "/solicitacoes", dict(condominio_id=cid, apartamento="", solicitante_nome="", quantidade="0", motivo=""))
    t = r.get_data(as_text=True)
    assert "Informe o apartamento" in t and "de 1 a 50" in t and "motivo" in t
    # tela de venda vem preenchida
    t = cli.get(f"/vendas/nova?solicitacao={sol['id']}").get_data(as_text=True)
    assert 'value="12"' in t and 'value="José"' in t and "Atendendo a solicitação" in t
    t1, t2 = [r_[0] for r_ in c.execute("SELECT id FROM tags ORDER BY id")]
    base = dict(solicitacao_id=sol["id"], apartamento="12", bloco="B", solicitante_nome="José", placa="ABC1D23", modelo="Civic", cor="Preto")
    post(cli, "/vendas/nova", {**base, "tag_id": t1}, content_type="multipart/form-data")
    assert c.execute("SELECT status FROM solicitacoes").fetchone()[0] == "em_atendimento"
    post(cli, "/vendas/nova", {**base, "tag_id": t2, "placa": "DEF4567"}, content_type="multipart/form-data")
    assert c.execute("SELECT status FROM solicitacoes").fetchone()[0] == "atendida"
    # cancelar uma venda reabre o atendimento
    vid = c.execute("SELECT id FROM vendas ORDER BY id LIMIT 1").fetchone()[0]
    post(cli, f"/vendas/{vid}/cancelar", {"motivo": "placa errada"})
    assert c.execute("SELECT status FROM solicitacoes").fetchone()[0] == "em_atendimento"
    # solicitação encerrada não aceita mais venda; cancelar exige motivo
    r = post(cli, f"/solicitacoes/{sol['id']}/status", {"status": "cancelada", "motivo": ""})
    assert "motivo" in r.get_data(as_text=True)
    post(cli, f"/solicitacoes/{sol['id']}/status", {"status": "cancelada", "motivo": "morador desistiu"})
    assert tuple(c.execute("SELECT status, motivo_cancelamento FROM solicitacoes").fetchone()) == ("cancelada", "morador desistiu")
    r = post(cli, "/vendas/nova", {**base, "tag_id": t1}, content_type="multipart/form-data")
    assert "já foi atendida/cancelada" in r.get_data(as_text=True)
    acoes = {r_[0] for r_ in c.execute("SELECT acao FROM log WHERE entidade='solicitacao'")}
    assert {"criar", "status_automatico", "alterar_status"} <= acoes


def test_solicitacao_de_outro_condominio_e_bloqueada(cli):
    cid, tipo = prepara(cli)
    c = db.connect()
    post(cli, "/cadastros/condominios", {**COND, "nome": "Outro Condomínio"})
    outro = c.execute("SELECT id FROM condominios WHERE nome='Outro Condomínio'").fetchone()[0]
    post(cli, "/solicitacoes", dict(condominio_id=outro, apartamento="1", solicitante_nome="Ana", quantidade="1", motivo="teste"))
    sid = c.execute("SELECT id FROM solicitacoes").fetchone()[0]
    tag = c.execute("SELECT id FROM tags").fetchone()[0]
    r = post(cli, "/vendas/nova", dict(tag_id=tag, solicitacao_id=sid, apartamento="1", solicitante_nome="Ana", placa="ABC1234", modelo="a", cor="b"),
             content_type="multipart/form-data")
    assert "outro condomínio" in r.get_data(as_text=True)
    assert c.execute("SELECT COUNT(*) FROM vendas").fetchone()[0] == 0


def test_tela_condominio_tem_cep_e_script(cli):
    entrar(cli)
    assert 'name="cep"' in cli.get("/cadastros/condominios").get_data(as_text=True)
    js = cli.get("/static/app.js").get_data(as_text=True)
    assert "viacep.com.br" in js and "/api/placa/" in js


@pytest.fixture()
def servidor_placa():
    import json, threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    chamadas = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            chamadas.append((self.path, self.headers.get("Authorization")))
            if "ZZZ9Z99" in self.path:
                self.send_response(404); self.end_headers(); return
            corpo = json.dumps({"dados": {"MARCA": "VW", "MODELO": "T-CROSS", "cor": "PRETA", "anoModelo": "2022"}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(corpo)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", chamadas
    srv.shutdown()


def test_consulta_placa(cli, servidor_placa, monkeypatch):
    base, chamadas = servidor_placa
    entrar(cli)
    # sem configuração
    monkeypatch.delenv("APP_PLACA_URL", raising=False)
    r = cli.get("/api/placa/ABC1D23")
    assert r.status_code == 501 and r.get_json()["configurada"] is False
    assert cli.get("/api/placa/XX").status_code == 400
    # configurado
    monkeypatch.setenv("APP_PLACA_URL", base + "/consulta/{placa}")
    monkeypatch.setenv("APP_PLACA_HEADERS", '{"Authorization": "Bearer {token}"}')
    monkeypatch.setenv("APP_PLACA_TOKEN", "segredo")
    j = cli.get("/api/placa/abc1d23").get_json()
    assert (j["marca"], j["modelo"], j["cor"], j["ano"], j["fonte"]) == ("VW", "T-CROSS", "PRETA", "2022", "servico")
    assert chamadas[0] == ("/consulta/ABC1D23", "Bearer segredo")
    # segunda vez vem do cache (sem nova chamada ao serviço pago)
    assert cli.get("/api/placa/ABC1D23").get_json()["fonte"] == "cache" and len(chamadas) == 1
    # placa inexistente
    r = cli.get("/api/placa/ZZZ9Z99")
    assert r.status_code == 502 and "não encontrada" in r.get_json()["erro"]
    assert db.connect().execute("SELECT COUNT(*) FROM log WHERE acao='consultar_placa'").fetchone()[0] == 2


def test_migracao_banco_antigo(tmp_path, monkeypatch):
    import shutil
    from pathlib import Path
    monkeypatch.setattr(db, "BACKUP_DIR", tmp_path / "bk")
    fixture = Path(__file__).parent / "fixtures" / "v1.db"
    if not fixture.exists():
        pytest.skip("fixture binária omitida na vitrine pública")
    alvo = tmp_path / "controle.db"
    shutil.copy(fixture, alvo)
    c = db.connect(alvo)
    db.init_db(c)
    assert c.execute("PRAGMA user_version").fetchone()[0] == db.VERSAO_SCHEMA
    assert c.execute("PRAGMA foreign_key_check").fetchall() == [] and c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    tags_ = c.execute("SELECT numero, levado_por, status FROM tags ORDER BY id").fetchall()
    assert [tuple(t) for t in tags_] == [("193CA7", "Maria", "vendida"), ("193CA8", "Maria", "disponivel")]
    v = c.execute("SELECT apartamento, solicitante_nome, status, placa FROM vendas").fetchone()
    assert tuple(v) == ("Apto 2", "Maria", "liberada", "ABC1D23")
    migrada = c.execute("SELECT operacao_id, comprovante_id FROM vendas").fetchone()
    assert migrada["operacao_id"] is not None
    assert list((tmp_path / "bk").glob("antes_migracao_v2_*.db"))  # cópia de segurança feita
    assert list((tmp_path / "bk").glob("antes_migracao_v3_*.db"))
    assert c.execute("SELECT COUNT(*) FROM log WHERE acao='migrar'").fetchone()[0] == 2
    db.init_db(c)  # rodar de novo não faz nada
    assert c.execute("SELECT COUNT(*) FROM log WHERE acao='migrar'").fetchone()[0] == 2


def test_rede_saude_e_pagina_de_rede(cli):
    assert cli.get("/saude").data == b"ok"                      # teste de conexão de outra estação, sem login
    r = cli.get("/login")
    assert "Empresa de Portaria (exemplo)".encode() in r.data
    entrar(cli)
    r = cli.get("/backup")
    assert b"Acesso pelas outras esta" in r.data and b"/saude" in r.data


def test_tag_nao_vendida_duas_vezes_por_estacoes_diferentes(cli):
    """Duas estações tentando vender a mesma tag: só uma venda ativa."""
    c = db.connect()
    c.execute("INSERT INTO condominios(nome,criado_em,atualizado_em) VALUES ('Cond',?,?)", (db.agora(), db.agora()))
    c.execute("INSERT INTO tags(numero,tipo_id,condominio_id,data_levada,levado_por,cadastrado_por,criado_em,atualizado_em)"
              " VALUES ('1',3,1,'2026-10-01','X',1,?,?)", (db.agora(), db.agora()))
    c.commit(); c.close()
    outro = app_mod.criar_app(testando=True).test_client()
    entrar(cli); entrar(outro, "op")
    d = {"tag_id": 1, "apartamento": "1", "solicitante_nome": "A", "data_pagamento": "2026-10-14", "forma_pagamento": "Pix"}
    post(cli, "/vendas/nova", {**d, "comprovante_numero": "AAA111"})
    r = post(outro, "/vendas/nova", {**d, "comprovante_numero": "BBB222"})
    assert b"Escolha uma tag dispon" in r.data
    n = db.connect().execute("SELECT COUNT(*) FROM vendas WHERE tag_id=1 AND status<>'cancelada'").fetchone()[0]
    assert n == 1
