"""Evidências (fotos, atestados, laudos) guardadas no banco: decisão D4, de 30/11/2026.

Um arquivo fica em `evidencias` ligado a uma entidade (nome da tabela + id), com o tipo detectado
pelo CONTEÚDO (o que o cliente declara não vale), o tamanho (teto de 5 MB) e o SHA-256, que prova
que o arquivo não mudou. A tabela é append-only no banco: um arquivo errado se corrige anexando o
certo. O mesmo arquivo anexado de novo à mesma entidade devolve o registro que já existe.

Quem usa cuida da regra da entidade (existe? pode receber anexo?) e chama `anexar_em` na própria
transação, para a evidência e a auditoria entrarem juntas.
"""

import hashlib
import io
from typing import Optional

from . import eventos
from .conexao import _conn

LIMITE_BYTES = 5 * 1024 * 1024
# Arquivo pequeno pode virar uma imagem gigante na memória; 60 milhões cobre câmera de 50 MP.
LIMITE_PIXELS = 60_000_000

# Assinatura no começo do arquivo → tipo. É o conteúdo que decide.
_ASSINATURAS = (
    (b"%PDF-", "application/pdf"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)


class EvidenciaInvalida(ValueError):
    """Arquivo recusado; nada foi gravado."""


class EvidenciaVazia(EvidenciaInvalida):
    pass


class EvidenciaGrandeDemais(EvidenciaInvalida):
    pass


class TipoNaoAceito(EvidenciaInvalida):
    pass


def detectar_mime(conteudo: bytes) -> Optional[str]:
    """O tipo pelo conteúdo (PDF, JPEG ou PNG); `None` para qualquer outra coisa."""
    for assinatura, mime in _ASSINATURAS:
        if conteudo.startswith(assinatura):
            return mime
    return None


def validar(conteudo: bytes) -> str:
    """Recusa vazio, acima do teto ou tipo fora da lista. Devolve o tipo detectado."""
    if not conteudo:
        raise EvidenciaVazia("O arquivo está vazio.")
    if len(conteudo) > LIMITE_BYTES:
        raise EvidenciaGrandeDemais("O arquivo passa do limite de 5 MB.")
    mime = detectar_mime(conteudo)
    if mime is None:
        raise TipoNaoAceito("Tipo de arquivo não aceito: envie PDF, JPEG ou PNG.")
    return mime


def validar_foto(conteudo: bytes) -> str:
    """Recusa o que não é uma imagem JPEG ou PNG inteira. Devolve o tipo detectado.

    Abre a imagem de verdade: um arquivo só com o começo certo passaria pela assinatura e
    derrubaria a ficha do animal na hora de exibir.
    """
    from PIL import Image

    mime = detectar_mime(conteudo)
    if mime not in ("image/jpeg", "image/png"):
        raise TipoNaoAceito("O arquivo não é uma foto JPEG ou PNG.")
    try:
        img = Image.open(io.BytesIO(conteudo), formats=("JPEG", "PNG"))
        inteira = img.width * img.height <= LIMITE_PIXELS
        if inteira and mime == "image/jpeg":
            img.draft("RGB", (1000, 1000))      # decodifica reduzida: pouca memória
            img.load()
        elif inteira:
            img.verify()                        # PNG tem soma de verificação própria
    except Exception as exc:
        raise TipoNaoAceito("A foto está corrompida ou incompleta. Tire outra.") from exc
    if not inteira:
        raise TipoNaoAceito("A foto tem resolução grande demais (limite de 60 megapixels).")
    return mime


def _nome(nome_arquivo: Optional[str]) -> Optional[str]:
    """Só o nome, sem caminho, com tamanho limitado: vai para o cabeçalho do download."""
    if not nome_arquivo:
        return None
    nome = str(nome_arquivo).replace("\\", "/").rsplit("/", 1)[-1].strip()
    nome = "".join(c for c in nome if c.isprintable() and c not in '"\r\n')
    return nome[:120] or None


def anexar_em(con, entidade: str, entidade_id: str, tipo: str, conteudo: bytes,
              nome_arquivo: Optional[str], usuario: str, *, acao: str) -> dict:
    """Grava a evidência e a auditoria na conexão do chamador. Devolve os metadados e
    `ja_existia` (o mesmo arquivo já estava ligado a esta entidade, e nada novo foi gravado)."""
    mime = validar(conteudo)
    sha256 = hashlib.sha256(conteudo).hexdigest()
    existente = con.execute(
        "SELECT id, mime, tamanho_bytes FROM evidencias WHERE entidade=? AND entidade_id=? AND sha256=?",
        (entidade, str(entidade_id), sha256)).fetchone()
    if existente is not None:
        return {"id": int(existente["id"]), "sha256": sha256, "mime": existente["mime"],
                "tamanho_bytes": int(existente["tamanho_bytes"]), "ja_existia": True}

    nome = _nome(nome_arquivo)
    row = con.execute(
        """INSERT INTO evidencias
           (entidade, entidade_id, tipo, mime, nome_arquivo, tamanho_bytes, sha256, conteudo, enviado_por)
           VALUES (?,?,?,?,?,?,?,?,?) RETURNING id""",
        (entidade, str(entidade_id), tipo, mime, nome, len(conteudo), sha256, conteudo,
         usuario or None)).fetchone()
    evidencia_id = int(row["id"])
    eventos.auditar_em(
        con, acao, usuario=usuario, entidade=entidade, entidade_id=str(entidade_id),
        registro_posterior={"evidencia_id": evidencia_id, "tipo": tipo, "mime": mime,
                            "tamanho_bytes": len(conteudo), "sha256": sha256, "nome_arquivo": nome})
    return {"id": evidencia_id, "sha256": sha256, "mime": mime, "tamanho_bytes": len(conteudo),
            "ja_existia": False}


def listar(entidade: str, entidade_id: str, tipo: Optional[str] = None) -> list[dict]:
    """Os metadados (sem os bytes), do mais recente ao mais antigo."""
    sql = ("SELECT id, tipo, mime, nome_arquivo, tamanho_bytes, sha256, enviado_por, enviado_em "
           "FROM evidencias WHERE entidade=? AND entidade_id=?")
    args = [entidade, str(entidade_id)]
    if tipo:
        sql += " AND tipo=?"
        args.append(tipo)
    sql += " ORDER BY id DESC"
    with _conn() as con:
        rows = con.execute(sql, tuple(args)).fetchall()
    return [{**dict(r), "id": int(r["id"]), "tamanho_bytes": int(r["tamanho_bytes"]),
             "enviado_em": str(r["enviado_em"]) if r["enviado_em"] is not None else None}
            for r in rows]


def conteudo(evidencia_id: int, entidade: str, entidade_id: str) -> Optional[dict]:
    """Os bytes e o tipo, SÓ se a evidência pertence a esta entidade; senão `None`."""
    with _conn() as con:
        r = con.execute(
            "SELECT conteudo, mime, nome_arquivo FROM evidencias WHERE id=? AND entidade=? AND entidade_id=?",
            (int(evidencia_id), entidade, str(entidade_id))).fetchone()
    if r is None:
        return None
    # No Postgres o bytea volta como memoryview; no SQLite, como bytes.
    return {"conteudo": bytes(r["conteudo"]), "mime": r["mime"], "nome_arquivo": r["nome_arquivo"]}
