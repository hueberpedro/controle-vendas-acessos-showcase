"""Importa os NOMES dos condomínios (uma aba = um condomínio) da planilha REGISTRO DE TAGS.

Uso:
    python tools/importar_planilha.py "REGISTRO DE TAGS 2026.xlsx"            # só mostra o que faria
    python tools/importar_planilha.py "REGISTRO DE TAGS 2026.xlsx" --executar # grava

Endereço, telefone e zelador não existem na planilha: complete depois em Cadastros → Condomínios.
As tags da planilha NÃO são importadas automaticamente porque a planilha não diz se a tag veicular é
Control iD ou Nice e muitas linhas não têm pessoa/data — melhor conferir antes de migrar.
"""
import re
import sys
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402


def main(arq: str, executar: bool) -> None:
    wb = openpyxl.load_workbook(arq, read_only=True, data_only=True)
    nomes = [ws.title.strip() for ws in wb.worksheets if not re.fullmatch(r"Planilha\d+", ws.title.strip())]
    conn = db.connect()
    db.init_db(conn)
    novos = 0
    for nome in nomes:
        existe = conn.execute("SELECT 1 FROM condominios WHERE nome=?", (nome,)).fetchone()
        print(("já existe  " if existe else "importar   ") + nome)
        if existe or not executar:
            continue
        now = db.agora()
        cur = conn.execute("INSERT INTO condominios(nome, criado_em, atualizado_em) VALUES (?,?,?)", (nome, now, now))
        db.registrar_log(conn, None, "importar", "condominio", cur.lastrowid, {"nome": nome, "origem": Path(arq).name})
        novos += 1
    conn.commit()
    print(f"\n{novos} condomínio(s) gravado(s)." if executar else "\n(simulação — use --executar para gravar)")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1], "--executar" in sys.argv)
