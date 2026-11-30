"""La página interna del pedido: el plano (gráfico y descargas) siempre está a
la vista y el selector nunca cambia solo el material del pedido."""

import re
import sys
import pathlib
import unittest
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import main
from test_acceso_cliente import BaseEnMemoria

SIN_ODOO = [{"id": None, "nombre": "MDF"}, {"id": None, "nombre": "Acrilico"}]
PROPIOS = [{"id": 3, "nombre": "MDF 15"}]


class DetalleInterno(unittest.TestCase):

    def setUp(self):
        self.base = BaseEnMemoria()
        self.materiales = (SIN_ODOO, PROPIOS)

        async def materiales():
            return self.materiales

        async def sin_medida(_id):
            return None

        for nombre in ("obtener_solicitud", "obtener_material_manual", "obtener_configuracion_maquina",
                       "guardar_plano_generado", "obtener_plano_resumen", "obtener_plano_archivos",
                       "obtener_plano_imagenes"):
            self._reemplazar(main.db, nombre, getattr(self.base, nombre))
        self._reemplazar(main.db, "obtener_medida_material", sin_medida)
        self._reemplazar(main, "_materiales_para_panel", materiales)
        self._reemplazar(main, "_empresa_para_pdf", mock.AsyncMock(return_value={}))
        self.client = TestClient(main.app)

    def _reemplazar(self, objeto, nombre, valor):
        p = mock.patch.object(objeto, nombre, valor)
        p.start()
        self.addCleanup(p.stop)

    def pagina(self):
        res = self.client.get("/dashboard/solicitudes/7")
        self.assertEqual(res.status_code, 200)
        return res.text

    def descargas_visibles(self, html):
        # Siempre están en la página; sin plano calculado van deshabilitadas.
        enlaces = re.findall(r'<a class="([^"]*descarga-plano[^"]*)" href="[^"]*/plano/(\w+)"', html)
        self.assertEqual([tipo for _, tipo in enlaces], ["dxf", "pdf", "etiquetas"])
        return not any("disabled" in clases.split() for clases, _ in enlaces)

    def calcular(self):
        self.assertEqual(self.client.post("/dashboard/solicitudes/7/plano").status_code, 200)

    def opcion_elegida(self, html):
        select = re.search(r'<select[^>]*id="material".*?</select>', html, re.S).group(0)
        elegidas = re.findall(r"<option([^>]*\bselected\b[^>]*)>([^<]*)", select)
        self.assertEqual(len(elegidas), 1, elegidas)
        return elegidas[0]

    # ---------------------------------------------------------------- plano

    def test_con_plano_se_ve_el_dxf_y_el_grafico(self):
        self.calcular()
        self.assertTrue(self.descargas_visibles(self.pagina()))
        placas = self.client.get("/dashboard/solicitudes/7/plano").json()["placas"]
        self.assertTrue(placas and all(p["imagen_base64"] for p in placas))

    def test_si_el_material_pierde_la_medida_el_dxf_sigue_disponible(self):
        self.calcular()
        self.base.manual = None
        html = self.pagina()
        self.assertTrue(self.descargas_visibles(html))
        self.assertIn('id="planoNoCalculable"', html)
        self.assertIn("fetch('/dashboard/solicitudes/7/plano')", html)
        self.assertEqual(self.client.get("/dashboard/solicitudes/7/plano/dxf").status_code, 200)

    def test_sin_plano_se_calcula_solo_y_el_csv_ya_se_puede_bajar(self):
        html = self.pagina()
        self.assertIn("calcularPlano(7, true);", html)
        self.assertFalse(self.descargas_visibles(html))
        self.assertIn('href="/solicitudes/7/csv"', html)

    def test_con_plano_aunque_sea_viejo_no_se_recalcula_solo(self):
        self.calcular()
        self.base.solicitud["cortes"][0]["cantidad"] = 5
        html = self.pagina()
        self.assertNotIn("calcularPlano(7, true);", html)
        self.assertIn('id="planoDesactualizado"', html)

    def test_cancelado_no_se_calcula_solo(self):
        self.base.solicitud["estado"] = "cancelada"
        self.assertNotIn("calcularPlano(7, true);", self.pagina())

    def test_calculo_automatico_nunca_reemplaza_un_plano(self):
        ruta = "/dashboard/solicitudes/7/plano?solo_si_falta=true"
        primero = self.client.post(ruta).json()
        self.base.solicitud["cortes"][0]["cantidad"] = 5
        self.assertEqual(self.client.post(ruta).json()["total_piezas"], primero["total_piezas"])
        self.assertEqual(self.base.guardados, 1)
        self.calcular()  # el botón sí recalcula
        self.assertEqual(self.base.guardados, 2)

    def test_el_historial_no_esta_en_el_pedido(self):
        html = self.pagina()
        self.assertNotIn("Pedidos anteriores", html)
        self.assertIn('href="/dashboard/historial?pedido=7"', html)

    def test_placa_del_cliente_explica_por_que_no_hay_plano(self):
        self.base.solicitud["con_material"] = 0
        html = self.pagina()
        self.assertIn("El cliente trae su placa", html)
        self.assertRegex(html, r'id="btnCalcularPlano" disabled')

    # ------------------------------------------------------------- material

    def test_material_de_odoo_se_conserva_si_odoo_no_responde(self):
        self.base.solicitud.update(material="MDF 18 Odoo", material_id=501, material_manual_id=None)
        atributos, texto = self.opcion_elegida(self.pagina())
        self.assertIn('data-id="501"', atributos)
        self.assertIn('value="MDF 18 Odoo"', atributos)
        self.assertIn("fuera de la lista", texto)

    def test_material_propio_deshabilitado_se_conserva(self):
        self.materiales = (SIN_ODOO, [])
        atributos, _ = self.opcion_elegida(self.pagina())
        self.assertIn('data-manual-id="3"', atributos)

    def test_material_propio_en_la_lista(self):
        atributos, texto = self.opcion_elegida(self.pagina())
        self.assertIn('data-manual-id="3"', atributos)
        self.assertEqual(texto, "MDF 15")

    def test_material_por_nombre_no_se_confunde_con_otro_sin_id(self):
        self.base.solicitud.update(material="MDF", material_id=None, material_manual_id=None)
        self.assertEqual(self.opcion_elegida(self.pagina())[1], "MDF")

    def test_material_por_nombre_fuera_de_la_lista(self):
        self.base.solicitud.update(material="Chapa 20", material_id=None, material_manual_id=None)
        atributos, _ = self.opcion_elegida(self.pagina())
        self.assertIn('value="Chapa 20"', atributos)
        self.assertNotIn("data-", atributos)


class Historial(unittest.TestCase):

    def setUp(self):
        def pedido(id_, contacto, telefono):
            return {**BaseEnMemoria().solicitud, "id": id_, "contacto": contacto, "telefono": telefono}

        async def listar():
            return [pedido(3, "Ana Pérez", "379 4-123456"), pedido(2, "Luis", "111"),
                    pedido(1, "Ana P.", "3794123456")]

        p = mock.patch.object(main.db, "listar_solicitudes", listar)
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def pedidos(self, **params):
        res = self.client.get("/dashboard/historial", params=params)
        self.assertEqual(res.status_code, 200)
        return re.findall(r'href="/dashboard/solicitudes/(\d+)"', res.text)

    def test_muestra_todos(self):
        self.assertEqual(self.pedidos(), ["3", "2", "1"])

    def test_un_cliente_aunque_el_telefono_este_escrito_distinto(self):
        self.assertEqual(self.pedidos(pedido=1), ["3", "1"])

    def test_pedido_inexistente(self):
        self.assertEqual(self.client.get("/dashboard/historial?pedido=99").status_code, 404)


if __name__ == "__main__":
    unittest.main()
