#!/usr/bin/env python
"""Testa se um backup do AgroTop restaura — o outro lado de tools/backup_banco.py.

**Um backup que nunca foi restaurado não é backup.** O arquivo é restaurado num
Postgres descartável (contêiner sem porta publicada, apagado ao final) e as
contagens por tabela são mostradas. Nenhum banco real é tocado.

USO
    python tools/restaurar_banco.py backups/agrotop_AAAAMMDD_HHMMSS_pg17.dump

Para recuperar de verdade, ver o topo de tools/backup_banco.py.
"""

import argparse
import os
import re
import subprocess
import sys
import time
import uuid

SQL_CONTAGEM = """
SELECT tablename,
       (xpath('/row/n/text()', query_to_xml(
           format('SELECT count(*) AS n FROM public.%I', tablename),
           false, true, '')))[1]::text::bigint
  FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename
"""


def docker(*args: str, ambiente: dict | None = None) -> str:
    try:
        r = subprocess.run(["docker", *args], env={**os.environ, **(ambiente or {})},
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise RuntimeError("Docker não encontrado. Instale e abra o Docker Desktop.") from None
    if r.returncode != 0:
        raise RuntimeError(f"docker {args[0]} falhou:\n{r.stderr.strip()[-1500:]}")
    return r.stdout


def restaurar(arquivo: str, imagem: str) -> dict[str, int]:
    """Restaura `arquivo` num Postgres descartável e devolve a contagem por tabela."""
    pasta, nome = os.path.split(os.path.abspath(arquivo))
    conteiner = f"agrotop-conferencia-{uuid.uuid4().hex[:8]}"
    # `trust` sem porta publicada: só se entra por `docker exec`.
    docker("run", "-d", "--rm", "--name", conteiner, "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
           "-v", f"{pasta}:/backup:ro", imagem)
    try:
        psql = ("exec", conteiner, "psql", "-h", "127.0.0.1", "-U", "postgres",
                "-v", "ON_ERROR_STOP=1", "-Atq")
        for _ in range(60):
            try:  # por TCP: o servidor temporário da inicialização só atende no socket
                docker("exec", conteiner, "pg_isready", "-h", "127.0.0.1", "-U", "postgres")
                break
            except RuntimeError:
                time.sleep(1)
        else:
            raise RuntimeError("o Postgres descartável não subiu em 60 s")
        docker(*psql, "-c", "CREATE DATABASE conferencia")
        # As políticas de RLS citam papéis que só o Supabase tem; e o backup recria o `public`.
        docker(*psql, "-d", "conferencia", "-c",
               "CREATE ROLE anon; CREATE ROLE authenticated; CREATE ROLE service_role; "
               "DROP SCHEMA public CASCADE")
        docker("exec", conteiner, "pg_restore", "-h", "127.0.0.1", "-U", "postgres",
               "-d", "conferencia", "--no-owner", "--no-privileges", "--exit-on-error",
               f"/backup/{nome}")
        saida = docker(*psql, "-d", "conferencia", "-c", SQL_CONTAGEM)
        return {t: int(n) for t, n in (l.split("|") for l in saida.split())}
    finally:
        docker("rm", "-f", "-v", conteiner)


def conferir(arquivo: str) -> int:
    versao = re.search(r"_pg(\d+)\.dump", os.path.basename(arquivo))
    if not os.path.isfile(arquivo) or not versao:
        raise RuntimeError(f"{arquivo} não é um backup .dump deste script. "
                           "(Os .zip antigos são do formato anterior, ver o histórico do git.)")
    from backup_banco import imagem_pg
    contagem = restaurar(arquivo, imagem_pg(int(versao.group(1))))
    for tabela, n in contagem.items():
        print(f"  {tabela:28} {n:>7}")
    print(f"[ok] restaurado: {sum(contagem.values())} registros em {len(contagem)} tabelas")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("arquivo", help="backup .dump a testar")
    args = ap.parse_args()
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        return conferir(args.arquivo)
    except RuntimeError as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
