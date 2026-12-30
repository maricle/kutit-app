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


class PaginaInterna(unittest.TestCase):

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

    def avisa_que_es_viejo(self, html):
        self.assertIn('id="planoDesactualizado"', html)
        return 'id="planoDesactualizado" hidden' not in html

    def calcular(self):
        self.assertEqual(self.client.post("/dashboard/solicitudes/7/plano").status_code, 200)

    def opcion_elegida(self, html):
        select = re.search(r'<select[^>]*id="material".*?</select>', html, re.S).group(0)
        elegidas = re.findall(r"<option([^>]*\bselected\b[^>]*)>([^<]*)", select)
        self.assertEqual(len(elegidas), 1, elegidas)
        return elegidas[0]


class DetalleInterno(PaginaInterna):
    def test_sierra_coinciden_cliente_y_orden(self):
        self.base.manual = {"ancho": 1830, "largo": 2600, "tiene_veta": 0}
        cortes = [dict(descripcion="Estante", alto=800, ancho=300, cantidad=15)]
        self.base.solicitud.update(tipo_corte="vertical", con_material=False, cortes=cortes)
        publico = self.client.post("/distribucion", json=dict(
            ancho_placa=1830, largo_placa=2600, cortes=cortes)).json()
        self.calcular()
        ruta = "/dashboard/solicitudes/7/plano"
        taller = self.client.get(ruta).json()
        pasos = taller["seccionadora"][0]["pasos"]
        self.assertEqual(len(pasos), 17)
        for plano in (publico, taller):
            self.assertEqual(plano["cantidad_cortes"], len(pasos))
            self.assertIn("2580 × 1810", plano["placas"][0]["medida_sierra"])
            self.assertEqual(plano["metros_corte"], sum(p["recorrido"] for p in pasos) / 1000)
        self.assertTrue(self.client.get(ruta + "/pdf?imprimir=true").content.startswith(b"%PDF"))

    def test_impresion_y_cam(self):
        import io
        import ezdxf
        self.calcular()
        ruta = "/dashboard/solicitudes/7/plano/"
        self.assertIn("PDF operativo", self.pagina())
        pdf = self.client.get(ruta + "pdf?imprimir=true")
        self.assertTrue(pdf.headers["content-disposition"].startswith("inline"))
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertIn("orden-000007-operativo.pdf", pdf.headers["content-disposition"])
        import zipfile
        with zipfile.ZipFile(io.BytesIO(self.client.get(ruta+"dxf").content)) as z:
            self.assertTrue(all("orden-000007-" in n for n in z.namelist()))
        cam = self.client.get(ruta + "dxf?maquina=true")
        self.assertEqual(cam.status_code, 200)
        doc = ezdxf.read(io.StringIO(cam.content.decode()))
        self.assertTrue(len(doc.modelspace()))
        for e in doc.modelspace():
            self.assertTrue(e.closed)
            self.assertIn(e.dxf.layer, ("PIEZAS", "CONTORNO", "CALADOS"))
        self.base.solicitud["cortes"][0]["cantidad"] += 1
        self.assertEqual(self.client.get(ruta + "dxf?maquina=true").status_code, 409)

    def test_seccionadora_interna(self):
        self.base.solicitud["cortes"][0]["forma"] = None
        self.calcular()
        datos = self.client.get("/dashboard/solicitudes/7/plano").json()
        pasos = datos["seccionadora"][0]["pasos"]
        self.assertEqual(pasos[0]["tipo"], "Primario")
        self.assertEqual(pasos[1]["tipo"], "Secundario")
        self.assertEqual(pasos[1]["origen"], pasos[0]["primera"])
        self.assertEqual({p["medida"] for p in pasos}, {770, 1000})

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
        self.assertIn('pedirJson(`/dashboard/solicitudes/${ID}/plano`)', html)
        self.assertEqual(self.client.get("/dashboard/solicitudes/7/plano/dxf").status_code, 200)

    def test_sin_plano_se_calcula_solo_y_el_csv_ya_se_puede_bajar(self):
        html = self.pagina()
        self.assertIn("automatico: true", html)
        self.assertFalse(self.descargas_visibles(html))
        self.assertIn('href="/solicitudes/7/csv"', html)

    def test_con_plano_aunque_sea_viejo_no_se_recalcula_solo(self):
        self.calcular()
        self.base.solicitud["cortes"][0]["cantidad"] = 5
        html = self.pagina()
        self.assertNotIn("automatico: true", html)
        self.assertTrue(self.avisa_que_es_viejo(html))

    def test_la_pagina_dice_si_el_plano_guardado_esta_al_dia(self):
        self.calcular()
        html = self.pagina()
        self.assertFalse(self.avisa_que_es_viejo(html))
        self.assertRegex(html, r'plano: \{"alDia": true, "placas": \d+\}')
        self.base.solicitud["cortes"][0]["cantidad"] = 5
        html = self.pagina()
        self.assertTrue(self.avisa_que_es_viejo(html))
        self.assertIn('"alDia": false', html)

    def test_cortes_y_diagrama_en_la_misma_pantalla(self):
        html = self.pagina()
        self.assertIn('id="tablaLineas"', html)
        self.assertIn('id="panelDiagramas"', html)
        self.assertNotIn('role="tablist"', html)  # ya no hay solapas
        self.assertIn('id="btnActualizarPlano"', html)
        self.assertIn("bloqueada: BLOQUEADA", html)
        self.assertIn("const BLOQUEADA = false;", html)

    def test_terminado_no_tiene_vista_previa_ni_botones_de_guardar(self):
        self.base.solicitud["etapa_produccion"] = "terminado"
        html = self.pagina()
        self.assertIn("const BLOQUEADA = true;", html)
        self.assertNotIn('id="btnGuardar"', html)
        self.assertNotIn('id="btnActualizarPlano"', html)

    def test_cancelado_no_se_calcula_solo(self):
        self.base.solicitud["estado"] = "cancelada"
        self.assertNotIn("automatico: true", self.pagina())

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

    def test_placa_del_cliente_se_calcula_con_el_material_elegido(self):
        # El cliente trae su placa, pero igual se eligió cuál es (MDF 15):
        # su medida alcanza para calcular el plano.
        self.base.solicitud["con_material"] = 0
        html = self.pagina()
        self.assertNotIn('id="planoNoCalculable"', html)
        self.assertIn("automatico: true", html)
        self.assertIn("MDF 15", self.opcion_elegida(html)[1])
        self.calcular()

    def test_placa_del_cliente_sin_material_pide_elegirlo(self):
        self.base.solicitud.update(con_material=0, material=None, material_manual_id=None)
        self.materiales = (SIN_ODOO, [])
        html = self.pagina()
        self.assertIn("El pedido no tiene material elegido", html)
        res = self.client.post("/dashboard/solicitudes/7/plano")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Elegí el material", res.json()["detail"])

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


class TipoDeCorte(PaginaInterna):
    """Placa de 1220 x 2440 y piezas de 2020 x 400: con el láser (0,2 mm de
    corte y de margen) entran 3 por placa; con la router de estas pruebas (6 mm y
    10 de margen), 2."""

    def setUp(self):
        super().setUp()
        self.base.manual = {"ancho": 1220, "largo": 2440, "tiene_veta": 0}
        self.cortes = [{"descripcion": "Pieza", "cantidad": 12, "alto": 2020, "ancho": 400}]

    def calcular_sin_guardar(self, **cambios):
        return self.client.post("/dashboard/calcular-cortes", json={
            "material": "MDF 15", "material_manual_id": 3, "tipo_corte": "laser", "cortes": self.cortes, **cambios})

    def piezas_por_placa(self, res):
        self.assertEqual(res.status_code, 200, res.text)
        return [p["piezas"] for p in res.json()["placas"]]

    def test_laser_entran_3_por_placa(self):
        res = self.calcular_sin_guardar()
        self.assertEqual(self.piezas_por_placa(res), [3, 3, 3, 3])
        self.assertEqual([res.json()[k] for k in ("tipo_corte_nombre", "corte_mm", "margen_mm")], ["Láser", 0.2, 0.2])
        self.assertTrue(all(p["imagen_base64"] for p in res.json()["placas"]))

    def test_router_usa_sus_propios_valores(self):
        self.assertEqual(self.piezas_por_placa(self.calcular_sin_guardar(tipo_corte="router")), [2] * 6)

    def test_misma_distribucion_publica_e_interna(self):
        datos = dict(ancho_placa=1220, largo_placa=2440, material_manual_id=3, cortes=self.cortes)
        for tipo in ("vertical", "router"):
            publico = self.client.post("/distribucion", json=datos if tipo == "vertical" else dict(datos, tipo_corte=tipo))
            taller = self.calcular_sin_guardar(tipo_corte=tipo)
            self.assertEqual(publico.status_code, 200)
            self.assertEqual(publico.json()["tipo_corte"], tipo)
            self.assertEqual(self.piezas_por_placa(publico), self.piezas_por_placa(taller))
            self.assertEqual(taller.json()["corte_mm"], 4 if tipo == "vertical" else 6)
        self.assertEqual(self.client.post("/distribucion", json=dict(datos, tipo_corte="laser")).status_code, 422)

    def test_calcular_una_solicitud_nueva_no_guarda_ni_pasa_por_odoo(self):
        with mock.patch.object(main.db, "crear_solicitud") as crear, \
                mock.patch.object(main.odoo_client, "crear_presupuesto") as odoo:
            self.assertEqual(self.calcular_sin_guardar().status_code, 200)
        crear.assert_not_called()
        odoo.assert_not_called()
        self.assertEqual(self.base.guardados, 0)

    def test_la_vista_previa_usa_el_espesor_de_canto_del_pedido(self):
        original = main.optimizador.calcular_resultado
        recibidos = []

        def calcular(*args, **kwargs):
            recibidos.append(kwargs["espesor_canto_mm"])
            return original(*args, **kwargs)

        with mock.patch.object(main.optimizador, "calcular_resultado", calcular):
            self.assertEqual(self.calcular_sin_guardar(espesor_canto_mm=2).status_code, 200)
            self.assertEqual(self.calcular_sin_guardar().status_code, 200)
        self.assertEqual(recibidos[0], 2.0)
        self.assertNotEqual(recibidos[1], 2.0)  # vacío = el de Configuración
        self.assertEqual(self.calcular_sin_guardar(espesor_canto_mm=-1).status_code, 422)

    def test_hay_que_elegir_un_tipo_de_corte_valido(self):
        for tipo in (None, "", "sierra"):
            self.assertEqual(self.calcular_sin_guardar(tipo_corte=tipo).status_code, 422)

    def test_sin_medida_dice_que_material_falta(self):
        self.base.manual = None
        res = self.calcular_sin_guardar()
        self.assertEqual(res.status_code, 400)
        self.assertIn("MDF 15", res.json()["detail"])

    def test_una_pieza_que_no_entra_se_avisa_una_vez_por_fila(self):
        res = self.calcular_sin_guardar(cortes=[
            {"descripcion": "Larga", "cantidad": 50, "alto": 9000, "ancho": 400},
            {"descripcion": "Bien", "cantidad": 5, "alto": 500, "ancho": 400},
            {"descripcion": "Ancha", "cantidad": 30, "alto": 2000, "ancho": 1500}])
        self.assertEqual(res.status_code, 400)
        lineas = [l for l in res.json()["detail"].splitlines() if "Fila" in l]
        self.assertEqual(len(lineas), 2)
        self.assertIn("Larga: 9000 x 400", lineas[0])
        self.assertIn("Ancha: 2000 x 1500", lineas[1])

    def test_cambiar_el_tipo_desactualiza_el_plano(self):
        self.calcular()
        self.base.solicitud["tipo_corte"] = "laser"
        self.assertTrue(self.avisa_que_es_viejo(self.pagina()))

    def test_nueva_solicitud_empieza_con_mdf_blanco_y_vertical(self):
        self.materiales = (SIN_ODOO, PROPIOS + [{"id": 4, "nombre": "MDF Blanco 18 1830 x 2750"}])
        html = self.client.get("/dashboard/solicitudes/nueva").text
        self.assertEqual(self.opcion_elegida(html)[1], "MDF Blanco 18 1830 x 2750")
        self.assertRegex(html, r'<option value="vertical"\s+selected>Sierra vertical</option>')
        self.assertNotIn("Elegí el tipo…", html)
        self.assertIn('id="panelDiagramas"', html)  # el diagrama está siempre a la vista
        self.assertNotIn("solapaDiagramas", html)
        self.assertNotIn("descarga-plano", html)
        self.assertNotIn('id="btnCalcular"', html)  # se calcula solo

    def test_el_formulario_publico_permite_vertical_o_router(self):
        recibido = {}

        async def crear(datos, cliente_id=None):
            recibido["tipo"] = datos.tipo_corte
            return 7

        with mock.patch.object(main, "_crear_solicitud", crear):
            pedido = dict(contacto="Ana", telefono="1", cortes=self.cortes)
            for tipo in ("vertical", "router"):
                res = self.client.post("/solicitudes", json=dict(pedido, tipo_corte=tipo))
                self.assertEqual(res.status_code, 200)
                self.assertEqual(recibido["tipo"], tipo)
            self.assertEqual(self.client.post("/solicitudes", json=dict(pedido, tipo_corte="laser")).status_code, 422)

    def test_placa_del_cliente_sin_material_queda_en_mdf_blanco(self):
        self.materiales = (SIN_ODOO, PROPIOS + [{"id": 4, "nombre": "MDF Blanco 18"}])
        recibido = {}

        async def crear(datos, cliente_id=None):
            recibido["datos"] = datos
            return 7

        with mock.patch.object(main.db, "crear_solicitud", crear), \
                mock.patch.object(main.odoo_client, "crear_presupuesto", return_value=None):
            res = self.client.post("/solicitudes", json={
                "contacto": "Ana", "telefono": "1", "con_material": False, "material": None, "cortes": self.cortes})
        self.assertEqual(res.status_code, 200, res.text)
        datos = recibido["datos"]
        self.assertFalse(datos.con_material)
        self.assertEqual((datos.material, datos.material_manual_id, datos.tipo_corte),
                         ("MDF Blanco 18", 4, main.TipoCorte.vertical))

    def test_material_elegido_no_se_reemplaza(self):
        recibido = {}

        async def crear(datos, cliente_id=None):
            recibido["datos"] = datos
            return 7

        with mock.patch.object(main.db, "crear_solicitud", crear), \
                mock.patch.object(main.odoo_client, "crear_presupuesto", return_value=None):
            self.client.post("/solicitudes", json={
                "contacto": "Ana", "telefono": "1", "con_material": False,
                "material": "MDF 15", "material_manual_id": 3, "cortes": self.cortes})
        self.assertEqual(recibido["datos"].material_manual_id, 3)


class MaterialPorDefecto(unittest.TestCase):

    def opcion(self, nombre):
        return {"nombre": nombre, "id": None, "manual_id": None}

    def test_prefiere_mdf_blanco_y_si_no_cualquier_mdf(self):
        def elegir(*nombres):
            return (main.material_por_defecto([self.opcion(n) for n in nombres]) or {}).get("nombre")
        self.assertEqual(elegir("Acrílico", "MDF Crudo 18", "MDF BLANCO 18 1830 X 2750"), "MDF BLANCO 18 1830 X 2750")
        self.assertEqual(elegir("Acrílico", "MDF Crudo 18"), "MDF Crudo 18")
        self.assertIsNone(elegir("Acrílico"))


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
        # Cada fila enlaza el detalle dos veces (el trabajo y "Ver").
        return list(dict.fromkeys(re.findall(r'href="/dashboard/solicitudes/(\d+)"', res.text)))

    def test_muestra_todos(self):
        self.assertEqual(self.pedidos(), ["3", "2", "1"])

    def test_un_cliente_aunque_el_telefono_este_escrito_distinto(self):
        self.assertEqual(self.pedidos(pedido=1), ["3", "1"])

    def test_pedido_inexistente(self):
        self.assertEqual(self.client.get("/dashboard/historial?pedido=99").status_code, 404)


if __name__ == "__main__":
    unittest.main()
