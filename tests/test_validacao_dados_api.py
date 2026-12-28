"""API: dado impossível é recusado com 4xx e motivo legível; nada é gravado.

4xx importa: o app guarda o recusado para revisar e trata 5xx como falha passageira, reenviando
para sempre.
"""

import unittest
from datetime import date, timedelta

import database as db
from database import _conn
from repositories.animais import get_animal
from tests.test_backend_api import BackendApiTestCase


def _dias(n):
    return (date.today() + timedelta(days=n)).isoformat()


class TestValidacaoDadosApi(BackendApiTestCase):
    def setUp(self):
        super().setUp()
        self.headers = {"Authorization": f"Bearer {self._get_access_token()}"}
        ativos = [a for a in db.get_all_animals() if a["status"] == "ativo"]
        self.animal = ativos[0]
        self.id = self.animal["id"]

    def _post(self, url, corpo):
        return self.client.post(url, headers=self.headers, json=corpo)

    def _pesar(self, **extra):
        return self._post(f"/animais/{self.id}/pesagens", {"peso": 410, "data": _dias(0), **extra})

    def _medicar(self, **extra):
        return self._post(f"/animais/{self.id}/medicamentos", {
            "medicamento": "Teste V", "dose": 5, "unidade": "ml", "via": "IM",
            "carencia_dias": 0, "data": _dias(0), **extra})

    def _mover(self, **extra):
        return self._post("/animais/movimentar", {
            "animal_ids": [self.id], "to_lote_id": self._outro_lote(), "movement_date": _dias(0), **extra})

    def _outro_lote(self):
        return next(l["id"] for l in db.get_all_lotes() if l["id"] != self.animal["lote_id"])

    def _total(self, tabela):
        with _conn() as con:
            return con.execute(f"SELECT COUNT(*) FROM {tabela}").fetchone()[0]

    def _recusa(self, res, trecho):
        self.assertEqual(res.status_code, 422, res.text)
        self.assertIn(trecho, res.text)

    def test_pesagem_recusa_data_futura_data_torta_e_peso_absurdo(self):
        antes = self._total("weighings")
        self._recusa(self._pesar(data=_dias(1)), "futura")
        self._recusa(self._pesar(data="27/12/2026"), "AAAA-MM-DD")
        self._recusa(self._pesar(peso=2001), "Peso")
        res = self.client.post(f"/animais/{self.id}/pesagens",
                               headers={**self.headers, "Content-Type": "application/json"},
                               content=f'{{"peso": Infinity, "data": "{_dias(0)}"}}')
        self._recusa(res, "Peso")
        self.assertEqual(self._total("weighings"), antes)
        self.assertEqual(self._pesar().status_code, 201)

    def test_medicamento_recusa_data_torta_dose_e_carencia_negativas(self):
        antes = self._total("medications")
        self._recusa(self._medicar(data="15/01/2027", carencia_dias=30), "AAAA-MM-DD")
        self._recusa(self._medicar(dose=-5), "Dose")
        self._recusa(self._medicar(carencia_dias=-10), "Carência")
        self.assertEqual(self._total("medications"), antes)

    def test_data_torta_ja_gravada_nao_derruba_o_inventario(self):
        self.assertEqual(self._medicar(carencia_dias=30).status_code, 201)
        with _conn() as con:
            con.execute("UPDATE medications SET med_date='15/01/2027' WHERE medication_name='Teste V'")
        db.clear_cache()
        res = self.client.get("/relatorios/inventario", headers=self.headers)
        self.assertEqual(res.status_code, 200)

    def test_movimentacao_recusa_data_futura_e_piquete_ou_protocolo_apagado(self):
        self._recusa(self._mover(movement_date=_dias(1)), "futura")
        self._recusa(self._mover(to_lote_id="NAO-EXISTE"), "não existe mais")
        self._recusa(self._medicar(protocolo_id=999999), "não existe mais")
        self.assertEqual(get_animal(self.id)["lote_id"], self.animal["lote_id"])

    def test_animal_vendido_so_aceita_registro_ate_a_data_da_venda(self):
        db.register_sale(db.SaleParams(
            animal_ids=[self.id], sale_date=_dias(-2), sale_type="criacao", pricing_mode="cabeca", value=1000))
        self._recusa(self._pesar(), "saiu do rebanho")
        self._recusa(self._medicar(), "saiu do rebanho")
        self.assertEqual(self._mover().json()["erros"], [self.id])
        # Feito no curral antes da venda e sincronizado depois: é registro de verdade.
        self.assertEqual(self._pesar(data=_dias(-3)).status_code, 201)
        self.assertEqual(self._medicar(data=_dias(-2)).status_code, 201)

    def _plano_com_estoque(self):
        with _conn() as con:
            ins = con.execute("SELECT id, unit FROM insumos ORDER BY id LIMIT 1").fetchone()
            con.execute("UPDATE insumos SET current_stock=100 WHERE id=?", (ins["id"],))
            pid = con.execute(
                "INSERT INTO feeding_plans (lote_id,product_name,quantity,unit,frequency,insumo_id,active) "
                "VALUES (?,?,?,?,?,?,1) RETURNING id",
                (self.animal["lote_id"], "Sal V", 5, ins["unit"], "diario", ins["id"])).fetchone()["id"]
        db.clear_cache()
        return pid, ins["id"]

    def _estoque(self, insumo_id):
        with _conn() as con:
            return con.execute("SELECT current_stock s FROM insumos WHERE id=?", (insumo_id,)).fetchone()["s"]

    def test_trato_confirmado_duas_vezes_baixa_o_estoque_uma(self):
        pid, insumo = self._plano_com_estoque()
        corpo = {"situacao": "feito", "quantidade_aplicada": 5, "baixar_estoque": True}
        self._recusa(self._post(f"/trato/{pid}/confirmar", {**corpo, "quantidade_aplicada": -100}), "Quantidade")
        self.assertEqual(self._post(f"/trato/{pid}/confirmar", corpo).status_code, 201)
        res = self._post(f"/trato/{pid}/confirmar", corpo)
        self.assertEqual(res.status_code, 409)
        self.assertIn("já foi confirmado", res.json()["detail"])
        self.assertEqual(self._estoque(insumo), 95)


if __name__ == "__main__":
    unittest.main()
