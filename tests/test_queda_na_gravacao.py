"""Queda entre gravar o registro e fechar a Idempotency-Key: o reenvio do app não duplica."""

import unittest
from datetime import date
from unittest import mock

import database as db
from backend_api import idempotency, main
from repositories.conexao import _conn, transacao_unica
from tests.test_backend_api import BackendApiTestCase


class TestQuedaNoMeioDaGravacao(BackendApiTestCase):
    def setUp(self):
        super().setUp()
        token = self._get_access_token()
        self.id = next(a["id"] for a in db.get_all_animals() if a["status"] == "ativo")
        self.headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": f"queda-{self._testMethodName}"}

    def _pesar(self):
        return self.client.post(
            f"/animais/{self.id}/pesagens", headers=self.headers,
            json={"peso": 411.5, "data": date.today().isoformat(), "notes": self._testMethodName})

    def _gravadas(self):
        with _conn() as con:
            return con.execute("SELECT COUNT(*) FROM weighings WHERE notes=?",
                               (self._testMethodName,)).fetchone()[0]

    def test_queda_antes_de_fechar_a_chave_nao_grava_e_o_reenvio_grava_uma_vez(self):
        with mock.patch.object(idempotency, "concluir", side_effect=RuntimeError("queda")):
            with self.assertRaises(RuntimeError):
                self._pesar()
        self.assertEqual(self._gravadas(), 0)
        self.assertEqual(self._pesar().status_code, 201)
        self.assertEqual(self._pesar().status_code, 201)
        self.assertEqual(self._gravadas(), 1)

    def test_reserva_retomada_por_outra_tentativa_anula_esta_escrita(self):
        original = main.add_weighing

        def perde_a_reserva(dados):
            r = original(dados)
            with _conn() as con:
                con.execute("DELETE FROM api_idempotency_keys WHERE idempotency_key=?",
                            (self.headers["Idempotency-Key"],))
            return r

        with mock.patch.object(main, "add_weighing", perde_a_reserva):
            res = self._pesar()
        self.assertEqual(res.status_code, 409, res.text)
        self.assertEqual(res.json()["detail"]["codigo"], "em_processamento")
        self.assertEqual(self._gravadas(), 0)

    def test_fora_da_transacao_unica_cada_conexao_volta_a_ser_independente(self):
        with self.assertRaises(ValueError):
            with transacao_unica():
                raise ValueError
        with _conn() as a, _conn() as b:
            self.assertIsNot(a, b)


if __name__ == "__main__":
    unittest.main()
