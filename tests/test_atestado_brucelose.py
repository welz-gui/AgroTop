"""Atestado da vacinação contra brucelose, guardado no banco (D4, decidida em 30/11/2026).

O arquivo (PDF, JPEG ou PNG, até 5 MB) fica em `evidencias`, com o hash SHA-256 que prova que ele
não mudou, ligado ao ato. O tipo vem do CONTEÚDO, não do que o cliente declara. Anexar não muda o
estado oficial (o AgroTop nunca presume registro no SDA). A evidência é append-only: um atestado
errado se corrige anexando o certo, e o anterior fica.
"""

import hashlib
from datetime import date, timedelta

import database as db
from repositories import eventos
from repositories.conexao import _conn
from tests.test_backend_api import BackendApiTestCase

PDF = b"%PDF-1.4\n" + b"Atestado de vacinacao contra brucelose - teste\n" * 40 + b"%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 200
LIMITE = 5 * 1024 * 1024


def _dia(n):
    return (date.today() - timedelta(days=n)).isoformat()


class TestAtestadoBrucelose(BackendApiTestCase):
    def _headers(self, chave=None):
        if not hasattr(self, "_token"):
            self._token = self._get_access_token()
        h = {"Authorization": f"Bearer {self._token}"}
        if chave:
            h["Idempotency-Key"] = chave
        return h

    def _femeas(self, n=2):
        return [a["id"] for a in db.get_all_animals() if a.get("sex") == "F"][:n]

    def _registrar(self, animais=None):
        corpo = {"animal_ids": animais if animais is not None else self._femeas(1),
                 "data": _dia(1), "produto": "B19", "veterinario_nome": "Dra. Ana",
                 "veterinario_crmv": "12345", "veterinario_uf": "RS"}
        r = self.client.post("/vacinacoes-brucelose", headers=self._headers(), json=corpo)
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()["id"]

    def _anexar(self, vid, conteudo=PDF, nome="atestado.pdf", tipo="application/pdf", chave=None):
        return self.client.post(f"/vacinacoes-brucelose/{vid}/atestados", headers=self._headers(chave),
                                files={"arquivo": (nome, conteudo, tipo)})

    def _lista(self, vid):
        r = self.client.get(f"/vacinacoes-brucelose/{vid}/atestados", headers=self._headers())
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    # ── anexar e baixar ───────────────────────────────────────────────────────
    def test_anexar_pdf_guarda_e_devolve_os_mesmos_bytes(self):
        vid = self._registrar()

        r = self._anexar(vid)

        self.assertEqual(r.status_code, 201, r.text)
        corpo = r.json()
        self.assertEqual(corpo["sha256"], hashlib.sha256(PDF).hexdigest())
        self.assertEqual((corpo["tamanho_bytes"], corpo["mime"], corpo["ja_existia"]),
                         (len(PDF), "application/pdf", False))

        (item,) = self._lista(vid)
        self.assertEqual(item["id"], corpo["id"])
        self.assertEqual(item["nome_arquivo"], "atestado.pdf")
        self.assertNotIn("conteudo", item, "a lista não carrega os bytes")

        d = self.client.get(f"/vacinacoes-brucelose/{vid}/atestados/{corpo['id']}", headers=self._headers())
        self.assertEqual(d.status_code, 200, d.text)
        self.assertEqual(d.content, PDF, "o arquivo volta byte a byte")
        self.assertTrue(d.headers["content-type"].startswith("application/pdf"), d.headers)
        self.assertIn("atestado.pdf", d.headers.get("content-disposition", ""))

    def test_foto_do_atestado_em_jpeg_ou_png_tambem_vale(self):
        vid = self._registrar()
        for conteudo, mime in ((JPG, "image/jpeg"), (PNG, "image/png")):
            r = self._anexar(vid, conteudo, nome="foto", tipo=mime)
            self.assertEqual(r.status_code, 201, r.text)
            self.assertEqual(r.json()["mime"], mime)
        self.assertEqual(len(self._lista(vid)), 2)

    def test_o_tipo_vem_do_conteudo_e_nao_do_que_o_cliente_declara(self):
        vid = self._registrar()

        falso = self._anexar(vid, b"MZ\x90\x00 isto nao e um pdf", tipo="application/pdf")
        self.assertEqual(falso.status_code, 415, falso.text)

        pdf_como_png = self._anexar(vid, PDF, nome="x.png", tipo="image/png")
        self.assertEqual(pdf_como_png.status_code, 201, pdf_como_png.text)
        self.assertEqual(pdf_como_png.json()["mime"], "application/pdf")
        self.assertEqual(len(self._lista(vid)), 1)

    def test_arquivo_acima_de_5_mb_e_recusado_e_nada_e_gravado(self):
        vid = self._registrar()
        grande = b"%PDF-1.4\n" + b"0" * LIMITE

        r = self._anexar(vid, grande)

        self.assertEqual(r.status_code, 413, r.text)
        self.assertEqual(self._lista(vid), [])

    def test_arquivo_vazio_e_recusado(self):
        vid = self._registrar()
        r = self._anexar(vid, b"")
        self.assertEqual(r.status_code, 422, r.text)
        self.assertEqual(self._lista(vid), [])

    # ── não duplica ───────────────────────────────────────────────────────────
    def test_o_mesmo_arquivo_duas_vezes_nao_duplica(self):
        vid = self._registrar()
        a = self._anexar(vid).json()
        b = self._anexar(vid).json()
        self.assertEqual(a["id"], b["id"])
        self.assertTrue(b["ja_existia"])
        self.assertEqual(len(self._lista(vid)), 1)

    def test_a_mesma_chave_devolve_a_mesma_resposta(self):
        vid = self._registrar()
        a = self._anexar(vid, chave="at-1")
        b = self._anexar(vid, chave="at-1")
        self.assertEqual((a.status_code, b.status_code), (201, 201))
        self.assertEqual(a.json(), b.json())
        self.assertEqual(len(self._lista(vid)), 1)

    # ── recusas e isolamento ──────────────────────────────────────────────────
    def test_vacinacao_inexistente_e_404(self):
        self.assertEqual(self._anexar("nao-existe").status_code, 404)
        self.assertEqual(self.client.get("/vacinacoes-brucelose/nao-existe/atestados",
                                         headers=self._headers()).status_code, 404)

    def test_vacinacao_cancelada_nao_recebe_atestado(self):
        vid = self._registrar()
        r = self.client.post(f"/vacinacoes-brucelose/{vid}/cancelar", headers=self._headers(),
                             json={"motivo": "lançada por engano"})
        self.assertEqual(r.status_code, 200, r.text)

        r = self._anexar(vid)

        self.assertEqual(r.status_code, 409, r.text)
        self.assertEqual(self._lista(vid), [])

    def test_atestado_de_outra_vacinacao_nao_e_entregue(self):
        f1, f2 = self._femeas(2)
        v1, v2 = self._registrar([f1]), self._registrar([f2])
        eid = self._anexar(v1).json()["id"]

        r = self.client.get(f"/vacinacoes-brucelose/{v2}/atestados/{eid}", headers=self._headers())

        self.assertEqual(r.status_code, 404, "a evidência só sai pelo ato a que pertence")

    def test_sem_token_e_401(self):
        vid = self._registrar()
        self.assertEqual(self.client.post(f"/vacinacoes-brucelose/{vid}/atestados",
                                          files={"arquivo": ("a.pdf", PDF, "application/pdf")}).status_code, 401)
        self.assertEqual(self.client.get(f"/vacinacoes-brucelose/{vid}/atestados").status_code, 401)

    # ── o que anexar NÃO faz, e o que fica registrado ─────────────────────────
    def test_anexar_nao_muda_o_estado_oficial(self):
        vid = self._registrar()
        self._anexar(vid)
        r = self.client.get(f"/vacinacoes-brucelose/{vid}", headers=self._headers())
        self.assertEqual(r.json()["status_oficial"], "pendente_sda",
                         "o AgroTop nunca presume o registro no SDA")

    def test_anexar_entra_na_trilha_de_auditoria_com_o_hash(self):
        vid = self._registrar()
        corpo = self._anexar(vid).json()

        (linha,) = [t for t in eventos.trilha(entidade="vacinacoes_brucelose", entidade_id=vid)
                    if t["acao"] == "anexar_atestado"]
        self.assertIn(corpo["sha256"], str(linha["registro_posterior"]))

    def test_a_evidencia_e_append_only_no_banco(self):
        vid = self._registrar()
        eid = self._anexar(vid).json()["id"]
        for sql in ("UPDATE evidencias SET mime='text/plain' WHERE id=?",
                    "DELETE FROM evidencias WHERE id=?"):
            with self.assertRaises(Exception, msg=sql):
                with _conn() as con:
                    con.execute(sql, (eid,))
        self.assertEqual(len(self._lista(vid)), 1)
