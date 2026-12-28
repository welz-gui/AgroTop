"""Texto digitado não vira HTML nem fórmula, e só imagem de verdade entra como foto."""

import ast
import io
import unittest
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pandas as pd

import app
import database as db
from tests.test_backend_api import BackendApiTestCase, foto_de_teste

MALDOSO = '<img src=x onerror="alert(1)">'

# Campos que o banco garante como número, data gerada pelo sistema ou paleta de cores.
CAMPOS_SEGUROS = {
    "current_weight", "weight", "quantity", "dose", "withdrawal_days", "weigh_date", "med_date", "area_ha",
    "animal_count", "days_since_weighing", "days_remaining", "withdrawal_end", "current_stock", "min_stock",
    "vigente_de", "cancelada_em", "role", "perda_mortalidade", "lucro", "custo", "receita",
}
FUNCOES_QUE_ESCAPAM = {"html.escape", "_fmt_dose", "_status_badge", "_produto_aplicado_txt"}


def _campos_crus(no):
    """Chaves lidas de registros (`x["campo"]`, `x.get("campo")`) fora de uma função que escapa."""
    if isinstance(no, ast.Call) and ast.unparse(no.func) in FUNCOES_QUE_ESCAPAM:
        return
    if isinstance(no, ast.IfExp):                      # a condição não aparece na tela
        yield from _campos_crus(no.body)
        yield from _campos_crus(no.orelse)
        return
    dono = chave = None
    if isinstance(no, ast.Subscript):
        dono, chave = no.value, no.slice
    elif isinstance(no, ast.Call) and isinstance(no.func, ast.Attribute) and no.func.attr == "get" and no.args:
        dono, chave = no.func.value, no.args[0]
    if isinstance(chave, ast.Constant) and ast.unparse(dono) not in ("c", "paleta", "tema"):
        yield chave.value
    for filho in ast.iter_child_nodes(no):
        yield from _campos_crus(filho)


class TestHtml(unittest.TestCase):
    def test_nenhum_campo_de_registro_entra_cru_no_html(self):
        arvore = ast.parse(Path(app.__file__).read_text(encoding="utf-8"))
        crus = []
        for no in ast.walk(arvore):
            if isinstance(no, ast.Call) and any(k.arg == "unsafe_allow_html" for k in no.keywords):
                for parte in ast.walk(no):
                    if isinstance(parte, ast.FormattedValue):
                        crus += [f"app.py:{parte.lineno} {campo}" for campo in _campos_crus(parte.value)
                                 if campo not in CAMPOS_SEGUROS]
        self.assertEqual(crus, [], "use html.escape(str(...)) nestes campos")

    def test_cartoes_mostram_o_texto_digitado_sem_interpretar(self):
        lote = {"id": MALDOSO, "name": MALDOSO, "status": MALDOSO, "total_ua": 0, "capacity_ua": 0,
                "area_ha": 1, "animal_count": 0}
        insumo = {"name": MALDOSO, "unit": MALDOSO, "current_stock": 1, "min_stock": 2}
        with patch.object(app.st, "markdown") as tela, patch.object(app.st, "button", return_value=False), \
                patch.object(app, "avaliar_recomendacoes",
                             return_value=[{"titulo": MALDOSO, "motivo": MALDOSO, "acao": MALDOSO}]), \
                patch.object(app.db, "contexto_recomendacoes", return_value={}):
            app._render_lote_card(lote)
            app._render_alertas_estoque(None, [insumo])
            app._render_recomendacoes(None)
        html = "".join(str(chamada.args[0]) for chamada in tela.call_args_list)
        self.assertNotIn("<img", html)
        self.assertEqual(html.count("&lt;img"), 7)
        self.assertNotIn("<img", app._status_badge(MALDOSO))


class TestPlanilhas(unittest.TestCase):
    DF = pd.DataFrame({"Obs": ["=1+1", "+cmd", "-3,5", "@x", "normal"], "N": [-1, 2, 3, 4, None]})

    def test_excel_guarda_o_texto_e_nao_a_formula(self):
        aba = openpyxl.load_workbook(io.BytesIO(app._df_to_xlsx("T", self.DF))).active
        self.assertEqual((aba["A3"].value, aba["A3"].data_type), ("=1+1", "s"))
        self.assertEqual((aba["B3"].value, aba["B3"].data_type), (-1, "n"))

    def test_backup_tambem(self):
        with patch.object(app.db, "ADMIN_TABLES", ["lotes"]), \
                patch.object(app.db, "admin_get_rows", return_value=[{"name": "=1+1"}]):
            aba = openpyxl.load_workbook(io.BytesIO(app._backup_xlsx())).active
        self.assertEqual((aba["A2"].value, aba["A2"].data_type), ("=1+1", "s"))

    def test_csv_neutraliza_formula_e_preserva_numero_negativo(self):
        lido = pd.read_csv(io.BytesIO(app._df_to_csv(self.DF)), encoding="utf-8-sig", dtype=str)
        self.assertEqual(lido["Obs"].tolist(), ["'=1+1", "'+cmd", "-3,5", "'@x", "normal"])
        self.assertTrue(lido["N"][0].startswith("-1"))


class TestFotos(BackendApiTestCase):
    def setUp(self):
        super().setUp()
        self.headers = {"Authorization": f"Bearer {self._get_access_token()}"}
        self.id = db.get_all_animals()[0]["id"]

    def _enviar(self, conteudo, tipo="image/jpeg"):
        return self.client.post(f"/animais/{self.id}/fotos", headers=self.headers,
                                files={"arquivo": ("f", conteudo, tipo)})

    def test_recusa_o_que_nao_abre_como_foto(self):
        inteira = foto_de_teste(tamanho=(400, 400))
        png = foto_de_teste("PNG", (400, 400))
        for nome, conteudo in {
            "html": b"<script>alert(1)</script>", "vazio": b"", "pdf": b"%PDF-1.4",
            "so o comeco": inteira[:20], "jpeg cortado": inteira[:len(inteira) // 2],
            "png cortado": png[:len(png) // 2],
        }.items():
            with self.subTest(nome):
                res = self._enviar(conteudo)
                self.assertEqual(res.status_code, 415, res.text)
        with patch("repositories.evidencias.LIMITE_PIXELS", 100):
            self.assertEqual(self._enviar(inteira).status_code, 415)
        self.assertEqual(db.get_photos(self.id), [])

    def test_o_tipo_gravado_vem_do_conteudo(self):
        self.assertEqual(self._enviar(foto_de_teste("PNG"), "image/jpeg").status_code, 201)
        self.assertEqual(db.get_photos(self.id)[0]["mime"], "image/png")

    def test_foto_corrompida_ja_gravada_nao_derruba_a_ficha(self):
        with patch.object(app.st, "warning") as aviso:
            app._mostrar_foto(b"\xff\xd8\xff\xe0lixo", width=300)
        aviso.assert_called_once()


if __name__ == "__main__":
    unittest.main()
