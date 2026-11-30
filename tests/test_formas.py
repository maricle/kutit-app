"""Pruebas de la lectura de DXF (formas.py).

Correr con:  .venv/Scripts/python -m unittest discover tests
"""

import io
import math
import pathlib
import unittest

import ezdxf

import calculos
import formas

EJEMPLOS = pathlib.Path(__file__).parent / "ejemplos"
# Es un archivo de un cliente: no se sube al repositorio.
CAMA = EJEMPLOS / "cama_encastrable.dxf"
con_cama = unittest.skipUnless(CAMA.exists(), "falta tests/ejemplos/cama_encastrable.dxf")


def _dxf_bytes(dibujar, unidades=None) -> bytes:
    doc = ezdxf.new("R2010")
    if unidades is not None:
        doc.header["$INSUNITS"] = unidades
    dibujar(doc.modelspace())
    buffer = io.StringIO()
    doc.write(buffer)
    return buffer.getvalue().encode("utf-8")


@con_cama
class CamaEncastrable(unittest.TestCase):
    """DXF real de un cliente: cama con 14 piezas, curvas y ranuras."""

    @classmethod
    def setUpClass(cls):
        contenido = CAMA.read_bytes()
        cls.r = formas.analizar_dxf(contenido, "cama_encastrable.dxf")

    def test_separa_y_agrupa_las_piezas(self):
        self.assertEqual(self.r["total_piezas"], 14)
        self.assertEqual(len(self.r["piezas"]), 8)
        cantidades = sorted(p["cantidad"] for p in self.r["piezas"])
        self.assertEqual(cantidades, [1, 1, 1, 1, 2, 2, 2, 4])

    def test_metros_de_recorrido(self):
        self.assertAlmostEqual(self.r["metros_total"], 64.37, delta=0.05)

    def test_calados_de_los_laterales(self):
        lateral = self.r["piezas"][0]
        self.assertEqual((lateral["alto"], lateral["ancho"]), (2100, 600))
        self.assertEqual(lateral["forma"]["calados"], 4)
        self.assertAlmostEqual(lateral["forma"]["metros_calados"], 2.928, delta=0.005)

    def test_avisa_que_no_tiene_unidades(self):
        self.assertTrue(any("unidades" in a for a in self.r["advertencias"]))

    def test_calculos_usa_los_metros_reales(self):
        self.assertAlmostEqual(calculos.metros_corte(self.r["piezas"]), 64.37, delta=0.05)


class FormasSinteticas(unittest.TestCase):

    def test_esquinero_en_L(self):
        """El boceto de tests/ejemplos/boceto_esquinero_L.jpeg, en cm."""
        pts = [(0, 0), (100, 0), (100, 30), (30, 30), (30, 77), (0, 77)]
        r = formas.analizar_dxf(_dxf_bytes(lambda msp: msp.add_lwpolyline(pts, close=True), unidades=5))
        p = r["piezas"][0]
        self.assertEqual((p["alto"], p["ancho"]), (1000, 770))
        self.assertAlmostEqual(p["forma"]["metros_exterior"], 3.54, places=3)
        self.assertAlmostEqual(p["forma"]["area_m2"], 0.441, places=3)
        self.assertEqual(r["advertencias"], [])

    def test_une_lineas_y_arcos_sueltos(self):
        """Rectángulo 400 x 200 con las cuatro esquinas redondeadas R20,
        dibujado con LINE + ARC (no polilínea) y con un tramo invertido."""
        def dibujar(msp):
            R, L, A = 20, 400, 200
            msp.add_line((R, 0), (L - R, 0))
            msp.add_arc((L - R, R), R, 270, 360)
            msp.add_line((L, A - R), (L, R))  # invertido
            msp.add_arc((L - R, A - R), R, 0, 90)
            msp.add_line((L - R, A), (R, A))
            msp.add_arc((R, A - R), R, 90, 180)
            msp.add_line((0, A - R), (0, R))
            msp.add_arc((R, R), R, 180, 270)
            msp.add_circle((200, 100), 30)  # calado redondo
        r = formas.analizar_dxf(_dxf_bytes(dibujar, unidades=4))
        self.assertEqual(r["total_piezas"], 1)
        f = r["piezas"][0]["forma"]
        esperado = 2 * (400 + 200) - 8 * 20 + 2 * math.pi * 20
        self.assertAlmostEqual(f["metros_exterior"] * 1000, esperado, delta=0.5)
        self.assertEqual(f["calados"], 1)
        self.assertAlmostEqual(f["metros_calados"] * 1000, 2 * math.pi * 30, delta=0.5)

    def test_pieza_vertical_queda_con_el_largo_sobre_x(self):
        r = formas.analizar_dxf(_dxf_bytes(
            lambda msp: msp.add_lwpolyline([(0, 0), (300, 0), (300, 900), (0, 900)], close=True), unidades=4))
        p = r["piezas"][0]
        self.assertEqual((p["alto"], p["ancho"]), (900, 300))
        xs = [x for x, _ in p["forma"]["contornos"][0]["puntos"]]
        self.assertAlmostEqual(max(xs), 900, places=1)

    def test_trazo_abierto_se_avisa_y_no_se_cuenta(self):
        def dibujar(msp):
            msp.add_lwpolyline([(0, 0), (500, 0), (500, 500), (0, 500)], close=True)
            msp.add_line((50, 50), (200, 50))
        r = formas.analizar_dxf(_dxf_bytes(dibujar, unidades=4))
        self.assertAlmostEqual(r["metros_total"], 2.0, places=3)
        self.assertTrue(any("abierto" in a for a in r["advertencias"]))

    def test_sin_contornos_es_error(self):
        with self.assertRaises(formas.DxfError):
            formas.analizar_dxf(_dxf_bytes(lambda msp: msp.add_line((0, 0), (10, 0)), unidades=4))

    def test_archivo_que_no_es_dxf(self):
        with self.assertRaises(formas.DxfError):
            formas.analizar_dxf(b"esto no es un dxf")


class MetrosCorteRectangular(unittest.TestCase):

    def test_sin_forma_sigue_igual(self):
        cortes = [{"cantidad": 2, "alto": 1000, "ancho": 500}]
        self.assertAlmostEqual(calculos.metros_corte(cortes), 6.0)


if __name__ == "__main__":
    unittest.main()
