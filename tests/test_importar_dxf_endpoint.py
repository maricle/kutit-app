"""Endpoint /dashboard/importar-dxf y validación de `forma` en las líneas.
No necesita base de datos (TestClient sin `with` no corre el lifespan)."""

import pathlib
import unittest

from fastapi.testclient import TestClient

import main
from models import FilaCorte, SolicitudCorteIn

EJEMPLOS = pathlib.Path(__file__).parent / "ejemplos"
# Es un archivo de un cliente: no se sube al repositorio.
CAMA = EJEMPLOS / "cama_encastrable.dxf"
con_cama = unittest.skipUnless(CAMA.exists(), "falta tests/ejemplos/cama_encastrable.dxf")


class ImportarDxf(unittest.TestCase):

    def setUp(self):
        main.app.dependency_overrides[main.requerir_sesion] = lambda: None
        self.client = TestClient(main.app)

    def tearDown(self):
        main.app.dependency_overrides.clear()

    @con_cama
    def test_importa_la_cama(self):
        with open(CAMA, "rb") as f:
            res = self.client.post("/dashboard/importar-dxf", files={"archivo": ("cama.dxf", f, "application/dxf")})
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertEqual(data["total_piezas"], 14)
        # Lo que devuelve se puede guardar tal cual como líneas de corte.
        filas = [FilaCorte.model_validate(p) for p in data["piezas"]]
        self.assertTrue(all(f.forma for f in filas))

    def test_archivo_invalido_da_400(self):
        res = self.client.post("/dashboard/importar-dxf", files={"archivo": ("x.dxf", b"basura", "application/dxf")})
        self.assertEqual(res.status_code, 400)


class ValidacionForma(unittest.TestCase):

    def test_metros_se_recalculan_desde_los_puntos(self):
        fila = FilaCorte.model_validate({
            "cantidad": 1, "alto": 1000, "ancho": 500, "canto_1": True,
            "forma": {"contornos": [{"puntos": [[0, 0], [1000, 0], [1000, 500], [0, 500]]}],
                      "metros_exterior": 0.01},  # valor falso del navegador
        })
        self.assertAlmostEqual(fila.forma.metros_exterior, 3.0)
        self.assertFalse(fila.canto_1)  # sin cantos L1..A2 en piezas con forma

    def test_solicitud_publica_acepta_payload_sin_forma(self):
        datos = SolicitudCorteIn.model_validate({"contacto": "x", "telefono": "1", "cortes": [{"alto": 10, "ancho": 10}]})
        self.assertIsNone(datos.cortes[0].forma)


if __name__ == "__main__":
    unittest.main()
