"""Backup e restauração.

Uso:
    python backup.py                      # cria um backup agora
    python backup.py listar               # lista backups
    python backup.py verificar ARQUIVO    # confere a integridade de um backup
    python backup.py restaurar ARQUIVO    # restaura (faz um backup de segurança antes)

Cada backup é um .zip com:  controle.db (cópia consistente via API de backup do
SQLite), pasta comprovantes/ e manifest.json com SHA-256 de cada arquivo.
Dica: aponte APP_BACKUP_DIR para uma pasta sincronizada (Google Drive, OneDrive)
ou um HD externo para ter a cópia fora do computador.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

import db

MANTER = 60  # quantidade de backups mantidos


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def fazer_backup(prefixo: str = "backup") -> Path:
    db.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    nome = f"{prefixo}_{datetime.now(db.TZ).strftime('%Y%m%d_%H%M%S')}.zip"
    destino = db.BACKUP_DIR / nome
    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp) / "controle.db"
        origem = sqlite3.connect(db.DB_PATH)
        dest = sqlite3.connect(copia)
        with dest:
            origem.backup(dest)  # cópia consistente mesmo com o sistema em uso
        dest.close()
        origem.close()
        ok = sqlite3.connect(copia).execute("PRAGMA integrity_check").fetchone()[0]
        if ok != "ok":
            raise RuntimeError(f"Banco com problema de integridade: {ok}")
        manifest = {"criado_em": db.agora(), "arquivos": {"controle.db": _sha(copia)}}
        tmp_zip = destino.with_suffix(".tmp")
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copia, "controle.db")
            if db.UPLOAD_DIR.exists():
                for f in sorted(db.UPLOAD_DIR.iterdir()):
                    if f.is_file():
                        z.write(f, f"comprovantes/{f.name}")
                        manifest["arquivos"][f"comprovantes/{f.name}"] = _sha(f)
            z.writestr("manifest.json", json.dumps(manifest, indent=2))
        tmp_zip.rename(destino)
    _limpar_antigos()
    return destino


def _limpar_antigos() -> None:
    antigos = sorted(db.BACKUP_DIR.glob("backup_*.zip"))
    for f in antigos[:-MANTER]:
        f.unlink()


def listar() -> list[Path]:
    return sorted(db.BACKUP_DIR.glob("*.zip"), reverse=True) if db.BACKUP_DIR.exists() else []


def ultimo_backup_em() -> datetime | None:
    arqs = [f for f in listar() if f.name.startswith("backup_")]
    if not arqs:
        return None
    return datetime.fromtimestamp(arqs[0].stat().st_mtime, db.TZ)


def verificar(arquivo: Path) -> list[str]:
    """Retorna lista de problemas (vazia = backup íntegro)."""
    problemas = []
    with zipfile.ZipFile(arquivo) as z:
        manifest = json.loads(z.read("manifest.json"))
        for nome, sha in manifest["arquivos"].items():
            h = hashlib.sha256(z.read(nome)).hexdigest()
            if h != sha:
                problemas.append(f"{nome}: hash diferente")
        with tempfile.TemporaryDirectory() as tmp:
            z.extract("controle.db", tmp)
            r = sqlite3.connect(Path(tmp) / "controle.db").execute("PRAGMA integrity_check").fetchone()[0]
            if r != "ok":
                problemas.append(f"controle.db: {r}")
    return problemas


def _conferir_db_solto(arquivo: Path) -> None:
    try:
        c = sqlite3.connect(f"file:{arquivo}?mode=ro", uri=True)
        ok = c.execute("PRAGMA integrity_check").fetchone()[0]
        tem = c.execute("SELECT 1 FROM sqlite_master WHERE name IN ('vendas','usuarios') LIMIT 1").fetchone()
        c.close()
    except sqlite3.DatabaseError as e:
        raise RuntimeError(f"Arquivo .db inválido: {e}")
    if ok != "ok" or not tem:
        raise RuntimeError("Este .db não é um banco do Controle de Vendas de Acessos (ou está com problema).")


def restaurar(arquivo: Path) -> dict:
    """Restaura o banco e os comprovantes de um backup.

    Funciona com o sistema em uso (também pelo navegador): o conteúdo é copiado para dentro do
    banco atual pela API de backup do SQLite, sem apagar arquivos. Antes, cria um backup de
    segurança ("antes_de_restaurar_...") do estado atual, para que dê para desfazer.
    Comprovantes que existem hoje e não estão no backup são mantidos (nunca apaga anexos).
    """
    solto = arquivo.suffix.lower() == ".db"  # controle.db copiado direto da pasta data/ (sem comprovantes)
    if solto:
        _conferir_db_solto(arquivo)
    else:
        problemas = verificar(arquivo)
        if problemas:
            raise RuntimeError("Backup corrompido: " + "; ".join(problemas))
    seguranca = fazer_backup("antes_de_restaurar") if db.DB_PATH.exists() else None
    with tempfile.TemporaryDirectory() as tmp:
        if solto:
            shutil.copy2(arquivo, Path(tmp) / "controle.db")
        else:
            with zipfile.ZipFile(arquivo) as z:
                z.extractall(tmp)
        origem = sqlite3.connect(Path(tmp) / "controle.db")
        db.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        destino = sqlite3.connect(db.DB_PATH, timeout=60)
        try:
            origem.backup(destino)
            if destino.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Banco restaurado com problema de integridade")
        finally:
            destino.close()
            origem.close()
        db.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        qtd = 0
        pasta = Path(tmp) / "comprovantes"
        if pasta.exists():
            for f in pasta.iterdir():
                shutil.copy2(f, db.UPLOAD_DIR / f.name)
                qtd += 1
    return {"backup": arquivo.name, "seguranca": seguranca.name if seguranca else None, "comprovantes": qtd}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "agora"
    if cmd == "listar":
        for f in listar():
            print(f.name, f"{f.stat().st_size/1024:.0f} KB")
    elif cmd == "verificar" and len(sys.argv) > 2:
        p = verificar(Path(sys.argv[2]))
        print("OK - backup íntegro" if not p else "PROBLEMAS: " + "; ".join(p))
    elif cmd == "restaurar" and len(sys.argv) > 2:
        r = restaurar(Path(sys.argv[2]))
        print(f"Restaurado. Backup de segurança do estado anterior: {r['seguranca'] or '(não havia banco)'}. Reinicie o sistema.")
    else:
        print("Backup criado:", fazer_backup())
