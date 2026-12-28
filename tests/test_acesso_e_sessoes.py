"""Papel do operador na API, sessões que caem com a senha e limite de tentativas de login."""

import unittest
from unittest.mock import patch

import database as db
from database import _conn
from services import seguranca
from tests.test_backend_api import BackendApiTestCase

SENHA = "SenhaForte123!"


class _Base(BackendApiTestCase):
    def setUp(self):
        super().setUp()
        seguranca.LOGIN_WEB._falhas.clear()
        db.add_user("peao", SENHA, "Peão", "operator")
        self.uid = next(u["id"] for u in db.get_all_users() if u["username"] == "peao")

    def _login(self, usuario="peao", senha=SENHA, **cabecalhos):
        return self.client.post("/auth/login", json={"username": usuario, "password": senha}, headers=cabecalhos)

    def _headers(self, usuario="peao"):
        return {"Authorization": f"Bearer {self._login(usuario).json()['access_token']}"}


class TestPapelDoOperador(_Base):
    SO_ADMIN = [
        ("GET", "/dashboard/resumo"), ("GET", "/alertas"), ("GET", "/recomendacoes"),
        ("GET", "/relatorios/inventario"), ("GET", "/relatorios/pesagens"),
        ("POST", "/lotes"), ("POST", "/lotes/L1/perimetro"),
        ("POST", "/animais/BR0001/pesagens/1/cancelar"), ("POST", "/animais/BR0001/pesagens/1/corrigir"),
        ("POST", "/animais/BR0001/movimentacoes/1/cancelar"), ("POST", "/animais/BR0001/movimentacoes/1/corrigir"),
        ("POST", "/animais/BR0001/medicamentos/1/cancelar"), ("POST", "/animais/BR0001/medicamentos/1/corrigir"),
        ("POST", "/vacinacoes-brucelose/x/confirmar-sda"), ("POST", "/vacinacoes-brucelose/x/excecao-sda"),
        ("POST", "/vacinacoes-brucelose/x/cancelar"),
    ]
    CAMPO = [
        ("GET", "/animais"), ("GET", "/animais/BR0001"), ("GET", "/lotes"), ("GET", "/trato/pendentes"),
        ("GET", "/protocolos"), ("GET", "/estoque"), ("GET", "/estoque/previsao"), ("GET", "/vacinacoes-brucelose"),
        ("GET", "/animais/BR0001/pesagens"), ("GET", "/animais/BR0001/movimentacoes"),
        ("GET", "/animais/BR0001/medicamentos"), ("GET", "/animais/BR0001/fotos"),
    ]

    def test_operador_e_barrado_no_que_e_do_escritorio_e_o_admin_nao(self):
        operador, admin = self._headers(), self._headers("testuser")
        for metodo, rota in self.SO_ADMIN:
            with self.subTest(rota=rota):
                res = self.client.request(metodo, rota, headers=operador, json={} if metodo == "POST" else None)
                self.assertEqual(res.status_code, 403, res.text)
                self.assertIn("administrador", res.json()["detail"])
                res = self.client.request(metodo, rota, headers=admin, json={} if metodo == "POST" else None)
                self.assertNotEqual(res.status_code, 403)
                self.assertEqual(self.client.request(metodo, rota).status_code, 401)

    def test_operador_faz_o_trabalho_de_campo(self):
        h = self._headers()
        for metodo, rota in self.CAMPO:
            with self.subTest(rota=rota):
                self.assertEqual(self.client.request(metodo, rota, headers=h).status_code, 200)
        res = self.client.post("/animais/BR0001/pesagens", headers=h, json={"peso": 400, "data": "2026-08-01"})
        self.assertEqual(res.status_code, 201, res.text)


class TestSessoes(_Base):
    def _renova(self, refresh):
        return self.client.post("/auth/refresh", json={"refresh_token": refresh}).status_code

    def test_trocar_a_senha_encerra_app_e_web_so_daquele_usuario(self):
        refresh, web = self._login().json()["refresh_token"], db.create_session(self.uid)
        outro = self._login("testuser").json()["refresh_token"]
        db.update_user(self.uid, "Peão Silva", "operator")          # só o nome: ninguém cai
        self.assertEqual(self._renova(refresh), 200)
        db.update_user(self.uid, "Peão Silva", "operator", "OutraSenha123!")
        self.assertEqual(self._renova(refresh), 401)
        self.assertIsNone(db.get_session_user(web))
        self.assertEqual(self._renova(outro), 200)

    def test_excluir_quem_ja_usou_o_app_funciona_e_encerra_o_acesso(self):
        refresh, web = self._login().json()["refresh_token"], db.create_session(self.uid)
        db.delete_user(self.uid)
        self.assertIsNone(db.get_user(self.uid))
        self.assertEqual(self._renova(refresh), 401)
        self.assertIsNone(db.get_session_user(web))
        with _conn() as con:
            self.assertEqual(con.execute(
                "SELECT COUNT(*) FROM sessions WHERE user_id=?", (self.uid,)).fetchone()[0], 0)

    def test_aba_aberta_na_web_cai_com_a_senha_e_acompanha_o_papel(self):
        u = db.verify_login("peao", SENHA)
        self.assertNotIn("password_hash", u)
        self.assertEqual(db.usuario_da_sessao(u), db.get_user(self.uid))
        db.update_user(self.uid, "Peão", "admin")
        self.assertEqual(db.usuario_da_sessao(u)["role"], "admin")
        db.update_user(self.uid, "Peão", "admin", "OutraSenha123!")
        self.assertIsNone(db.usuario_da_sessao(u))
        novo = db.verify_login("peao", "OutraSenha123!")
        db.delete_user(self.uid)
        self.assertIsNone(db.usuario_da_sessao(novo))

    def test_na_tela_a_aba_aberta_volta_ao_login(self):
        from streamlit.testing.v1 import AppTest
        at = AppTest.from_file("../app.py", default_timeout=60)
        at.session_state["authenticated"] = True
        at.session_state["user"] = db.verify_login("peao", SENHA)
        at.session_state["page"] = "estoque"
        at.run()
        self.assertFalse(at.exception)
        self.assertTrue(at.session_state["authenticated"])
        db.update_user(self.uid, "Peão", "operator", "OutraSenha123!")
        at.run()
        self.assertFalse(at.exception)
        self.assertFalse(at.session_state["authenticated"])
        self.assertIn("Entre de novo", at.warning[0].value)
        self.assertEqual([t.label for t in at.text_input], ["👤 Usuário", "🔑 Senha"])
        for _ in range(6):
            at.text_input[0].input("peao")
            at.text_input[1].input("errada")
            at.button[0].click().run()
        self.assertIn("Muitas tentativas", at.error[0].value)


class TestLimiteDeTentativas(_Base):
    def test_limite_da_api_e_por_aparelho_e_nao_se_burla_pelo_cabecalho(self):
        for i in range(5):
            # O que vem à esquerda é escolhido por quem chama; o último é do Cloud Run.
            self.assertEqual(self._login(senha="errada", **{"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.9"}).status_code, 401)
        res = self._login(**{"X-Forwarded-For": "10.0.0.99, 203.0.113.9"})
        self.assertEqual(res.status_code, 429)
        self.assertIn("Muitas tentativas", res.json()["detail"])
        self.assertEqual(self._login(**{"X-Forwarded-For": "198.51.100.7"}).status_code, 200)

    def test_limite_da_web_conta_so_falhas_e_expira(self):
        limite = seguranca.LimiteDeTentativas(maximo=3, janela_s=300)
        with patch.object(seguranca.time, "monotonic", return_value=1000.0) as agora:
            for _ in range(3):
                self.assertFalse(limite.bloqueado("a"))
                limite.falhou("a")
            self.assertTrue(limite.bloqueado("a"))
            self.assertFalse(limite.bloqueado("b"))
            agora.return_value = 1301.0
            self.assertFalse(limite.bloqueado("a"))
            self.assertEqual(limite._falhas, {})


if __name__ == "__main__":
    unittest.main()
