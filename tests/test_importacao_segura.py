"""Importação: arquivo malicioso não derruba o servidor, e CSV entra inteiro, uma vez só."""

import io
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import database as db
from repositories import pesagens
from repositories.conexao import _conn
from services import importacao_car
from services.importacao import parse_pesagens
from services.importacao_car import ler_shapefile_car
from tests.test_backend_api import BackendApiTestCase

AMOSTRA = (Path(__file__).parent / "fixtures" / "car_area_imovel_real.zip").read_bytes()


def _zip(arquivos, metodo=zipfile.ZIP_DEFLATED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", metodo) as z:
        for nome, dados in arquivos.items():
            z.writestr(nome, dados)
    return buf.getvalue()


class TestZipDoCar(unittest.TestCase):
    def _recusa(self, conteudo, trecho):
        with self.assertRaisesRegex(ValueError, trecho):
            ler_shapefile_car(conteudo)

    def test_zip_que_se_expande_e_recusado_sem_ser_lido(self):
        meio = b"0" * (importacao_car.LIMITE_ABERTO // 2 + 1)
        bomba = _zip({"a.shp": meio, "a.dbf": meio})
        self.assertLess(len(bomba), 100_000)
        self._recusa(bomba, "grande demais")
        # A soma vale para os .zip de dentro também.
        self._recusa(_zip({"1.zip": _zip({"a.shp": meio}), "2.zip": _zip({"b.shp": meio})}), "grande demais")

    def test_zip_dentro_de_zip_tem_limite(self):
        dentro = AMOSTRA
        for _ in range(importacao_car.LIMITE_ZIPS_ANINHADOS):
            dentro = _zip({"x.zip": dentro})
        self.assertIn("Área do Imóvel", ler_shapefile_car(dentro))
        self._recusa(_zip({"x.zip": dentro}), "um dentro do outro")

    def test_arquivo_que_nao_interessa_nao_conta_nem_e_aberto(self):
        with zipfile.ZipFile(io.BytesIO(AMOSTRA)) as z:
            arquivos = {n: z.read(n) for n in z.namelist() if not n.endswith("/")}
        arquivos["foto.tif"] = b"0" * (importacao_car.LIMITE_ABERTO + 1)
        self.assertIn("Área do Imóvel", ler_shapefile_car(_zip(arquivos)))

    def test_compactacao_estranha_e_arquivo_estragado_viram_mensagem(self):
        self._recusa(_zip({"a.shp": b"x"}, zipfile.ZIP_LZMA), "compactação não aceita")
        estragado = bytearray(_zip({"a.shp": bytes(range(256)) * 20}, zipfile.ZIP_STORED))
        estragado[100] ^= 0xFF
        self._recusa(bytes(estragado), "zip válido")
        self._recusa(_zip({"a.shp": b"", "a.shx": b"\x00" * 7, "a.dbf": b"\x03" * 40}), "Shapefile inválido")


class TestLeituraDoCsv(unittest.TestCase):
    def test_nan_nao_e_peso(self):
        self.assertEqual(parse_pesagens("BR1;nan;2026-01-10")["aceitas"], [])

    def test_repetida_no_banco_ou_no_arquivo_e_rejeitada_com_motivo(self):
        r = parse_pesagens("BR1;450;2026-01-10\nBR1;460;2026-01-11\nBR1;460,0;11/01/2026",
                           ja_registradas={("BR1", "2026-01-10", 450.0)})
        self.assertEqual([a["peso"] for a in r["aceitas"]], [460.0])
        self.assertEqual([(x["linha"], x["motivo"]) for x in r["rejeitadas"]],
                         [(1, "pesagem já registrada"), (3, "pesagem já registrada")])


class TestImportarPesagens(BackendApiTestCase):
    def setUp(self):
        super().setUp()
        self.headers = {"Authorization": f"Bearer {self._get_access_token()}"}
        self.ids = sorted(a["id"] for a in db.get_all_animals() if a["status"] == "ativo")[:3]
        self.dia = (date.today() - timedelta(days=1)).isoformat()
        self.csv = "\n".join(f"{i};451,5;{self.dia}" for i in self.ids)

    def _importar(self):
        r = self.client.post("/pesagens/importar-csv", headers=self.headers, data={"confirmar": "true"},
                             files={"arquivo": ("b.csv", self.csv.encode(), "text/csv")})
        return r

    def _gravadas(self):
        with _conn() as con:
            return con.execute("SELECT COUNT(*) FROM weighings WHERE notes='importado de b.csv'").fetchone()[0]

    def test_falha_no_meio_nao_grava_nenhuma(self):
        original, chamadas = pesagens.add_weighing, []

        def falha_na_terceira(dados):
            chamadas.append(dados)
            if len(chamadas) == 3:
                raise ValueError("Animal sumiu.")
            return original(dados)

        with patch.object(pesagens, "add_weighing", falha_na_terceira):
            res = self._importar()
        self.assertEqual((res.status_code, res.json()["detail"]), (422, "Animal sumiu."))
        self.assertEqual(self._gravadas(), 0)
        self.assertEqual(self._importar().json()["gravadas"], 3)

    def test_mesmo_arquivo_de_novo_nao_duplica(self):
        self.assertEqual(self._importar().json()["gravadas"], 3)
        res = self._importar().json()
        self.assertEqual((res["gravadas"], len(res["rejeitadas"])), (0, 3))
        # Mesmo que as duas tenham lido o arquivo antes de qualquer uma gravar.
        linhas = [{"animal_id": i, "peso": 451.5, "data": self.dia} for i in self.ids]
        self.assertEqual(db.importar_pesagens(linhas, operator="x", notes="importado de b.csv"), 0)
        self.assertEqual(self._gravadas(), 3)

    def test_animal_em_carencia_tambem_e_pesado(self):
        with _conn() as con:
            con.execute("UPDATE animals SET status='carencia' WHERE id=?", (self.ids[0],))
        self.assertEqual(self._importar().json()["gravadas"], 3)


if __name__ == "__main__":
    unittest.main()
