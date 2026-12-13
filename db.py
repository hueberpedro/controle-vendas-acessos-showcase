"""Banco de dados SQLite do Controle de Vendas de Acessos (Empresa de Portaria (exemplo)).

Decisões de segurança dos dados:
- WAL + synchronous=FULL: gravações duráveis, mesmo com queda de energia.
- Log de auditoria é "append-only": triggers impedem UPDATE/DELETE na tabela `log`.
- Vendas nunca são apagadas (apenas canceladas, com motivo).
- Migrações de versão fazem uma cópia do banco ANTES de alterar qualquer coisa.
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _carregar_config() -> None:
    """Lê config.env (CHAVE=valor, uma por linha) sem sobrescrever variáveis já definidas no sistema."""
    arq = BASE / "config.env"
    if arq.exists():
        for linha in arq.read_text(encoding="utf-8").splitlines():
            linha = linha.strip()
            if linha and not linha.startswith("#") and "=" in linha:
                k, v = linha.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_carregar_config()
DATA_DIR = Path(os.environ.get("APP_DATA_DIR", BASE / "data"))
DB_PATH = DATA_DIR / "controle.db"
UPLOAD_DIR = DATA_DIR / "comprovantes"
BACKUP_DIR = Path(os.environ.get("APP_BACKUP_DIR", BASE / "backups"))
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("America/Sao_Paulo")
except Exception:  # Windows sem o pacote tzdata: usa UTC-3 fixo (Brasil não tem horário de verão)
    TZ = timezone(timedelta(hours=-3))

EMPRESA = "Empresa de Portaria (exemplo)"
TITULO = "Controle de Vendas de Acessos"
VERSAO_SCHEMA = 3

# Quatro tipos de acesso vendidos hoje. O valor de cada um é editável na tela.
TIPOS_PADRAO = [
    ("tag_veicular_controlid", "Tag veicular Control iD", 1),
    ("tag_veicular_nice", "Tag veicular Nice", 1),
    ("controle_nice", "Controle Nice", 0),
    ("tag_pedestre_nice", "Tag pedestre Nice", 0),
]

# Tag/controle levado ao condomínio. Fica "disponivel" até ser vendido.
TAGS_DDL = """CREATE TABLE {nome} (
    id INTEGER PRIMARY KEY,
    numero TEXT NOT NULL,
    tipo_id INTEGER NOT NULL REFERENCES tipos_acesso(id),
    condominio_id INTEGER NOT NULL REFERENCES condominios(id),
    data_levada TEXT NOT NULL,          -- data em que foi levada ao condomínio
    levado_por TEXT NOT NULL,           -- pessoa responsável por levar
    cadastrado_por INTEGER NOT NULL REFERENCES usuarios(id),
    status TEXT NOT NULL DEFAULT 'disponivel'
        CHECK (status IN ('disponivel','reservada','vendida')),
    observacao TEXT,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL,
    UNIQUE (numero, tipo_id)
)"""

_SCHEMA_TEMPLATE = """
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL,
    login TEXT NOT NULL UNIQUE COLLATE NOCASE,
    senha_hash TEXT NOT NULL,
    admin INTEGER NOT NULL DEFAULT 0,
    ativo INTEGER NOT NULL DEFAULT 1,
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS condominios (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE COLLATE NOCASE,
    cep TEXT, logradouro TEXT, numero TEXT, complemento TEXT,
    bairro TEXT, cidade TEXT, uf TEXT,
    telefone TEXT,
    zelador TEXT,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tipos_acesso (
    id INTEGER PRIMARY KEY,
    codigo TEXT NOT NULL UNIQUE,
    nome TEXT NOT NULL,
    exige_veiculo INTEGER NOT NULL DEFAULT 0,
    valor_centavos INTEGER NOT NULL DEFAULT 0
);

@@TAGS@@;

-- Pedido de acessos feito por um morador (antes da venda)
CREATE TABLE IF NOT EXISTS solicitacoes (
    id INTEGER PRIMARY KEY,
    condominio_id INTEGER NOT NULL REFERENCES condominios(id),
    apartamento TEXT NOT NULL,
    bloco TEXT,
    solicitante_nome TEXT NOT NULL,
    quantidade INTEGER NOT NULL CHECK (quantidade >= 1),
    motivo TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'aberta'
        CHECK (status IN ('aberta','em_atendimento','atendida','cancelada')),
    motivo_cancelamento TEXT,
    criado_por INTEGER NOT NULL REFERENCES usuarios(id),
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comprovantes (
    id INTEGER PRIMARY KEY,
    data_pagamento TEXT,
    forma_pagamento TEXT,
    comprovante_numero TEXT,
    comprovante_arquivo TEXT,
    comprovante_original TEXT,
    comprovante_sha256 TEXT,
    criado_por INTEGER NOT NULL REFERENCES usuarios(id),
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS venda_operacoes (
    id INTEGER PRIMARY KEY,
    solicitacao_id INTEGER REFERENCES solicitacoes(id),
    comprovante_id INTEGER REFERENCES comprovantes(id),
    operador_id INTEGER NOT NULL REFERENCES usuarios(id),
    criado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vendas (
    id INTEGER PRIMARY KEY,
    tag_id INTEGER NOT NULL REFERENCES tags(id),
    operacao_id INTEGER REFERENCES venda_operacoes(id),
    comprovante_id INTEGER REFERENCES comprovantes(id),
    valor_centavos INTEGER NOT NULL,    -- valor do tipo na hora da venda (foto do preço)
    status TEXT NOT NULL DEFAULT 'pendente'
        CHECK (status IN ('pendente','liberada','cancelada')),
    data_pagamento TEXT,
    forma_pagamento TEXT,
    comprovante_numero TEXT,            -- ex.: ID da transação Pix (E2E), autenticação
    comprovante_arquivo TEXT,           -- nome gravado em data/comprovantes
    comprovante_original TEXT,
    comprovante_sha256 TEXT,
    placa TEXT, modelo TEXT, cor TEXT,
    apartamento TEXT,                   -- unidade vinculada à venda
    bloco TEXT,
    solicitante_nome TEXT,              -- morador que pediu o acesso
    solicitacao_id INTEGER REFERENCES solicitacoes(id),
    operador_id INTEGER NOT NULL REFERENCES usuarios(id),
    liberada_por INTEGER REFERENCES usuarios(id),
    liberada_em TEXT,
    cancelada_por INTEGER REFERENCES usuarios(id),
    cancelada_em TEXT,
    motivo_cancelamento TEXT,
    observacao TEXT,
    criado_em TEXT NOT NULL,
    atualizado_em TEXT NOT NULL
);
-- Uma tag só pode ter UMA venda ativa. Comprovantes podem ser compartilhados.
CREATE UNIQUE INDEX IF NOT EXISTS ux_venda_tag_ativa
    ON vendas(tag_id) WHERE status <> 'cancelada';
CREATE INDEX IF NOT EXISTS ix_venda_solicitacao ON vendas(solicitacao_id);
CREATE INDEX IF NOT EXISTS ix_venda_operacao ON vendas(operacao_id);

-- Cache da consulta de placa (evita pagar duas vezes pela mesma placa)
CREATE TABLE IF NOT EXISTS placas_consulta (
    placa TEXT PRIMARY KEY,
    marca TEXT, modelo TEXT, cor TEXT, ano TEXT,
    consultado_em TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY,
    quando TEXT NOT NULL,
    usuario_id INTEGER,
    usuario TEXT,
    acao TEXT NOT NULL,
    entidade TEXT NOT NULL,
    entidade_id INTEGER,
    detalhes TEXT,
    ip TEXT
);
CREATE INDEX IF NOT EXISTS ix_log_quando ON log(quando);
CREATE INDEX IF NOT EXISTS ix_log_entidade ON log(entidade, entidade_id);

CREATE TRIGGER IF NOT EXISTS log_sem_update BEFORE UPDATE ON log
BEGIN SELECT RAISE(ABORT, 'log é somente leitura'); END;
CREATE TRIGGER IF NOT EXISTS log_sem_delete BEFORE DELETE ON log
BEGIN SELECT RAISE(ABORT, 'log é somente leitura'); END;
"""
SCHEMA = _SCHEMA_TEMPLATE.replace("@@TAGS@@", TAGS_DDL.format(nome="IF NOT EXISTS tags"))


def agora() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute("PRAGMA busy_timeout = 30000")  # várias estações: espera a vez de gravar em vez de dar erro
    return conn


def _migrar_v1_para_v2(conn: sqlite3.Connection) -> None:
    """v1 → v2: tag deixa de ter morador/unidade (passa a ter "levado por");
    venda ganha apartamento, bloco, solicitante e vínculo com solicitação."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    copia = BACKUP_DIR / f"antes_migracao_v2_{datetime.now(TZ).strftime('%Y%m%d_%H%M%S')}.db"
    conn.commit()
    dest = sqlite3.connect(copia)
    conn.backup(dest)  # cópia de segurança ANTES de mexer em qualquer coisa
    dest.close()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.executescript(
        "BEGIN;\n"
        """
        ALTER TABLE vendas ADD COLUMN apartamento TEXT;
        ALTER TABLE vendas ADD COLUMN bloco TEXT;
        ALTER TABLE vendas ADD COLUMN solicitante_nome TEXT;
        ALTER TABLE vendas ADD COLUMN solicitacao_id INTEGER REFERENCES solicitacoes(id);
        -- vendas antigas herdam a unidade e o nome que estavam na tag
        UPDATE vendas SET
            apartamento = (SELECT NULLIF(TRIM(unidade), '') FROM tags WHERE tags.id = vendas.tag_id),
            solicitante_nome = (SELECT NULLIF(TRIM(nome_pessoa), '') FROM tags WHERE tags.id = vendas.tag_id);
        """
        + TAGS_DDL.format(nome="tags_novo") + ";\n"
        """
        INSERT INTO tags_novo(id,numero,tipo_id,condominio_id,data_levada,levado_por,cadastrado_por,status,observacao,criado_em,atualizado_em)
        SELECT id,numero,tipo_id,condominio_id,data_levada,nome_pessoa,cadastrado_por,status,
               CASE WHEN unidade IS NOT NULL AND TRIM(unidade) <> ''
                    THEN CASE WHEN observacao IS NOT NULL AND TRIM(observacao) <> '' THEN observacao || ' | ' ELSE '' END
                         || 'Unidade (antes da migração): ' || unidade
                    ELSE observacao END,
               criado_em, atualizado_em
        FROM tags;
        DROP TABLE tags;
        ALTER TABLE tags_novo RENAME TO tags;
        COMMIT;
        """
    )
    problemas = conn.execute("PRAGMA foreign_key_check").fetchall()
    conn.execute("PRAGMA foreign_keys = ON")
    if problemas:
        raise RuntimeError(f"Migração deixou {len(problemas)} vínculo(s) inconsistente(s); backup em {copia}")
    registrar_log(conn, None, "migrar", "sistema", None, {"de": 1, "para": 2, "copia_de_seguranca": copia.name})
    conn.commit()


def _migrar_v2_para_v3(conn: sqlite3.Connection) -> None:
    """v2 → v3: agrupa itens por operação e permite reutilizar comprovantes."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    copia = BACKUP_DIR / f"antes_migracao_v3_{datetime.now(TZ).strftime('%Y%m%d_%H%M%S')}.db"
    conn.commit()
    dest = sqlite3.connect(copia)
    conn.backup(dest)
    dest.close()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN")
        conn.execute(
            "CREATE TABLE comprovantes ("
            "id INTEGER PRIMARY KEY, data_pagamento TEXT, forma_pagamento TEXT, comprovante_numero TEXT, "
            "comprovante_arquivo TEXT, comprovante_original TEXT, comprovante_sha256 TEXT, "
            "criado_por INTEGER NOT NULL REFERENCES usuarios(id), criado_em TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE TABLE venda_operacoes ("
            "id INTEGER PRIMARY KEY, solicitacao_id INTEGER REFERENCES solicitacoes(id), "
            "comprovante_id INTEGER REFERENCES comprovantes(id), "
            "operador_id INTEGER NOT NULL REFERENCES usuarios(id), criado_em TEXT NOT NULL)"
        )
        conn.execute("ALTER TABLE vendas ADD COLUMN operacao_id INTEGER REFERENCES venda_operacoes(id)")
        conn.execute("ALTER TABLE vendas ADD COLUMN comprovante_id INTEGER REFERENCES comprovantes(id)")
        conn.execute(
            "INSERT INTO comprovantes(id,data_pagamento,forma_pagamento,comprovante_numero,comprovante_arquivo,"
            "comprovante_original,comprovante_sha256,criado_por,criado_em) "
            "SELECT id,data_pagamento,forma_pagamento,comprovante_numero,comprovante_arquivo,comprovante_original,"
            "comprovante_sha256,operador_id,criado_em FROM vendas "
            "WHERE comprovante_numero IS NOT NULL OR comprovante_arquivo IS NOT NULL OR comprovante_sha256 IS NOT NULL"
        )
        conn.execute(
            "INSERT INTO venda_operacoes(id,solicitacao_id,comprovante_id,operador_id,criado_em) "
            "SELECT id,solicitacao_id,"
            "CASE WHEN comprovante_numero IS NOT NULL OR comprovante_arquivo IS NOT NULL OR comprovante_sha256 IS NOT NULL "
            "THEN id ELSE NULL END,operador_id,criado_em FROM vendas"
        )
        conn.execute(
            "UPDATE vendas SET operacao_id=id, comprovante_id=("
            "SELECT id FROM comprovantes WHERE comprovantes.id=vendas.id)"
        )
        conn.execute("DROP INDEX IF EXISTS ux_venda_comp_num")
        conn.execute("DROP INDEX IF EXISTS ux_venda_comp_sha")
        conn.execute("CREATE INDEX ix_venda_operacao ON vendas(operacao_id)")
        conn.commit()
        problemas = conn.execute("PRAGMA foreign_key_check").fetchall()
        if problemas:
            raise RuntimeError(f"Migração deixou {len(problemas)} vínculo(s) inconsistente(s); backup em {copia}")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    registrar_log(conn, None, "migrar", "sistema", None, {"de": 2, "para": 3, "copia_de_seguranca": copia.name})
    conn.commit()


def init_db(conn: sqlite3.Connection) -> None:
    versao = conn.execute("PRAGMA user_version").fetchone()[0]
    tem_tags = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tags'").fetchone()
    if tem_tags and versao < 2:
        _migrar_v1_para_v2(conn)
        versao = 2
    if tem_tags and versao < 3:
        _migrar_v2_para_v3(conn)
    conn.executescript(SCHEMA)
    for codigo, nome, exige in TIPOS_PADRAO:
        conn.execute(
            "INSERT OR IGNORE INTO tipos_acesso(codigo, nome, exige_veiculo) VALUES (?,?,?)",
            (codigo, nome, exige),
        )
    conn.execute(f"PRAGMA user_version = {VERSAO_SCHEMA}")
    conn.commit()


def registrar_log(conn, usuario, acao, entidade, entidade_id=None, detalhes=None, ip=None):
    """Grava no log dentro da MESMA transação da alteração (ou ambos ou nenhum)."""
    import json

    uid = usuario["id"] if usuario else None
    nome = usuario["login"] if usuario else None
    if detalhes is not None and not isinstance(detalhes, str):
        detalhes = json.dumps(detalhes, ensure_ascii=False, default=str)
    conn.execute(
        "INSERT INTO log(quando, usuario_id, usuario, acao, entidade, entidade_id, detalhes, ip)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (agora(), uid, nome, acao, entidade, entidade_id, detalhes, ip),
    )
