"""El panel de producción: qué muestra cada tarjeta y qué acciones tiene cada estado."""

import html
import re
import sys
import pathlib
import unittest
from datetime import datetime, timezone
from unittest import mock

from fastapi.testclient import TestClient

sys.path.insert(0, str(pathlib.Path(__file__).parent))

import main
from test_acceso_cliente import BaseEnMemoria

VER_DETALLE = ("Ver detalle", "/dashboard/solicitudes/222")
CANCELAR = ("Cancelar", "cancelarSolicitud(222)")


class PanelDeProduccion(unittest.TestCase):

    def setUp(self):
        self.pedidos = []

        async def listar():
            return [dict(p) for p in self.pedidos]

        p = mock.patch.object(main.db, "listar_solicitudes", listar)
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def agregar(self, **datos):
        self.pedidos.append({**BaseEnMemoria().solicitud, "id": 222, "motivo_cancelacion": None, **datos})

    def columnas(self):
        """{estado: html de su columna}, en el orden en que aparecen."""
        res = self.client.get("/dashboard")
        self.assertEqual(res.status_code, 200)
        partes = re.split(r'<section class="kanban-col estado-(\w+)"', res.text)
        return {k: v.split("</section>")[0] for k, v in zip(partes[1::2], partes[2::2])}

    def acciones(self, columna):
        """[(texto, enlace o evento)]. Todas llevan ícono, title y aria-label."""
        botones = re.findall(
            r'<(?:a|button) (?:href|type="button" onclick)="([^"]*)"\s+class="orden-accion [^"]*"[^>]*'
            r'title="([^"]*)" aria-label="([^"]*)">\s*<i class="fas fa-[\w-]+"', columna)
        self.assertEqual(len(botones), columna.count('class="orden-accion '))
        for _, texto, etiqueta in botones:
            self.assertEqual(etiqueta, f"{texto} #000222")
        return [(texto, html.unescape(destino)) for destino, texto, _ in botones]

    def titulo(self, **datos):
        self.pedidos.clear()
        self.agregar(**datos)
        return html.unescape(re.search(r'<h3 class="orden-titulo"><a [^>]+>(.*?)</a></h3>', self.columnas()["por_hacer"]).group(1))

    # ---------------------------------------------------------------- columnas y acciones

    def test_contadores_y_canceladas_al_final(self):
        for estado, etapa, cantidad in (("esperando_confirmacion_whatsapp", None, 1), ("confirmada", "por_hacer", 3),
                                        ("confirmada", "terminado", 2), ("cancelada", "en_proceso", 4)):
            for _ in range(cantidad):
                self.agregar(estado=estado, etapa_produccion=etapa)
        columnas = self.columnas()
        self.assertEqual(list(columnas), ["esperando", "por_hacer", "en_proceso", "terminado", "canceladas"])
        for clave, cantidad in zip(columnas, (1, 3, 0, 2, 4)):
            self.assertIn(f'<span class="kanban-contador">{cantidad}</span>', columnas[clave])
            self.assertEqual(columnas[clave].count('class="orden-card"'), cantidad)
            self.assertEqual("kanban-vacio" in columnas[clave], cantidad == 0)

    def test_canceladas_cerradas_al_entrar(self):
        self.agregar(estado="cancelada")
        panel = self.client.get("/dashboard").text
        self.assertRegex(panel, r'(?s)<details>\s*<summary[^>]*>.*?Canceladas \(1\)\s*</summary>'
                                r'\s*<section class="kanban-col estado-canceladas".*?</section>\s*</details>')

    def test_cada_estado_muestra_solo_sus_acciones(self):
        casos = {
            "esperando": ("esperando_confirmacion_whatsapp", None, [
                ("Confirmar", "confirmarSolicitud(222)"), CANCELAR]),
            "por_hacer": ("confirmada", "por_hacer", [
                ("Iniciar producción", "moverEtapa(222, 'en_proceso')"), CANCELAR]),
            "en_proceso": ("confirmada", "en_proceso", [
                ("Finalizar producción", "moverEtapa(222, 'terminado')"), CANCELAR]),
            "terminado": ("confirmada", "terminado", [
                VER_DETALLE, ("Descargar CSV", "/solicitudes/222/csv")]),
            "canceladas": ("cancelada", "en_proceso", [
                VER_DETALLE, ("Eliminar", "eliminarSolicitud(222)")]),
        }
        for clave, (estado, etapa, esperadas) in casos.items():
            with self.subTest(clave):
                self.pedidos.clear()
                self.agregar(estado=estado, etapa_produccion=etapa)
                columna = self.columnas()[clave]
                self.assertIn('<h3 class="orden-titulo"><a class="d-block" href="/dashboard/solicitudes/222">', columna)
                self.assertEqual(self.acciones(columna), esperadas)

    # ---------------------------------------------------------------- datos de la tarjeta

    def test_la_tarjeta_muestra_los_datos_reales_y_escapados(self):
        self.agregar(contacto="<b>Ana</b>", telefono="379 4123456", material="MDF 15 mm", fecha="2026-12-01")
        tarjeta = self.columnas()["por_hacer"]
        for texto in ("#000222", "Corte MDF 15 mm</a></h3>", "&lt;b&gt;Ana&lt;/b&gt;", "379 4123456",
                      "<span>MDF 15 mm</span>", "01/12/2026"):
            self.assertIn(texto, tarjeta)
        self.assertNotIn("<b>Ana</b>", tarjeta)

    def test_el_nombre_del_trabajo_es_el_titulo(self):
        self.assertEqual(self.titulo(titulo="Placard del dormitorio"), "Placard del dormitorio")
        self.assertEqual(self.titulo(titulo="Cartel", tipo_corte="laser"), "Cartel (láser)")
        # Sin nombre (o solo espacios) se arma con el material, como antes.
        self.assertEqual(self.titulo(titulo="   ", material="MDF 15 mm"), "Corte MDF 15 mm")

    def test_el_nombre_y_el_cliente_llevan_al_detalle(self):
        self.agregar(contacto="Ana", titulo="Placard")
        tarjeta = self.columnas()["por_hacer"]
        self.assertIn('<a class="d-block" href="/dashboard/solicitudes/222">Placard</a>', tarjeta)
        self.assertIn('<a href="/dashboard/solicitudes/222" class="orden-cliente orden-enlace">Ana</a>', tarjeta)

    def test_las_canceladas_muestran_el_motivo(self):
        self.agregar(estado="cancelada", motivo_cancelacion="Cambió de idea")
        self.agregar(estado="cancelada", motivo_cancelacion=None)
        columna = self.columnas()["canceladas"]
        self.assertIn("Cambió de idea", columna)
        self.assertIn("Sin motivo", columna)

    def test_titulo_con_el_material_sin_la_medida_de_la_placa(self):
        for material, esperado in {
            "MDF 15 mm": "Corte MDF 15 mm",
            "Chapa 20": "Corte Chapa 20",
            "MDF GRAFITO 18 MM 1830 X 2750": "Corte MDF GRAFITO 18 MM",
            "MDF 18 1830 X 2750 TXT 137-BLANCO TUNDRA": "Corte MDF 18 TXT 137-BLANCO TUNDRA",
            "MDF 1830 X 2750 MELAMINA": "Corte MDF MELAMINA",
            "FONDO FAPLAC 5.5 BLANCO 1.83 X 2.75": "Corte FONDO FAPLAC 5.5 BLANCO",
            "MDF TRUPAN 1.83 X 2.75 X 18 MM": "Corte MDF TRUPAN 18 MM",
            "ACRILICO  CRISTAL 1,22 m x 2,44 m 3 mm": "Corte ACRILICO CRISTAL 3 mm",
            "ACRILICO BLANCO 1,22 m x 2,44m 2.4 mm": "Corte ACRILICO BLANCO 2.4 mm",
            "MDF 5.5 x 1.83 x 2.75": "Corte MDF 5.5",
            "MDF 18 mm x 1830 x 2750 mm": "Corte MDF 18 mm",
            "1220x2440": "Corte 1220x2440",  # sin otra cosa que mostrar, queda el nombre
            None: "Corte",
        }.items():
            with self.subTest(material):
                self.assertEqual(self.titulo(material=material), esperado)

    def test_titulo_con_laser_y_con_placa_del_cliente(self):
        self.assertEqual(self.titulo(tipo_corte="laser", material="Chapa 20"), "Corte láser Chapa 20")
        self.assertEqual(self.titulo(con_material=0, material=None), "Corte en placa del cliente")
        self.assertEqual(self.titulo(con_material=0, material="MDF Blanco 18 1830 X 2750"),
                         "Corte MDF Blanco 18 en placa del cliente")
        self.assertIn("<span>MDF Blanco 18 1830 X 2750 (placa del cliente)</span>", self.columnas()["por_hacer"])

    def test_sin_fecha_se_usa_el_dia_de_carga_en_hora_argentina(self):
        # 1 de diciembre a la 01:30 UTC todavía es 30 de noviembre en Argentina.
        self.agregar(fecha=None, creado_en=datetime(2026, 12, 1, 1, 30, tzinfo=timezone.utc))
        self.assertIn("<span>30/11/2026</span>", self.columnas()["por_hacer"])

    def test_una_fecha_escrita_de_otra_forma_se_muestra_como_esta(self):
        self.agregar(fecha="a convenir")
        self.assertIn("<span>a convenir</span>", self.columnas()["por_hacer"])


class NombreDelTrabajo(unittest.TestCase):
    """El nombre del trabajo es opcional: se guarda sin espacios de más y
    cortado a 80 caracteres."""

    def test_se_limpia_y_se_corta(self):
        from models import SolicitudCorteIn, SolicitudCorteUpdate, TITULO_MAX
        datos = SolicitudCorteIn(contacto="Ana", telefono="1", titulo="  Placard   del dormitorio ")
        self.assertEqual(datos.titulo, "Placard del dormitorio")
        self.assertEqual(len(SolicitudCorteIn(contacto="Ana", telefono="1", titulo="x" * 200).titulo), TITULO_MAX)
        self.assertIsNone(SolicitudCorteIn(contacto="Ana", telefono="1").titulo)
        # Al editar, vacío borra el nombre y None no lo toca.
        self.assertEqual(SolicitudCorteUpdate(titulo="   ").titulo, "")
        self.assertIsNone(SolicitudCorteUpdate().titulo)


if __name__ == "__main__":
    unittest.main()
