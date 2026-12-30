import unittest
import calculos
import config
import odoo_client
import formas
from optimizador.resumen import servicios_corte
from unittest.mock import patch

from calculos import estimar_cnc, metros_corte

from optimizador.servicio import calcular_resultado, resumen_de_grupos


class UnidadesServicios(unittest.TestCase):
    def test_sierra_cobra_pasadas_y_router_cobra_tiempo(self):
        pieza = dict(descripcion="Estante", alto=800, ancho=300, cantidad=15)
        plano = calcular_resultado([pieza], 1830, 2600, 4, 10, "agregar", .45, 0, False, vertical=True)
        sierra = calculos.servicio_corte(plano, "vertical", {})
        self.assertEqual(sierra, {"cortes": 17})
        producto, linea = odoo_client._linea_corte(dict(tipo_corte="vertical", servicio_corte=sierra))
        self.assertEqual(producto, config.ODOO_PRODUCT_CORTE_ID)
        self.assertEqual(linea["product_uom_qty"] * 800, 13600)

        router = calcular_resultado([pieza], 1830, 2600, 4, 10, "agregar", .45, 0, False)
        self.assertIsNone(calculos.servicio_corte(router, "router", {}))
        maquina = {"router_pasadas": 2, "router_avance_mm_min": 2200}
        cnc = calculos.servicio_corte(router, "router", maquina)
        self.assertAlmostEqual(cnc["minutos"], 30)
        producto, linea = odoo_client._linea_corte(dict(tipo_corte="router", servicio_corte=cnc))
        self.assertEqual(producto, config.ODOO_PRODUCT_CNC_ID)
        self.assertEqual(linea["product_uom_qty"] * linea["price_unit"], 42500)
        self.assertIsNone(calculos.total_servicios([cnc, None]))
        self.assertEqual(calculos.total_servicios([cnc, cnc])["importe"], 85000)

    def test_plano_mixto(self):
        rect = dict(puntos=[[0, 0], [500, 0], [1000, 0], [1000, 500], [0, 500]])
        hueco = dict(hueco=True, puntos=[[50, 50], [150, 50], [150, 150], [50, 150]])
        piezas = [dict(descripcion="Base", alto=1000, ancho=500, cantidad=1, forma=f)
                  for f in (None, {"contornos": [rect]}, {"contornos": [rect, hueco]})]
        plano = calcular_resultado(piezas, 1800, 2600, 3, 0, "agregar", 1, 0, False)
        r = servicios_corte(plano)
        self.assertEqual((r["piezas_rectas"], r["piezas_cnc"]), (2, 1))
        self.assertAlmostEqual(r["metros_cnc"], 3.4)
        # La primera pieza abre la tira y la segunda aprovecha el mismo corte.
        self.assertEqual(r["cortes_rectos"], 3)
        self.assertEqual(sum(p.cortes for p in plano.placas), 4)

    def test_redondeada_y_entrante(self):
        for puntos in ([[0,0],[90,0],[97,3],[100,10],[100,50],[0,50]],
                       [[0,0],[100,0],[100,25],[50,25],[50,50],[0,50]]):
            self.assertTrue(formas.requiere_cnc({"contornos": [dict(puntos=puntos)]}))

    def test_cnc_repite_contorno_y_calado_por_pieza_y_pasada(self):
        forma = {"contornos": [
            {"puntos": [(0, 0), (1000, 0), (1000, 500), (0, 500), (0, 0)]},
            {"hueco": True, "puntos": [(50, 50), (300, 50), (300, 300), (50, 300), (50, 50)]},
        ]}
        metros = metros_corte([dict(forma=forma, cantidad=2)])
        r = estimar_cnc(metros, pasadas=3, avance_mm_min=2000)
        self.assertEqual(r, dict(recorrido_m=24, minutos=12, importe=17000, tarifa_hora=85000))

    def test_cnc_no_admite_parametros_invalidos(self):
        for pasadas, avance in [(0, 1000), (1.5, 1000), (2, 0), (2, float("nan"))]:
            with self.assertRaises(ValueError):
                estimar_cnc(1, pasadas=pasadas, avance_mm_min=avance)

    @patch("optimizador.servicio._preview_png_base64", return_value="")
    def test_cortes_y_canto_por_material(self, _preview):
        pieza = dict(descripcion="Estante", alto=1000, ancho=500, cantidad=1,
                     canto_1=True, canto_3=True)
        plano = calcular_resultado([pieza], 1800, 2600, 3, 0, "descontar", 1, 0, False)
        resumen = resumen_de_grupos([("A", plano), ("B", plano)])
        self.assertEqual(resumen["grupos"][0]["cantidad_cortes"], 2)
        self.assertEqual(resumen["cantidad_cortes"], 4)
        self.assertEqual(resumen["metros_canto"], 3)
