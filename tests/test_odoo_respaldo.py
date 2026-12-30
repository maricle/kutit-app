"""Odoo nunca rompe el formulario ni el panel.

- Cualquier falla de conexión con Odoo (redirección, caída, demora, respuesta
  rara, rechazo) llega como OdooError, que todas las páginas ya manejan.
- El formulario y el panel leen la última lista guardada de Odoo; una tarea
  de fondo la actualiza, y si Odoo falla queda la última buena.
"""

import asyncio
import copy
import http.client
import unittest
import xmlrpc.client
from datetime import datetime, timezone
from unittest import mock
from xml.parsers.expat import ExpatError

from fastapi.testclient import TestClient

import cache_odoo
import config
import db
import main
import odoo_client

ODOO_DE_PRUEBA = {
    "ODOO_URL": "https://ejemplo.odoo.com",
    "ODOO_DB": "base-de-prueba",
    "ODOO_USERNAME": "kutit@example.com",
    "ODOO_API_KEY": "clave-de-prueba",
}

MATERIALES_ODOO = [
    {"id": 11, "nombre": "MDF 18 mm blanco", "precio": 52000.0},
    {"id": 12, "nombre": "Acrílico 3 mm", "precio": 61000.0},
]


class ProxyFalso:
    """Ocupa el lugar de xmlrpc.client.ServerProxy. `responder(metodo, args)`
    devuelve el resultado de cada llamada, o una excepción para lanzarla."""

    def __init__(self, responder):
        self.responder = responder
        self.transportes = []

    def __call__(self, url, transport=None):
        self.transportes.append(transport)
        return self

    def __getattr__(self, nombre):
        def metodo(*args):
            resultado = self.responder(nombre, args)
            if isinstance(resultado, BaseException):
                raise resultado
            return resultado
        return metodo


class ErroresDeConexion(unittest.TestCase):
    def setUp(self):
        for nombre, valor in ODOO_DE_PRUEBA.items():
            p = mock.patch.object(config, nombre, valor)
            p.start()
            self.addCleanup(p.stop)

    def usar_proxy(self, responder):
        proxy = ProxyFalso(responder)
        p = mock.patch.object(odoo_client.xmlrpc.client, "ServerProxy", proxy)
        p.start()
        self.addCleanup(p.stop)
        return proxy

    def error_al_conectar(self, error) -> odoo_client.OdooError:
        self.usar_proxy(lambda metodo, args: error)
        with self.assertRaises(odoo_client.OdooError) as ctx:
            odoo_client.listar_materiales()
        return ctx.exception

    def test_redireccion_dice_que_direccion_poner(self):
        # Lo que pasó con la actualización a Odoo 20: http:// redirige a https://.
        error = xmlrpc.client.ProtocolError(
            "ejemplo.odoo.com/xmlrpc/2/common", 302, "Found",
            {"Location": "https://ejemplo.odoo.com/xmlrpc/2/common"},
        )
        mensaje = str(self.error_al_conectar(error))
        self.assertIn("redirige", mensaje)
        self.assertIn("ODOO_URL a https://ejemplo.odoo.com", mensaje)

    def test_odoo_caido(self):
        mensaje = str(self.error_al_conectar(ConnectionRefusedError(111, "Connection refused")))
        self.assertIn("No se pudo conectar con Odoo", mensaje)

    def test_odoo_corta_la_conexion(self):
        self.error_al_conectar(http.client.RemoteDisconnected("Remote end closed connection"))

    def test_odoo_no_responde(self):
        mensaje = str(self.error_al_conectar(TimeoutError("timed out")))
        self.assertIn(f"no respondió en {odoo_client.TIMEOUT_SEG} segundos", mensaje)

    def test_respuesta_que_no_es_de_la_api(self):
        mensaje = str(self.error_al_conectar(ExpatError("syntax error: line 1, column 0")))
        self.assertIn("mantenimiento", mensaje)

    def test_error_http(self):
        error = xmlrpc.client.ProtocolError("ejemplo.odoo.com/xmlrpc/2/common", 503, "Service Unavailable", {})
        self.assertIn("HTTP 503", str(self.error_al_conectar(error)))

    def test_rechazo_de_odoo_es_odoo_rechazo_con_la_ultima_linea(self):
        falla = xmlrpc.client.Fault(2, "Traceback (most recent call last):\n  ...\n"
                                       "ValueError: Invalid field 'is_published' on model 'product.template'")
        self.usar_proxy(lambda metodo, args: 7 if metodo == "authenticate" else falla)
        with self.assertRaises(odoo_client.OdooRechazo) as ctx:
            odoo_client.listar_materiales()
        self.assertIn("Invalid field 'is_published'", str(ctx.exception))
        self.assertNotIn("Traceback", str(ctx.exception))

    def test_credenciales_rechazadas(self):
        self.usar_proxy(lambda metodo, args: False)
        with self.assertRaises(odoo_client.OdooError) as ctx:
            odoo_client.listar_materiales()
        self.assertIn("credenciales", str(ctx.exception))

    def test_presupuesto_con_odoo_caido_es_odoo_error(self):
        # _crear_solicitud atrapa OdooError: el pedido queda guardado sin presupuesto.
        self.usar_proxy(lambda metodo, args: ConnectionRefusedError(111, "Connection refused"))
        with self.assertRaises(odoo_client.OdooError):
            odoo_client.crear_presupuesto({"id": 1, "cortes": []})

    def test_cotizacion_borrada_en_odoo_vs_odoo_caido(self):
        falla = xmlrpc.client.Fault(2, "MissingError: Record does not exist or has been deleted.")
        self.usar_proxy(lambda metodo, args: falla)
        self.assertIsNone(odoo_client._estado_pedido_existente(odoo_client._proxy("object"), 7, 99))

        self.usar_proxy(lambda metodo, args: ConnectionRefusedError(111, "Connection refused"))
        with self.assertRaises(odoo_client.OdooError):
            odoo_client._estado_pedido_existente(odoo_client._proxy("object"), 7, 99)

    def test_cada_llamada_tiene_tiempo_limite(self):
        conexion = odoo_client._TransporteSeguro().make_connection("ejemplo.odoo.com")
        self.assertEqual(conexion.timeout, odoo_client.TIMEOUT_SEG)
        conexion = odoo_client._Transporte().make_connection("ejemplo.odoo.com")
        self.assertEqual(conexion.timeout, odoo_client.TIMEOUT_SEG)

    def test_usa_conexion_segura_si_la_direccion_es_https(self):
        proxy = self.usar_proxy(lambda metodo, args: 7 if metodo == "authenticate" else [])
        odoo_client.listar_materiales()
        self.assertTrue(all(isinstance(t, odoo_client._TransporteSeguro) for t in proxy.transportes))


class BaseDeListaGuardada:
    """La tabla cache_odoo y las listas locales, en memoria."""

    def __init__(self):
        self.filas = {}

    async def guardar_cache_odoo(self, clave, datos):
        ahora = datetime.now(timezone.utc)
        self.filas[clave] = {"datos": copy.deepcopy(datos), "actualizado_en": ahora,
                             "ultimo_intento": ahora, "error": None}

    async def anotar_error_cache_odoo(self, clave, error):
        fila = self.filas.setdefault(clave, {"datos": None, "actualizado_en": None})
        fila.update(ultimo_intento=datetime.now(timezone.utc), error=error[:500])

    async def obtener_cache_odoo(self, clave):
        fila = self.filas.get(clave)
        return copy.deepcopy(fila) if fila else None

    async def listar_medidas_materiales(self):
        return {}

    async def listar_materiales_manuales(self):
        return []


class ListaGuardada(unittest.TestCase):
    def setUp(self):
        self.base = BaseDeListaGuardada()
        for nombre in ("guardar_cache_odoo", "anotar_error_cache_odoo", "obtener_cache_odoo",
                       "listar_medidas_materiales", "listar_materiales_manuales"):
            p = mock.patch.object(db, nombre, getattr(self.base, nombre))
            p.start()
            self.addCleanup(p.stop)
        cache_odoo._candado = None
        self.odoo_materiales = lambda: copy.deepcopy(MATERIALES_ODOO)
        self.odoo_precios = lambda: {"corte": 1500.0, "canto": 900.0}
        for nombre, atributo in (("listar_materiales", "odoo_materiales"),
                                 ("obtener_precios_servicios", "odoo_precios")):
            p = mock.patch.object(odoo_client, nombre, lambda a=atributo: getattr(self, a)())
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def odoo_falla(self, error):
        def fallar():
            raise error
        self.odoo_materiales = self.odoo_precios = fallar

    def actualizar(self):
        return asyncio.run(cache_odoo.actualizar())

    def nombres(self):
        res = self.client.get("/materiales")
        self.assertEqual(res.status_code, 200)
        return [m["nombre"] for m in res.json()]

    def test_sin_lista_guardada_muestra_la_de_respaldo(self):
        self.assertEqual(self.nombres(), ["MDF", "Acrilico"])
        self.assertEqual(self.client.get("/precios").json(), {"corte": None, "canto": None})

    def test_el_formulario_no_espera_a_odoo(self):
        self.assertIsNone(self.actualizar())

        def no_llamar():
            raise AssertionError("el formulario no tiene que llamar a Odoo")
        self.odoo_materiales = self.odoo_precios = no_llamar

        self.assertEqual(self.nombres(), ["MDF 18 mm blanco", "Acrílico 3 mm"])
        self.assertEqual(self.client.get("/precios").json(), {"corte": 1500.0, "canto": 900.0})

    def test_si_odoo_falla_queda_la_ultima_lista_buena(self):
        self.actualizar()
        actualizado = self.base.filas[cache_odoo.MATERIALES]["actualizado_en"]
        self.odoo_falla(odoo_client.OdooError("Odoo redirige la conexión (HTTP 302)."))

        error = self.actualizar()

        self.assertIn("redirige", error)
        self.assertEqual(self.nombres(), ["MDF 18 mm blanco", "Acrílico 3 mm"])
        estado = asyncio.run(cache_odoo.estado())
        self.assertEqual(estado["actualizado_en"], actualizado)
        self.assertIn("redirige", estado["error"])

    def test_cuando_odoo_vuelve_se_borra_el_error_y_entra_lo_nuevo(self):
        self.odoo_falla(odoo_client.OdooError("No se pudo conectar con Odoo"))
        self.actualizar()
        self.odoo_materiales = lambda: [{"id": 13, "nombre": "MDF 15 mm crudo", "precio": 40000.0}]
        self.odoo_precios = lambda: {"corte": 1600.0, "canto": 950.0}

        self.assertIsNone(self.actualizar())

        self.assertEqual(self.nombres(), ["MDF 15 mm crudo"])
        self.assertIsNone(asyncio.run(cache_odoo.estado())["error"])

    def test_un_error_inesperado_no_corta_la_actualizacion(self):
        self.odoo_falla(ValueError("algo raro"))
        with self.assertLogs("kutit.cache_odoo", level="ERROR"):
            error = self.actualizar()
        self.assertIn("Error inesperado", error)

    def test_la_tarea_de_fondo_sigue_aunque_falle_una_vuelta(self):
        vueltas = []

        async def actualizar_falso():
            vueltas.append(1)
            if len(vueltas) == 1:
                raise RuntimeError("la base no responde")

        async def correr():
            tarea = asyncio.create_task(cache_odoo.actualizar_cada_tanto())
            await asyncio.sleep(0.2)
            tarea.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await tarea

        with mock.patch.object(cache_odoo, "actualizar", actualizar_falso), \
             mock.patch.object(cache_odoo, "INTERVALO_SEG", 0.01), \
             self.assertLogs("kutit.cache_odoo", level="ERROR"):
            asyncio.run(correr())
        self.assertGreaterEqual(len(vueltas), 2)

    def test_boton_actualizar_ahora(self):
        res = self.client.post("/dashboard/odoo/actualizar", follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(res.headers["location"], "/dashboard/precios?odoo=ok")
        pagina = self.client.get("/dashboard/precios?odoo=ok").text
        self.assertIn("se actualizó recién", pagina)
        self.assertIn("MDF 18 mm blanco", pagina)

        self.odoo_falla(odoo_client.OdooError("Odoo no respondió en 30 segundos."))
        res = self.client.post("/dashboard/odoo/actualizar", follow_redirects=False)
        self.assertEqual(res.headers["location"], "/dashboard/precios?odoo=error")
        pagina = self.client.get("/dashboard/precios?odoo=error").text
        self.assertIn("falló", pagina)
        self.assertIn("Odoo no respondió en 30 segundos.", pagina)
        self.assertIn("Mientras tanto se usa la última lista buena", pagina)
        self.assertIn("Actualizar ahora", pagina)

    def test_precios_sin_ninguna_lista_todavia(self):
        pagina = self.client.get("/dashboard/precios").text
        self.assertIn("Todavía no llegó ninguna lista de Odoo", pagina)


if __name__ == "__main__":
    unittest.main()
