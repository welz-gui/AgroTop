"""Que propriedade a pessoa em curso pode ver (isolamento por fazenda).

Administrador vê todas. Operador vê só a `property_id` do seu cadastro. Operador sem vínculo vê tudo
enquanto há no máximo uma propriedade ativa e **nada** a partir da segunda: deixar de vincular não
pode virar acesso às duas fazendas.

Vale para a API (definido por requisição) e para o web (definido por execução). Sem ninguém definido
(testes, scripts, jobs) não há restrição.
"""

from contextvars import ContextVar, Token
from typing import Optional

from .conexao import _conn

NENHUMA = ""   # nenhum registro casa: ids de propriedade nunca são vazios

_usuario: ContextVar[Optional[dict]] = ContextVar("agrotop_escopo", default=None)


class ForaDoEscopo(ValueError):
    """Registro de outra propriedade. A mensagem não diz se ele existe."""

    def __init__(self) -> None:
        super().__init__("Registro não encontrado na sua propriedade.")


def definir(usuario: Optional[dict]) -> Token:
    """`usuario` precisa de `role` e `property_id`; None tira a restrição."""
    return _usuario.set(None if usuario is None else {
        "role": usuario.get("role"), "property_id": usuario.get("property_id")})


def restaurar(token: Token) -> None:
    _usuario.reset(token)


def propriedade() -> Optional[str]:
    """None: vê tudo. Um id: só essa propriedade. `NENHUMA`: não vê registro nenhum."""
    u = _usuario.get()
    if u is None or u["role"] == "admin":
        return None
    if u["property_id"]:
        return str(u["property_id"])
    if "sem_vinculo" not in u:   # uma consulta por requisição, só para operador sem vínculo
        with _conn() as con:
            n = con.execute("SELECT COUNT(*) FROM properties WHERE situacao='ativa'").fetchone()[0]
        u["sem_vinculo"] = None if n <= 1 else NENHUMA
    return u["sem_vinculo"]


def ve(property_id) -> bool:
    alvo = propriedade()
    return alvo is None or str(property_id or "") == alvo != NENHUMA


def sql(coluna: str) -> tuple[str, tuple]:
    """Trecho para juntar a um `WHERE`, com os seus parâmetros. `coluna` é sempre literal do código."""
    alvo = propriedade()
    return ("", ()) if alvo is None else (f" AND {coluna}=?", (alvo,))
