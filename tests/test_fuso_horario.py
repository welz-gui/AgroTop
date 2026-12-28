"""O "hoje" do servidor é o de Brasília, e carimbo em UTC aparece na hora local.

O Cloud Run roda em UTC: das 21h à meia-noite `date.today()` já era amanhã, e a carência
que terminava no dia seguinte deixava de bloquear a venda para abate.
"""
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import app

RAIZ = Path(__file__).resolve().parent.parent


class TestFusoDaImagem(unittest.TestCase):
    def test_imagens_rodam_em_brasilia_e_o_build_confere(self):
        for nome in ("Dockerfile", "Dockerfile.api"):
            final = (RAIZ / nome).read_text(encoding="utf-8").split("AS runner")[1]
            with self.subTest(nome):
                self.assertRegex(final, r"ENV TZ=America/Sao_Paulo\nRUN python -c .*utcoffset")


class TestIsoLocal(unittest.TestCase):
    @unittest.skipUnless(hasattr(time, "tzset"), "trocar o fuso do processo só existe em POSIX")
    def test_cancelamento_as_21h30_continua_no_mesmo_dia(self):
        try:
            with patch.dict(os.environ, {"TZ": "America/Sao_Paulo"}):
                time.tzset()
                local = app._iso_local("2026-12-28T00:30:00+00:00")
        finally:
            time.tzset()
        self.assertEqual(local[:16], "2026-12-27T21:30")
        self.assertEqual(app._data_br(local), "27/12/2026")

    def test_data_simples_e_vazio_nao_mudam(self):
        for valor in ("2026-12-28", "2026-12-28T00:30:00", "texto"):
            self.assertEqual(app._iso_local(valor), valor)
        self.assertEqual(app._iso_local(None), "")


if __name__ == "__main__":
    unittest.main()
