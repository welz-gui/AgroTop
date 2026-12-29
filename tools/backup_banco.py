#!/usr/bin/env python
"""Backup do banco do AgroTop para uma pasta local, já testado por restauração.

POR QUE EXISTE
    O plano free do Supabase não faz backup. Sem uma cópia local, um erro de
    migration ou uma exclusão acidental não têm volta. Ver ROADMAP.md R26.

O QUE FAZ
    1. `pg_dump` do schema `public` (estrutura e dados, fotos e PDFs incluídos).
    2. Restaura o arquivo num Postgres descartável e compara a contagem de cada
       tabela com a do banco, tirada no mesmo instante (snapshot). Só então o
       arquivo ganha o nome final `agrotop_AAAAMMDD_HHMMSS_pgNN.dump`.
    Nada é escrito no banco de origem.

PRECISA DE
    Docker Desktop aberto (na primeira vez baixa a imagem oficial `postgres`) e
    da `DATABASE_URL` que o app já usa (variável de ambiente ou
    `.streamlit/secrets.toml`).

USO
    python tools/backup_banco.py                  # backup + teste + rotação (30)
    python tools/backup_banco.py --destino E:/backups_agrotop --manter 90
    python tools/backup_banco.py --verificar backups/agrotop_..._pg17.dump

RECUPERAR DE VERDADE (num projeto novo e vazio, nunca por cima do atual)
    pg_restore --no-owner -d "<URL do projeto novo>" <arquivo.dump>
    O aviso de que o schema "public" já existe é esperado. Este passo ainda não
    foi exercitado contra um Supabase real.

⚠️ O arquivo contém TODOS os dados, inclusive os hashes de senha. Nunca o
   versione, e guarde uma cópia fora desta máquina.
"""

import argparse
import os
import re
import sys
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, RAIZ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from restaurar_banco import SQL_CONTAGEM, docker, restaurar  # noqa: E402

DESTINO_PADRAO = os.path.join(RAIZ, "backups")


def ajustar_url(url: str, dentro_do_docker: bool = False) -> str:
    """Modo sessão no pooler do Supabase e, no contêiner, o caminho até este PC."""
    partes = urlsplit(url)
    credenciais, arroba, endereco = partes.netloc.rpartition("@")
    if endereco.endswith(".pooler.supabase.com:6543"):
        endereco = endereco[:-4] + "5432"  # 6543 (transação) não serve ao pg_dump
    if dentro_do_docker:
        endereco = re.sub(r"^(localhost|127\.0\.0\.1)(?=:|$)", "host.docker.internal", endereco)
    return urlunsplit(partes._replace(netloc=credenciais + arroba + endereco))


def fazer_backup(url: str, destino: str, manter: int) -> int:
    import psycopg2

    destino = os.path.abspath(destino)
    os.makedirs(destino, exist_ok=True)

    con = psycopg2.connect(ajustar_url(url))
    try:
        con.set_session(isolation_level="REPEATABLE READ", readonly=True)
        cur = con.cursor()
        cur.execute("SHOW server_version_num")
        versao = int(cur.fetchone()[0]) // 10000
        # A contagem e o pg_dump leem o mesmo instante, mesmo com o sistema em uso.
        cur.execute("SELECT pg_export_snapshot()")
        instante = cur.fetchone()[0]
        cur.execute(SQL_CONTAGEM)
        esperado = dict(cur.fetchall())
        if not esperado:
            raise RuntimeError("nenhuma tabela encontrada — banco vazio ou errado?")

        nome = f"agrotop_{datetime.now():%Y%m%d_%H%M%S}_pg{versao}.dump"
        parcial = os.path.join(destino, nome + ".parcial")
        ambiente = {"URL_BANCO": ajustar_url(url, dentro_do_docker=True)}
        if ".supabase." in (urlsplit(url).hostname or ""):
            ambiente["PGSSLMODE"] = "require"

        print(f"[1/2] copiando o banco (Postgres {versao})")
        # A URL vai por variável de ambiente: a senha não aparece na linha de comando.
        docker("run", "--rm", "--add-host=host.docker.internal:host-gateway",
               *[x for chave in ambiente for x in ("-e", chave)],
               "-v", f"{destino}:/backup", imagem_pg(versao), "sh", "-c",
               'exec pg_dump "$URL_BANCO" --format=custom --schema=public '
               '--snapshot="$1" --file="/backup/$2"', "sh", instante, nome + ".parcial",
               ambiente=ambiente)
    finally:
        con.close()

    print("[2/2] testando a restauração num Postgres descartável")
    obtido = restaurar(parcial, imagem_pg(versao))
    divergencias = [f"{t}: banco {esperado.get(t)} × restaurado {obtido.get(t)}"
                    for t in sorted(set(esperado) | set(obtido))
                    if esperado.get(t) != obtido.get(t)]
    if divergencias:
        print("FALHOU — o arquivo não reproduz o banco:", file=sys.stderr)
        for d in divergencias:
            print("  -", d, file=sys.stderr)
        print(f"Ficou em {parcial}; não conte com ele.", file=sys.stderr)
        return 1

    final = os.path.join(destino, nome)
    os.replace(parcial, final)
    print(f"\n[ok] {final} ({os.path.getsize(final) / 1024 / 1024:.1f} MB)")
    print(f"[ok] restaurado e conferido: {sum(obtido.values())} registros "
          f"em {len(obtido)} tabelas")
    _rotacionar(destino, manter)
    return 0


def imagem_pg(versao: int) -> str:
    return os.environ.get("AGROTOP_IMAGEM_PG") or f"postgres:{versao}"


def _rotacionar(destino: str, manter: int) -> None:
    if manter <= 0:
        return
    arquivos = sorted(f for f in os.listdir(destino)
                      if f.startswith("agrotop_") and f.endswith(".dump"))
    for f in arquivos[:-manter]:
        os.remove(os.path.join(destino, f))
        print(f"[ok] rotação: removido {f}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--destino", default=DESTINO_PADRAO,
                    help="pasta de destino (padrão: backups/)")
    ap.add_argument("--manter", type=int, default=30,
                    help="quantos backups manter; 0 desliga a rotação (padrão: 30)")
    ap.add_argument("--verificar", metavar="ARQUIVO",
                    help="só testar a restauração de um backup existente")
    args = ap.parse_args()

    try:
        if args.verificar:
            from restaurar_banco import conferir
            return conferir(args.verificar)
        from repositories.conexao import DATABASE_URL
        if not DATABASE_URL:
            print("ERRO: DATABASE_URL não configurada. (Sem Postgres, o banco é o "
                  "arquivo agrotop.db: basta copiá-lo.)", file=sys.stderr)
            return 1
        return fazer_backup(DATABASE_URL, args.destino, args.manter)
    except RuntimeError as e:
        print(f"ERRO: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
