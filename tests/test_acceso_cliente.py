"""Lo que puede ver y descargar el cliente desde su enlace privado.
La base se reemplaza por una en memoria: no hace falta Postgres."""

import copy
import unittest
from datetime import datetime, timezone
from unittest import mock

from fastapi.testclient import TestClient

import main

TOKEN = "clave-del-pedido-7"


class BaseEnMemoria:
    def __init__(self):
        self.solicitud = {
            "id": 7, "contacto": "Ana", "telefono": "1", "email": None, "fecha": None,
            "con_material": 1, "material": "MDF 15", "material_id": None, "material_manual_id": 3,
            "tipo_corte": "router",
            "estado": "confirmada", "etapa_produccion": "por_hacer", "espesor_canto_mm": None,
            "creado_en": datetime(2026, 11, 30, tzinfo=timezone.utc), "token_publico": TOKEN,
            "cortes": [{
                "descripcion": "Esquinero", "cantidad": 2, "alto": 1000, "ancho": 770,
                "canto_1": 0, "canto_2": 0, "canto_3": 0, "canto_4": 0, "rotar": 1,
                "material": None, "material_id": None, "material_manual_id": None,
                "forma": {"contornos": [{"hueco": False, "puntos": [
                    [0, 0], [1000, 0], [1000, 300], [300, 300], [300, 770], [0, 770]]}]},
            }],
        }
        self.manual = {"ancho": 1830, "largo": 2750, "tiene_veta": 0}
        self.plano = None
        self.guardados = 0

    async def obtener_solicitud(self, solicitud_id):
        return copy.deepcopy(self.solicitud) if solicitud_id == 7 else None

    async def obtener_material_manual(self, _id):
        return self.manual

    async def obtener_configuracion_maquina(self):
        return {"vertical_kerf_mm": 4, "vertical_margen_mm": 10, "kerf_mm": 6, "margen_mm": 10, "laser_kerf_mm": 0.2, "laser_margen_mm": 0.2, "modo_canto": "agregar",
                "espesor_canto_default_mm": 0.45, "canto_umbral_mm": 0}

    async def guardar_plano_generado(self, _id, resumen, dxf_zip, pdf, etiquetas_pdf, imagenes, huella,
                                     pdf_cliente):
        self.guardados += 1
        self.plano = {"resumen": resumen, "huella": huella, "imagenes": imagenes, "dxf_zip": dxf_zip,
                      "pdf": pdf, "pdf_cliente": pdf_cliente, "etiquetas_pdf": etiquetas_pdf, "generado_en": datetime.now(timezone.utc)}

    async def obtener_plano_resumen(self, _id):
        return self.plano

    async def obtener_plano_archivos(self, _id):
        return self.plano

    async def obtener_plano_imagenes(self, _id):
        return self.plano["imagenes"] if self.plano else []


class AccesoCliente(unittest.TestCase):

    def setUp(self):
        self.base = BaseEnMemoria()
        for nombre in ("obtener_solicitud", "obtener_material_manual", "obtener_configuracion_maquina",
                       "guardar_plano_generado", "obtener_plano_resumen", "obtener_plano_archivos",
                       "obtener_plano_imagenes"):
            p = mock.patch.object(main.db, nombre, getattr(self.base, nombre))
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(main, "_empresa_para_pdf", mock.AsyncMock(return_value={}))
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def ver(self, ruta, t=TOKEN):
        return self.client.get(f"/pedido/7{ruta}", params={"t": t} if t is not None else {})

    def test_ve_las_imagenes_y_descarga_el_pdf(self):
        data = self.ver("/plano").json()
        self.assertTrue(data["disponible"])
        self.assertEqual(data["total_piezas"], 2)
        self.assertTrue(all(p["imagen_base64"] for p in data["placas"]))
        self.assertEqual(self.ver("/plano/pdf").content[:4], b"%PDF")
        self.assertEqual(self.base.guardados, 1)  # se calcula una sola vez

    def test_el_pdf_del_cliente_no_trae_metricas_de_facturacion(self):
        from optimizador import pdf_export
        with mock.patch.object(pdf_export, "_detalle_piezas", wraps=pdf_export._detalle_piezas) as metricas:
            self.ver("/plano")
        self.assertEqual(metricas.call_count, 1)  # solo en el PDF interno
        self.assertEqual(self.ver("/plano/pdf").content, self.base.plano["pdf_cliente"])
        interno = self.client.get("/dashboard/solicitudes/7/plano/pdf").content
        self.assertEqual(interno, self.base.plano["pdf"])
        self.assertNotEqual(interno, self.base.plano["pdf_cliente"])

    def test_sin_clave_o_con_otra_no_accede(self):
        for t in (None, "", "otra", "clavé"):
            for ruta in ("/plano", "/plano/pdf"):
                self.assertEqual(self.ver(ruta, t).status_code, 404, (ruta, t))
        self.assertEqual(self.base.guardados, 0)

    def test_pedido_sin_clave_guardada_no_se_abre_con_clave_vacia(self):
        self.base.solicitud["token_publico"] = None
        self.assertEqual(self.ver("/plano", "").status_code, 404)

    def test_dxf_y_etiquetas_son_solo_internos(self):
        self.ver("/plano")
        for tipo in ("dxf", "etiquetas"):
            self.assertEqual(self.ver(f"/plano/{tipo}").status_code, 404)
            self.assertEqual(self.client.get(f"/dashboard/solicitudes/7/plano/{tipo}").status_code, 200)

    def test_plano_viejo_no_se_entrega_ni_se_pisa(self):
        self.ver("/plano")
        dxf_taller = self.base.plano["dxf_zip"]
        self.base.solicitud["cortes"][0]["cantidad"] = 5
        self.assertFalse(self.ver("/plano").json()["disponible"])
        self.assertEqual(self.ver("/plano/pdf").status_code, 409)
        self.assertIs(self.base.plano["dxf_zip"], dxf_taller)
        self.assertEqual(self.base.guardados, 1)

        # El personal lo recalcula y el cliente vuelve a verlo.
        self.assertEqual(self.client.post("/dashboard/solicitudes/7/plano").status_code, 200)
        self.assertEqual(self.ver("/plano").json()["total_piezas"], 5)

    def test_cambiar_estado_o_contacto_no_invalida_el_plano(self):
        self.ver("/plano")
        self.base.solicitud.update(etapa_produccion="terminado", telefono="2")
        self.assertTrue(self.ver("/plano").json()["disponible"])

    def test_material_sin_medida_no_muestra_detalles_internos(self):
        self.base.manual = None
        data = self.ver("/plano").json()
        self.assertFalse(data["disponible"])
        self.assertNotIn("configurada", data["motivo"])

    def test_pedido_cancelado(self):
        self.base.solicitud["estado"] = "cancelada"
        self.assertFalse(self.ver("/plano").json()["disponible"])
        self.assertEqual(self.ver("/plano/pdf").status_code, 409)

    def test_pagina_con_y_sin_clave(self):
        con = self.ver("").text
        self.assertIn(f"/pedido/7/plano/pdf?t={TOKEN}", con)
        self.assertNotIn("/plano/dxf", con)
        self.assertIn('class="forma-mini"', con)
        sin = self.ver("", None).text
        self.assertNotIn(TOKEN, sin)
        self.assertNotIn("/plano/pdf", sin)
        self.assertNotIn('class="forma-mini"', sin)


if __name__ == "__main__":
    unittest.main()
