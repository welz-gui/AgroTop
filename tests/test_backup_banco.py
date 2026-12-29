"""Endereço usado pelo backup: pooler do Supabase em modo sessão e acesso do contêiner ao PC."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))

from backup_banco import ajustar_url  # noqa: E402


class AjustarUrl(unittest.TestCase):
    def test_pooler_de_transacao_vira_sessao_sem_mexer_na_senha(self):
        url = "postgresql://postgres.ref:se%40nha:6543@aws-0-sa-east-1.pooler.supabase.com:6543/postgres"
        self.assertEqual(
            ajustar_url(url),
            "postgresql://postgres.ref:se%40nha:6543@aws-0-sa-east-1.pooler.supabase.com:5432/postgres")

    def test_banco_local_e_alcancado_de_dentro_do_conteiner(self):
        url = "postgresql://u:s@127.0.0.1:55432/fonte"
        self.assertEqual(ajustar_url(url), url)
        self.assertEqual(ajustar_url(url, dentro_do_docker=True),
                         "postgresql://u:s@host.docker.internal:55432/fonte")


if __name__ == "__main__":
    unittest.main()
