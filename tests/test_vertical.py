import unittest

from optimizador.errores import ErrorPiezaInvalida
from optimizador.graficos_sierra import etapas
from optimizador.seccionadora import por_material
from optimizador.servicio import calcular_resultado


def vertical(dimensiones, repaso=False, veta=False, forma=None):
    cortes = [
        dict(descripcion=f"Grupo {i}", alto=a, ancho=b, cantidad=n, rotar=False, forma=forma)
        for i, (a, b, n) in enumerate(dimensiones)
    ]
    return calcular_resultado(
        cortes, 1830, 2600, 4, 10, "agregar", 0.45, 0, veta, vertical=True, permitir_repaso=repaso
    )


class Escuadradora(unittest.TestCase):
    def test_repartir_largos_evita_una_tira_y_conserva_el_retazo(self):
        medidas = [
            (731, 409, 3), (738, 70, 2), (1248, 70, 2), (702, 70, 2),
            (827, 382, 3), (827, 530, 5), (827, 405, 1), (530, 366, 2),
            (400, 366, 2), (366, 70, 6),
        ]
        cortes = [dict(descripcion=str(i), alto=a, ancho=b, cantidad=n, rotar=True)
                  for i, (a, b, n) in enumerate(medidas)]
        r = calcular_resultado(cortes, 1830, 2750, 4, 10, "agregar", 0.45, 0, False,
                               vertical=True, permitir_repaso=True)
        self.assertEqual((r.placas_usadas, r.piezas_colocadas), (2, 28))
        self.assertEqual([len(g["pasos"]) for g in por_material(r)], [19, 15])
        self.assertIn((2730, 1027), [(s.ancho_x, s.alto_y) for s in r.placas[1].sobrantes])

    def test_quince_estantes(self):
        r = vertical([(800, 300, 15)], repaso=True)
        self.assertEqual((r.placas_usadas, r.piezas_colocadas), (1, 15))
        pasos = por_material(r)[0]["pasos"]
        self.assertEqual(sum(a["eje"] != b["eje"] for a, b in zip(pasos, pasos[1:])), 1)
        self.assertEqual([p["tipo"] for p in pasos], ["Primario"] * 2 + ["Secundario"] * 15)
        grupos = etapas(por_material(r)[0], r.config)
        self.assertEqual([g["origen"] for g in grupos], ["Placa", "1A", "2A"])
        self.assertEqual([g["final"][1] for g in grupos], [202, 148, 452])
        self.assertEqual([n for g in grupos for _, _, n in g["tramos"] if n], list(range(1, 18)))

    def test_repaso_solo_si_ahorra_placa_y_respeta_veta(self):
        medidas = [(1200, 850, 1), (1100, 800, 1), (1000, 750, 1), (900, 700, 1)]
        self.assertEqual(vertical(medidas, veta=True).placas_usadas, 2)
        r = vertical(medidas, True, True)
        self.assertEqual(r.placas_usadas, 1)
        self.assertFalse(any(pc.rotada for pc in r.placas[0].piezas))
        pasos = por_material(r)[0]["pasos"]
        self.assertEqual(
            [p["tipo"] for p in pasos], ["Primario"] * 2 + ["Secundario"] * 4 + ["Terciario"] * 2
        )
        grupos = etapas(por_material(r)[0], r.config)
        self.assertEqual([g["eje"] for g in grupos], ["V", "H", "H", "V", "V"])
        self.assertEqual([g["origen"] for g in grupos[-2:]], ["4A", "6A"])

    def test_ajuste_exacto_y_disco(self):
        r = vertical([(1288, 1810, 2)], veta=True)
        self.assertEqual(len(por_material(r)[0]["pasos"]), 1)
        self.assertEqual(vertical([(1289, 1810, 2)], veta=True).placas_usadas, 2)

    def test_no_convierte_forma_en_rectangulo(self):
        with self.assertRaises(ErrorPiezaInvalida):
            vertical([(500, 300, 1)], forma={"contornos": [{"puntos": [[0, 0], [500, 0], [0, 300]]}]})
