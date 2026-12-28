"""Hashing e verificação de senha (PBKDF2-SHA256 + salt).

Aceita o formato legado SHA-256 para permitir a migração no login.
Sem SQL e sem Streamlit.
"""

import hashlib
import threading
import time
from collections import defaultdict

# Custo do PBKDF2. Aumentar é seguro (hashes antigos guardam o próprio número de
# iterações no formato e continuam verificáveis); diminuir enfraquece as senhas.
_PBKDF2_ITERATIONS = 260_000


def _hash(pwd: str) -> str:
    """Gera hash de senha com PBKDF2-SHA256 + salt aleatório.
    Formato: pbkdf2_sha256$<iteracoes>$<salt_hex>$<hash_hex>."""
    import secrets
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt, _PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def marca_da_senha(stored: str) -> str:
    """Identifica a senha atual sem expor o hash: muda sempre que a senha é redefinida."""
    return hashlib.sha256((stored or "").encode()).hexdigest()[:16]


def ip_do_cliente(encaminhado: str, reserva: str) -> str:
    """IP de quem chamou, a partir do `X-Forwarded-For`. Só o último item vale: é o que o Cloud Run
    acrescenta; os da esquerda vêm de quem chamou e podem ser inventados para fugir do limite."""
    return (encaminhado or "").split(",")[-1].strip() or reserva


class LimiteDeTentativas:
    """Bloqueia a chave (IP) depois de `maximo` logins errados dentro da janela.

    ponytail: contagem na memória de cada instância (até 4 no Cloud Run) e zerada no deploy; levar
    para o banco se aparecer ataque de verdade.
    """

    def __init__(self, maximo: int, janela_s: int) -> None:
        self._maximo, self._janela = maximo, janela_s
        self._falhas: dict[str, list[float]] = defaultdict(list)
        self._trava = threading.Lock()

    def bloqueado(self, chave: str) -> bool:
        with self._trava:
            corte = time.monotonic() - self._janela
            for k in [k for k, v in self._falhas.items() if v[-1] <= corte]:
                del self._falhas[k]
            return sum(t > corte for t in self._falhas.get(chave, ())) >= self._maximo

    def falhou(self, chave: str) -> None:
        with self._trava:
            self._falhas[chave].append(time.monotonic())


# Aqui, e não em `app.py`: o Streamlit reexecuta aquele arquivo a cada clique e zeraria a contagem.
LOGIN_WEB = LimiteDeTentativas(maximo=5, janela_s=300)


def _is_legacy_hash(stored: str) -> bool:
    """True se o hash está no formato antigo (SHA-256 sem salt)."""
    return not (stored or "").startswith("pbkdf2_sha256$")


def _verify_password(pwd: str, stored: str) -> bool:
    """Verifica a senha contra o hash armazenado (PBKDF2 novo ou SHA-256 legado)."""
    import hmac
    if not stored:
        return False
    if stored.startswith("pbkdf2_sha256$"):
        try:
            _, iters, salt_hex, dk_hex = stored.split("$")
            dk = hashlib.pbkdf2_hmac("sha256", pwd.encode(),
                                     bytes.fromhex(salt_hex), int(iters))
            return hmac.compare_digest(dk.hex(), dk_hex)
        except (ValueError, TypeError):
            return False
    # Legado: SHA-256 sem salt
    return False
