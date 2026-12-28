"""Duas fazendas no mesmo banco: o operador de uma não vê nem grava na outra (repositories/escopo.py)."""

import io
import os
import tempfile
import unittest
from datetime import date

os.environ["AGROTOP_API_SECRET"] = "agrotop-super-secret-jwt-key-32chars-min!!"
os.environ["AGROTOP_FORCE_SQLITE"] = "1"

from fastapi.testclient import TestClient
from PIL import Image

import database as db
from backend_api.auth import get_current_user
from backend_api.main import app, limiter
from repositories import dispositivos, escopo, nascimentos, propriedades, vacinacao_brucelose
from repositories.animais import get_animal
from repositories.conexao import _conn, configurar_sqlite
from services.seguranca import _hash

SENHA = "SenhaForte123!"
HOJE = date.today().isoformat()

# Rotas em que o operador entra. Rota nova aqui precisa filtrar por propriedade (ou ser de dado que as
# fazendas dividem: estoque e protocolos) e ganhar o seu caso neste arquivo.
ROTAS_DO_OPERADOR = {
    "GET /animais", "GET /animais/{animal_id}", "GET /animais/{animal_id}/fotos",
    "GET /animais/{animal_id}/medicamentos", "GET /animais/{animal_id}/movimentacoes",
    "GET /animais/{animal_id}/pesagens", "GET /dispositivos/{codigo_visual}", "GET /estoque",
    "GET /estoque/previsao", "GET /fotos/{photo_id}", "GET /lotes", "GET /protocolos",
    "GET /trato/pendentes", "GET /vacinacoes-brucelose", "GET /vacinacoes-brucelose/{vacinacao_id}",
    "GET /vacinacoes-brucelose/{vacinacao_id}/atestados",
    "GET /vacinacoes-brucelose/{vacinacao_id}/atestados/{evidencia_id}",
    "POST /animais/movimentar", "POST /animais/{animal_id}/fotos",
    "POST /animais/{animal_id}/medicamentos", "POST /animais/{animal_id}/pesagens",
    "POST /dispositivos/{id}/status", "POST /pesagens/importar-csv", "POST /trato/{plano_id}/confirmar",
    "POST /vacinacoes-brucelose", "POST /vacinacoes-brucelose/{vacinacao_id}/atestados",
}


def _foto() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(buf, format="JPEG")
    return buf.getvalue()


def _depende_de(dependant, alvo) -> bool:
    return any(d.call is alvo or _depende_de(d, alvo) for d in dependant.dependencies)


class DuasFazendas(unittest.TestCase):
    def setUp(self):
        self.pasta = tempfile.mkdtemp()
        configurar_sqlite(os.path.join(self.pasta, "isolamento.db"))
        db.init_db()
        db.clear_cache()
        self.a = propriedades.padrao()["id"]
        produtor = propriedades.listar_produtores()[0]["id"]
        self.b = propriedades.criar_propriedade(
            propriedades.PropriedadeCreate(produtor_id=produtor, nome="Fazenda B"))
        with _conn() as con:
            con.execute("INSERT INTO lotes (id,name,property_id,area_ha,capacity_ua) VALUES(?,?,?,?,?)",
                        ("LB", "Piquete da B", self.b, 10, 20))
            for nome, papel, prop in (("gestor", "admin", None), ("opa", "operator", self.a),
                                      ("solto", "operator", None)):
                con.execute("INSERT INTO users (username,password_hash,name,role,property_id) VALUES(?,?,?,?,?)",
                            (nome, _hash(SENHA), nome, papel, prop))
        db.clear_cache()
        db.add_animal(db.AnimalData("BB01", "Nelore", "F", "2026-05-01", HOJE, 150.0, 450.0, 0.0,
                                    "LB", None, ""))
        self.da_a = db.get_all_animals()[0]["id"]
        if self.da_a == "BB01":
            self.da_a = db.get_all_animals()[1]["id"]
        self.lote_a = get_animal(self.da_a)["lote_id"]

        # O que já existe na fazenda B, criado pelo gestor.
        db.add_photo("BB01", _foto())
        self.foto_b = db.get_photos("BB01")[0]["id"]
        db.add_feeding_plan(db.FeedingPlanCreate("LB", "Sal mineral", 1.0, "kg", "diário"))
        self.plano_b = [p for p in db.get_feeding_plans() if p["lote_id"] == "LB"][0]["id"]
        self.ato_b = vacinacao_brucelose.registrar(vacinacao_brucelose.NovaVacinacao(
            property_id=self.b, vacinado_em=HOJE, animal_ids=["BB01"], produto="B19",
            veterinario_nome="Dra. V", veterinario_crmv="1234", veterinario_uf="RS"))["id"]
        dispositivos.importar_lote("ZZ0001", "ZZ0002", lote="NF 1")
        brinco = dispositivos.por_codigo("ZZ0001")
        r = dispositivos.aplicar(brinco["id"], get_animal("BB01")["uuid"])
        self.assertTrue(r["ok"], r)
        self.brinco_b = brinco["id"]

        limiter.reset()
        self.client = TestClient(app)
        self.op = self._login("opa")

    def _login(self, usuario):
        r = self.client.post("/auth/login", json={"username": usuario, "password": SENHA})
        self.assertEqual(r.status_code, 200)
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    def _como(self, usuario: dict):
        self.addCleanup(escopo.restaurar, escopo.definir(usuario))

    def test_listas_so_trazem_a_propria_fazenda(self):
        ids = {a["id"] for a in self.client.get("/animais?limit=500", headers=self.op).json()}
        self.assertIn(self.da_a, ids)
        self.assertNotIn("BB01", ids)
        self.assertNotIn("LB", {l["id"] for l in self.client.get("/lotes", headers=self.op).json()})
        self.assertNotIn(self.plano_b,
                         {p["plano_id"] for p in self.client.get("/trato/pendentes", headers=self.op).json()})
        self.assertEqual(self.client.get("/vacinacoes-brucelose", headers=self.op).json(), [])

    def test_gestor_continua_vendo_as_duas(self):
        gestor = self._login("gestor")
        ids = {a["id"] for a in self.client.get("/animais?limit=500", headers=gestor).json()}
        self.assertTrue({self.da_a, "BB01"} <= ids)
        self.assertEqual(self.client.get("/animais/BB01", headers=gestor).status_code, 200)

    def test_nada_da_outra_fazenda_se_le_pelo_endereco(self):
        for caminho in ("/animais/BB01", "/animais/BB01/pesagens", "/animais/BB01/medicamentos",
                        "/animais/BB01/movimentacoes", "/animais/BB01/fotos", f"/fotos/{self.foto_b}",
                        "/protocolos?animal_id=BB01", "/dispositivos/ZZ0001",
                        f"/vacinacoes-brucelose/{self.ato_b}",
                        f"/vacinacoes-brucelose/{self.ato_b}/atestados",
                        f"/vacinacoes-brucelose/{self.ato_b}/atestados/1"):
            with self.subTest(caminho=caminho):
                r = self.client.get(caminho, headers=self.op)
                self.assertIn(r.status_code, (404, 422), r.text)

    def test_nada_se_grava_na_outra_fazenda(self):
        antes = self._contagens()
        casos = {
            "pesagem": ("/animais/BB01/pesagens", {"json": {"peso": 200, "data": HOJE}}),
            "medicamento": ("/animais/BB01/medicamentos", {"json": {
                "medicamento": "X", "dose": 1, "unidade": "ml", "via": "SC", "carencia_dias": 0, "data": HOJE}}),
            "foto": ("/animais/BB01/fotos", {"files": {"arquivo": ("f.jpg", _foto(), "image/jpeg")}}),
            "mover animal de lá": ("/animais/movimentar", {"json": {
                "animal_ids": ["BB01"], "to_lote_id": "LB", "movement_date": HOJE}}),
            "mandar animal para lá": ("/animais/movimentar", {"json": {
                "animal_ids": [self.da_a], "to_lote_id": "LB", "movement_date": HOJE}}),
            "vacinar lá": ("/vacinacoes-brucelose", {"json": {
                "animal_ids": ["BB01"], "data": HOJE, "produto": "B19", "veterinario_nome": "V",
                "veterinario_crmv": "1", "veterinario_uf": "RS"}}),
            "atestado": (f"/vacinacoes-brucelose/{self.ato_b}/atestados",
                         {"files": {"arquivo": ("a.jpg", _foto(), "image/jpeg")}}),
            "trato": (f"/trato/{self.plano_b}/confirmar", {"json": {
                "situacao": "feito", "quantidade_aplicada": 1, "baixar_estoque": False}}),
            "brinco": (f"/dispositivos/{self.brinco_b}/status",
                       {"json": {"novo_status": "perdido", "motivo": "x"}}),
        }
        for nome, (caminho, corpo) in casos.items():
            with self.subTest(nome):
                r = self.client.post(caminho, headers=self.op, **corpo)
                recusado = (r.status_code >= 400
                            or (nome == "mover animal de lá" and r.json()["movidos"] == []))
                self.assertTrue(recusado, f"{r.status_code} {r.text}")
        r = self.client.post("/pesagens/importar-csv", headers=self.op, data={"confirmar": "true"},
                             files={"arquivo": ("p.csv", f"brinco;peso;data\nBB01;210;{HOJE}\n", "text/csv")})
        self.assertEqual(r.json().get("gravadas", 0), 0, r.text)
        self.assertEqual(self._contagens(), antes)

    def _contagens(self):
        with _conn() as con:
            contagens = [con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in (
                "weighings", "medications", "animal_photos", "animal_movements",
                "vacinacoes_brucelose", "evidencias", "feeding_checks")]
            animais = [tuple(r) for r in con.execute("SELECT id,lote_id,property_id FROM animals ORDER BY id")]
            brincos = [tuple(r) for r in con.execute("SELECT id,status FROM dispositivos ORDER BY id")]
        return contagens, animais, brincos

    def test_a_propria_fazenda_continua_funcionando(self):
        r = self.client.post(f"/animais/{self.da_a}/pesagens", headers=self.op,
                             json={"peso": 300, "data": HOJE})
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.client.get(f"/animais/{self.da_a}", headers=self.op).status_code, 200)

    def test_operador_sem_fazenda_nao_ve_nada_quando_ha_duas(self):
        r = self.client.get("/animais", headers=self._login("solto"))
        self.assertEqual(r.status_code, 403)
        self.assertIn("vinculado", r.json()["detail"])

    def test_operador_sem_fazenda_ve_tudo_quando_ha_uma_so(self):
        with _conn() as con:
            con.execute("UPDATE properties SET situacao='inativa' WHERE id=?", (self.b,))
        self.assertEqual(self.client.get("/animais", headers=self._login("solto")).status_code, 200)

    def test_web_o_cache_nao_passa_de_uma_fazenda_para_outra(self):
        todos = db.get_rebanho_stats().total                 # gestor, aquece o cache
        na_b = len([a for a in db.get_all_animals() if a["property_id"] == self.b])
        self._como({"role": "operator", "property_id": self.a})
        self.assertEqual(db.get_rebanho_stats().total, todos - na_b)
        self.assertIsNone(get_animal("BB01"))
        self.assertNotIn("LB", {l["id"] for l in db.get_all_lotes()})
        self._como({"role": "operator", "property_id": self.b})
        self.assertEqual(db.get_rebanho_stats().total, na_b)

    def test_web_cadastro_do_operador_fica_na_fazenda_dele(self):
        self._como({"role": "operator", "property_id": self.a})
        db.add_animal(db.AnimalData("NOVO1", "Nelore", "M", "2026-05-01", HOJE, 150.0, 450.0, 0.0,
                                    None, None, ""))
        self.assertEqual(get_animal("NOVO1")["property_id"], self.a)
        with self.assertRaises(escopo.ForaDoEscopo):
            db.add_animal(db.AnimalData("NOVO2", "Nelore", "M", "2026-05-01", HOJE, 150.0, 450.0, 0.0,
                                        "LB", None, ""))
        with self.assertRaises(escopo.ForaDoEscopo):
            nascimentos.registrar(nascimentos.RegistroParto(
                mae_uuid=None, data=HOJE, crias=[{"id": "NOVO3", "sexo": "M", "lote_id": "LB"}]))
        with self.assertRaises(escopo.ForaDoEscopo):
            db.add_rain(HOJE, 10, "LB")
        self.assertTrue(db.brinco_existe("BB01"))     # o número é único nas duas

    def test_toda_rota_do_operador_esta_coberta(self):
        rotas = {f"{m} {r.path}" for r in app.routes if hasattr(r, "dependant")
                 and _depende_de(r.dependant, get_current_user) for m in r.methods
                 if not _so_admin(r)}
        self.assertEqual(rotas, ROTAS_DO_OPERADOR)


def _so_admin(rota) -> bool:
    from backend_api.auth import exigir_admin
    return _depende_de(rota.dependant, exigir_admin)


if __name__ == "__main__":
    unittest.main()
