"""Comandos de administração.

    python manage.py criar-usuario [--admin]   # cria o primeiro administrador / novos usuários
"""
import getpass
import sys

from werkzeug.security import generate_password_hash

import db


def criar_usuario(admin: bool) -> None:
    conn = db.connect()
    db.init_db(conn)
    nome = input("Nome completo: ").strip()
    login = input("Login: ").strip()
    senha = getpass.getpass("Senha (mín. 8 caracteres): ")
    if not (nome and login) or len(senha) < 8 or senha != getpass.getpass("Repita a senha: "):
        sys.exit("Dados inválidos ou senhas diferentes.")
    cur = conn.execute(
        "INSERT INTO usuarios(nome, login, senha_hash, admin, criado_em) VALUES (?,?,?,?,?)",
        (nome, login, generate_password_hash(senha), int(admin), db.agora()))
    db.registrar_log(conn, None, "criar", "usuario", cur.lastrowid, {"login": login, "admin": admin, "via": "manage.py"})
    conn.commit()
    print("Usuário criado.")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "criar-usuario":
        criar_usuario("--admin" in sys.argv)
    else:
        print(__doc__)
