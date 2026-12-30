"""Cuentas de clientes (correo y contraseña, o Google) y panel con la clave del
taller. La base se reemplaza por una en memoria y Google se simula."""

import base64
import copy
import json
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi.testclient import TestClient

import config
import cuentas
import main
import security

GOOGLE_ID = "id-de-prueba.apps.googleusercontent.com"
CLAVE_TALLER = "clave-del-taller-de-prueba"
CONFIG_ACTIVA = {
    "GOOGLE_CLIENT_ID": GOOGLE_ID, "GOOGLE_CLIENT_SECRET": "secreto-de-prueba",
    "SESSION_SECRET_PROPIO": "s" * 40, "SESSION_SECRET": "s" * 40,
    "PUBLIC_BASE_URL": "", "DASHBOARD_API_KEY": CLAVE_TALLER,
}


def _pedido(id_, token, cliente_id=None):
    return {"id": id_, "contacto": "Ana", "telefono": "3794000000", "email": None, "fecha": "2026-12-01",
            "con_material": 1, "material": "MDF 18 1830 X 2750", "material_id": None, "material_manual_id": None,
            "tipo_corte": "router", "estado": "confirmada", "etapa_produccion": "por_hacer",
            "espesor_canto_mm": None, "creado_en": datetime(2026, 12, 1, tzinfo=timezone.utc),
            "token_publico": token, "cliente_id": cliente_id, "cortes": []}


class BaseDeCuentas:
    """Lo mínimo de db.py que usan las cuentas."""

    def __init__(self):
        self.clientes = {}
        self.solicitudes = {7: _pedido(7, "clave-7"), 8: _pedido(8, "clave-8")}

    def _nuevo_id(self):
        return max(self.clientes, default=0) + 1

    async def crear_cliente(self, nombre, email, telefono, clave_hash=None, google_sub=None, email_verificado=False):
        if any(c["email"].lower() == email.lower() or (google_sub and c["google_sub"] == google_sub)
               for c in self.clientes.values()):
            return None
        id_ = self._nuevo_id()
        self.clientes[id_] = {"id": id_, "nombre": nombre, "email": email, "telefono": telefono,
                              "clave_hash": clave_hash, "google_sub": google_sub,
                              "email_verificado": email_verificado, "sesion_version": 1, "activo": True,
                              "reset_huella": None, "reset_vence": None,
                              "creado_en": datetime.now(timezone.utc), "ultimo_ingreso": None}
        return id_

    async def obtener_cliente(self, id_):
        return copy.deepcopy(self.clientes.get(id_))

    async def obtener_cliente_por_email(self, email):
        return next((copy.deepcopy(c) for c in self.clientes.values() if c["email"].lower() == email.lower()), None)

    async def obtener_cliente_por_google(self, sub):
        return next((copy.deepcopy(c) for c in self.clientes.values() if c["google_sub"] == sub), None)

    async def vincular_google(self, id_, sub, anular_clave):
        c = self.clientes[id_]
        c.update(google_sub=sub, email_verificado=True)
        if anular_clave:
            c["clave_hash"] = None
            c["sesion_version"] += 1

    async def registrar_ingreso(self, id_):
        self.clientes[id_]["ultimo_ingreso"] = datetime.now(timezone.utc)

    async def actualizar_datos_cliente(self, id_, nombre, telefono):
        self.clientes[id_].update(nombre=nombre, telefono=telefono)

    async def cambiar_clave_cliente(self, id_, clave_hash):
        c = self.clientes[id_]
        c.update(clave_hash=clave_hash, reset_huella=None, reset_vence=None)
        c["sesion_version"] += 1
        return c["sesion_version"]

    async def guardar_enlace_clave(self, id_, huella, vigencia_seg):
        self.clientes[id_].update(reset_huella=huella,
                                  reset_vence=datetime.now(timezone.utc) + timedelta(seconds=vigencia_seg))

    async def obtener_cliente_por_enlace_clave(self, huella):
        ahora = datetime.now(timezone.utc)
        return next((copy.deepcopy(c) for c in self.clientes.values()
                     if c["reset_huella"] == huella and c["reset_vence"] > ahora and c["activo"]), None)

    async def listar_clientes(self, busqueda=""):
        return [{**c, "con_google": bool(c["google_sub"]), "con_clave": bool(c["clave_hash"]),
                 "pedidos": sum(s["cliente_id"] == c["id"] for s in self.solicitudes.values())}
                for c in self.clientes.values() if busqueda.lower() in (c["nombre"] + c["email"]).lower()]

    async def listar_solicitudes_de_cliente(self, id_):
        return [copy.deepcopy(s) for s in self.solicitudes.values() if s["cliente_id"] == id_]

    async def asociar_solicitud_a_cliente(self, solicitud_id, cliente_id):
        s = self.solicitudes[solicitud_id]
        if s["cliente_id"] not in (None, cliente_id):
            return False
        s["cliente_id"] = cliente_id
        return True

    async def obtener_solicitud(self, id_):
        return copy.deepcopy(self.solicitudes.get(id_))


def _id_token(**datos):
    payload = {"iss": "https://accounts.google.com", "aud": GOOGLE_ID, "exp": time.time() + 300,
               "sub": "google-1", "email": "Ana@Gmail.com", "email_verified": True, "name": "Ana Pérez", **datos}
    cuerpo = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    return f"cabecera.{cuerpo}.firma"


class ConCuentas(unittest.TestCase):
    def setUp(self):
        self.base = BaseDeCuentas()
        nombres = [n for n in dir(BaseDeCuentas) if not n.startswith("_")]
        parches = [mock.patch.multiple(config, **CONFIG_ACTIVA),
                   mock.patch.multiple(main.db, **{n: getattr(self.base, n) for n in nombres})]
        for p in parches:
            p.start()
            self.addCleanup(p.stop)
        for limite in (main._intentos_email, main._intentos_ip, main._registros_ip):
            limite._fallas.clear()
        self.client = TestClient(main.app)

    def registrar(self, client=None, email="ana@example.com", clave="clave-segura-1", **extra):
        datos = {"nombre": "Ana Pérez", "telefono": "379 4000000", "email": email, "clave": clave,
                 "clave2": clave, "acepto": "si", "siguiente": "/mi-cuenta", **extra}
        return (client or self.client).post("/registrarme", data=datos, follow_redirects=False)

    def entrar_al_panel(self, client, clave=CLAVE_TALLER):
        return client.post("/dashboard/login", data={"api_key": clave}, follow_redirects=False)

    def ingresar_con_google(self, client, siguiente="", **token):
        inicio = client.get("/auth/google", params={"siguiente": siguiente}, follow_redirects=False)
        self.assertEqual(inicio.status_code, 303)
        destino = inicio.headers["location"]
        self.assertTrue(destino.startswith("https://accounts.google.com/"))
        estado = dict(p.split("=", 1) for p in destino.split("?", 1)[1].split("&"))
        nonce = token.pop("nonce", estado["nonce"])
        with mock.patch.object(cuentas, "_pedir_token", return_value={"id_token": _id_token(nonce=nonce, **token)}):
            return client.get("/auth/google/callback", params={"code": "codigo", "state": estado["state"]},
                              follow_redirects=False)


class CuentasApagadas(unittest.TestCase):
    """Sin las variables, todo queda como antes."""

    def setUp(self):
        p = mock.patch.multiple(config, GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET="", SESSION_SECRET_PROPIO="",
                                DASHBOARD_API_KEY="")
        p.start()
        self.addCleanup(p.stop)
        self.client = TestClient(main.app)

    def test_faltantes_sin_valores(self):
        self.assertEqual(len(config.faltantes_cuentas()), 4)
        with mock.patch.multiple(config, **CONFIG_ACTIVA):
            self.assertEqual(config.faltantes_cuentas(), [])
            with mock.patch.object(config, "SESSION_SECRET_PROPIO", "corta"):
                self.assertFalse(config.cuentas_activas())

    def test_paginas_de_cuenta_no_existen(self):
        for ruta in ("/ingresar", "/registrarme", "/mi-cuenta", "/auth/google", "/restablecer?t=x"):
            self.assertEqual(self.client.get(ruta, follow_redirects=False).status_code, 404, ruta)

    def test_panel_y_formulario_siguen_igual(self):
        with mock.patch.object(main.db, "listar_solicitudes", mock.AsyncMock(return_value=[])):
            panel = self.client.get("/dashboard")
        self.assertIn("panel-produccion", panel.text)
        self.assertNotIn("/ingresar", self.client.get("/").text)
        self.assertEqual(self.client.get("/privacidad").status_code, 200)  # Google la pide antes de activar

    def test_clientes_muestra_lo_que_falta_sin_listar(self):
        with mock.patch.object(main.db, "listar_clientes", mock.AsyncMock()) as listar:
            pagina = self.client.get("/dashboard/clientes")
        self.assertIn("GOOGLE_CLIENT_ID", pagina.text)
        self.assertIn("/auth/google/callback", pagina.text)
        listar.assert_not_called()


class PanelProtegido(ConCuentas):
    def test_sin_sesion_pide_la_clave_del_taller(self):
        pagina = self.client.get("/dashboard")
        self.assertIn("API key", pagina.text)
        self.assertNotIn("Google", pagina.text)  # Google es solo para los clientes
        self.assertEqual(self.client.get("/solicitudes/7").status_code, 401)
        self.assertEqual(self.client.post("/solicitudes/7/cancelar", json={}).status_code, 401)

    def test_la_clave_del_taller_entra(self):
        res = self.entrar_al_panel(self.client)
        self.assertEqual((res.status_code, res.headers["location"]), (303, "/dashboard"))
        self.assertIn("Todavía no hay cuentas de clientes", self.client.get("/dashboard/clientes").text)
        with mock.patch.object(main.db, "obtener_solicitud", self.base.obtener_solicitud):
            self.assertEqual(self.client.get("/solicitudes/7").status_code, 200)

    def test_clave_equivocada_y_limite(self):
        res = self.entrar_al_panel(self.client, "otra")
        self.assertEqual(res.status_code, 401)
        self.assertIn("API key inválida", res.text)
        for _ in range(40):
            self.entrar_al_panel(self.client, "otra")
        self.assertEqual(self.entrar_al_panel(self.client).status_code, 429)

    def test_cambiar_la_clave_cierra_las_sesiones(self):
        self.entrar_al_panel(self.client)
        with mock.patch.object(config, "DASHBOARD_API_KEY", "clave-nueva-del-taller"):
            self.assertEqual(self.client.get("/solicitudes/7").status_code, 401)

    def test_google_no_abre_el_panel(self):
        res = self.ingresar_con_google(self.client)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(self.client.get("/solicitudes/7").status_code, 401)
        self.assertIn("API key", self.client.get("/dashboard").text)
        # El parámetro del ingreso del personal ya no existe: es un ingreso de cliente más.
        inicio = self.client.get("/auth/google", params={"para": "interno"}, follow_redirects=False)
        self.assertTrue(inicio.headers["location"].startswith("https://accounts.google.com/"))

    def test_una_cuenta_de_cliente_no_abre_el_panel(self):
        self.registrar()
        self.assertEqual(self.client.get("/solicitudes/7").status_code, 401)


class RegistroEIngreso(ConCuentas):
    def test_registro_completo(self):
        res = self.registrar(email=" Ana@Example.com ")
        self.assertEqual((res.status_code, res.headers["location"]), (303, "/mi-cuenta"))
        cliente = self.base.clientes[1]
        self.assertEqual(cliente["email"], "ana@example.com")
        self.assertTrue(cliente["clave_hash"].startswith("scrypt$"))
        self.assertNotIn("clave-segura-1", cliente["clave_hash"])
        self.assertIn("Hola, Ana", self.client.get("/mi-cuenta").text)

    def test_registro_rechaza_datos_malos(self):
        casos = [({"clave2": "otra-clave-1"}, "no coinciden"), ({"clave": "corta", "clave2": "corta"}, "al menos 8"),
                 ({"acepto": ""}, "política de privacidad"), ({"email": "sin-arroba"}, "correo"),
                 ({"telefono": "12"}, "WhatsApp")]
        for extra, texto in casos:
            res = self.registrar(**extra)
            self.assertEqual(res.status_code, 400, extra)
            self.assertIn(texto, res.text)
        self.assertEqual(self.base.clientes, {})

    def test_correo_repetido(self):
        self.registrar()
        res = self.registrar(TestClient(main.app), email="ANA@example.com")
        self.assertEqual(res.status_code, 409)
        self.assertIn("Ya hay una cuenta", res.text)

    def test_ingresar_y_salir(self):
        self.registrar(TestClient(main.app))
        res = self.client.post("/ingresar", data={"email": "ana@example.com", "clave": "clave-segura-1",
                                                  "siguiente": "/"}, follow_redirects=False)
        self.assertEqual((res.status_code, res.headers["location"]), (303, "/"))
        self.assertIn('value="Ana Pérez"', self.client.get("/").text)  # formulario ya cargado
        self.client.post("/salir")
        self.assertEqual(self.client.get("/mi-cuenta", follow_redirects=False).status_code, 303)

    def test_mismo_error_si_falla_el_correo_o_la_clave(self):
        self.registrar(TestClient(main.app))
        malas = [self.client.post("/ingresar", data={"email": e, "clave": c})
                 for e, c in (("ana@example.com", "otra-clave"), ("nadie@example.com", "clave-segura-1"))]
        self.assertEqual({r.status_code for r in malas}, {401})
        for r in malas:  # mismo mensaje: no se puede saber qué correos tienen cuenta
            self.assertIn("El correo o la contraseña no son correctos.", r.text)

    def test_limite_de_intentos(self):
        self.registrar(TestClient(main.app))
        for _ in range(8):
            self.client.post("/ingresar", data={"email": "ana@example.com", "clave": "no-es-esta"})
        res = self.client.post("/ingresar", data={"email": "ana@example.com", "clave": "clave-segura-1"})
        self.assertEqual(res.status_code, 429)

    def test_no_redirige_afuera(self):
        for afuera in ("https://otro.example", "//otro.example", "/\\otro.example", "javascript:alert(1)"):
            self.assertEqual(cuentas.destino_seguro(afuera), "/mi-cuenta")
        self.assertEqual(cuentas.destino_seguro("/pedido/7?t=x"), "/pedido/7?t=x")

    def test_cookie_falsificada_o_vieja(self):
        self.registrar()
        cookie = self.client.cookies.get(main.COOKIE_CLIENTE)
        otro = TestClient(main.app)
        otro.cookies.set(main.COOKIE_CLIENTE, cookie[:-1] + ("0" if cookie[-1] != "0" else "1"))
        self.assertEqual(otro.get("/mi-cuenta", follow_redirects=False).status_code, 303)
        self.base.clientes[1]["sesion_version"] += 1  # p. ej. cambió la contraseña en otro equipo
        self.assertEqual(self.client.get("/mi-cuenta", follow_redirects=False).status_code, 303)

    def test_cambiar_clave_cierra_las_otras_sesiones(self):
        self.registrar()
        otro = TestClient(main.app)
        otro.post("/ingresar", data={"email": "ana@example.com", "clave": "clave-segura-1"})
        mala = self.client.post("/mi-cuenta/clave", data={"actual": "no", "nueva": "clave-nueva-2",
                                                          "nueva2": "clave-nueva-2"})
        self.assertEqual(mala.status_code, 400)
        res = self.client.post("/mi-cuenta/clave", data={"actual": "clave-segura-1", "nueva": "clave-nueva-2",
                                                         "nueva2": "clave-nueva-2"}, follow_redirects=False)
        self.assertEqual(res.status_code, 303)
        self.assertEqual(self.client.get("/mi-cuenta").status_code, 200)
        self.assertEqual(otro.get("/mi-cuenta", follow_redirects=False).status_code, 303)


class MisPedidos(ConCuentas):
    def test_ingreso_y_lista_vacia(self):
        res = self.client.get("/mis-pedidos", follow_redirects=False)
        self.assertEqual(res.headers["location"], "/ingresar?siguiente=%2Fmis-pedidos")
        self.registrar()
        self.assertIn("no hay pedidos", self.client.get("/mis-pedidos").text)
        inicio = self.client.get("/").text
        self.assertIn('href="/mis-pedidos"', inicio)
        self.assertIn('action="/salir"', inicio)
        self.assertIn('action="/salir"', self.client.get("/pedido/7?t=clave-7").text)
        self.client.post("/salir")
        self.assertNotIn('action="/salir"', self.client.get("/").text)
        self.assertEqual(self.client.get("/mis-pedidos", follow_redirects=False).status_code, 303)

    def test_solo_ve_los_suyos(self):
        self.registrar()
        self.base.solicitudes[7]["cliente_id"] = 1
        self.base.solicitudes[8]["cliente_id"] = 99
        cuenta = self.client.get("/mi-cuenta").text
        self.assertIn('href="/mis-pedidos"', cuenta)
        self.assertNotIn("clave-7", cuenta)
        pagina = self.client.get("/mis-pedidos").text
        self.assertNotIn('/mi-cuenta/clave', pagina)
        self.assertIn('href="/mi-cuenta"', pagina)
        self.assertIn("#000007", pagina)
        self.assertNotIn("#000008", pagina)
        self.assertIn("/pedido/7?t=clave-7", pagina)
        self.assertIn("Corte MDF 18", pagina)

    def test_guardar_un_pedido_viejo_con_su_enlace(self):
        self.registrar()
        self.assertEqual(self.client.post("/pedido/7/guardar", data={"t": "mala"}).status_code, 404)
        res = self.client.post("/pedido/7/guardar", data={"t": "clave-7"}, follow_redirects=False)
        self.assertEqual(res.headers["location"], "/pedido/7?t=clave-7&cuenta=guardado")
        self.assertEqual(self.base.solicitudes[7]["cliente_id"], 1)
        self.base.solicitudes[8]["cliente_id"] = 99
        res = self.client.post("/pedido/8/guardar", data={"t": "clave-8"}, follow_redirects=False)
        self.assertTrue(res.headers["location"].endswith("&cuenta=otra"))
        self.assertEqual(self.base.solicitudes[8]["cliente_id"], 99)

    def test_su_pedido_se_ve_completo_sin_el_enlace(self):
        self.registrar()
        self.base.solicitudes[7]["cliente_id"] = 1
        self.assertIn("/pedido/7/plano/pdf?t=clave-7", self.client.get("/pedido/7").text)
        self.assertNotIn("/pedido/8/plano/pdf", self.client.get("/pedido/8").text)

    def test_el_pedido_nuevo_queda_en_la_cuenta(self):
        self.registrar()
        recibido = {}

        async def crear(datos, cliente_id=None):
            recibido["cliente_id"] = cliente_id
            return 7

        with mock.patch.object(main, "_crear_solicitud", crear):
            res = self.client.post("/solicitudes", json={"contacto": "Ana", "telefono": "1", "cortes": [
                {"descripcion": "Lateral", "cantidad": 1, "alto": 500, "ancho": 400}]})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(recibido["cliente_id"], 1)


class IngresoConGoogle(ConCuentas):
    def test_cuenta_nueva_pide_el_whatsapp(self):
        res = self.ingresar_con_google(self.client, siguiente="/")
        self.assertEqual(res.status_code, 303)
        self.assertTrue(res.headers["location"].startswith("/mi-cuenta/completar"))
        cliente = self.base.clientes[1]
        self.assertEqual((cliente["email"], cliente["google_sub"], cliente["email_verificado"]),
                         ("ana@gmail.com", "google-1", True))
        res = self.client.post("/mi-cuenta/completar", data={"nombre": "Ana Pérez", "telefono": "3794000000",
                                                             "siguiente": "/"}, follow_redirects=False)
        self.assertEqual(res.headers["location"], "/")
        self.assertEqual(self.base.clientes[1]["telefono"], "3794000000")

    def test_une_la_cuenta_y_anula_una_clave_sin_verificar(self):
        intruso = TestClient(main.app)
        self.registrar(intruso, email="ana@gmail.com")  # alguien la creó con el correo de Ana
        res = self.ingresar_con_google(self.client)
        self.assertEqual(res.headers["location"], "/mi-cuenta?ok=clave_anulada")
        self.assertIsNone(self.base.clientes[1]["clave_hash"])
        self.assertEqual(intruso.get("/mi-cuenta", follow_redirects=False).status_code, 303)
        self.assertEqual(intruso.post("/ingresar", data={"email": "ana@gmail.com", "clave": "clave-segura-1"})
                         .status_code, 401)

    def test_vuelta_sin_estado_o_cancelada(self):
        res = self.client.get("/auth/google/callback", params={"code": "c", "state": "inventado"},
                              follow_redirects=False)
        self.assertEqual(res.headers["location"], "/ingresar?aviso=google_vencido")
        self.client.get("/auth/google", params={"siguiente": "/"}, follow_redirects=False)
        res = self.client.get("/auth/google/callback", params={"error": "access_denied", "state": "x"},
                              follow_redirects=False)
        self.assertEqual(res.headers["location"], "/ingresar?aviso=google_vencido")  # el state no coincide
        inicio = self.client.get("/auth/google", params={"siguiente": "/"}, follow_redirects=False)
        state = inicio.headers["location"].split("state=")[1].split("&")[0]
        res = self.client.get("/auth/google/callback", params={"error": "access_denied", "state": state},
                              follow_redirects=False)
        self.assertEqual(res.headers["location"], "/ingresar?aviso=google_cancelado&siguiente=%2F")

    def test_token_de_google_invalido(self):
        for malo in ({"aud": "otra-app"}, {"iss": "https://otro.example"}, {"exp": time.time() - 10},
                     {"nonce": "otro"}, {"email_verified": False}):
            res = self.ingresar_con_google(TestClient(main.app), **malo)
            self.assertEqual(res.status_code, 400, malo)
        self.assertEqual(self.base.clientes, {})


class EnlaceParaNuevaClave(ConCuentas):
    def test_el_taller_genera_el_enlace_y_el_cliente_lo_usa(self):
        self.registrar(TestClient(main.app))
        anterior = TestClient(main.app)
        anterior.post("/ingresar", data={"email": "ana@example.com", "clave": "clave-segura-1"})
        taller = TestClient(main.app)
        self.entrar_al_panel(taller)
        data = taller.post("/dashboard/clientes/1/enlace-clave").json()
        self.assertNotIn(data["url"].split("t=")[1], json.dumps(self.base.clientes[1], default=str))
        self.assertIn("wa.me", data["whatsapp"])

        ruta = data["url"].replace("http://testserver", "")
        self.assertEqual(self.client.get(ruta).status_code, 200)
        clave = ruta.split("t=")[1]
        res = self.client.post("/restablecer", data={"t": clave, "nueva": "clave-nueva-2", "nueva2": "clave-nueva-2"},
                               follow_redirects=False)
        self.assertEqual(res.headers["location"], "/mi-cuenta?ok=clave")
        self.assertEqual(self.client.get("/mi-cuenta").status_code, 200)
        self.assertEqual(anterior.get("/mi-cuenta", follow_redirects=False).status_code, 303)
        self.assertEqual(self.client.get(ruta).status_code, 404)  # se usa una sola vez

    def test_sin_sesion_del_taller_no_se_genera(self):
        self.registrar()
        self.assertEqual(self.client.post("/dashboard/clientes/1/enlace-clave").status_code, 401)


class Piezas(unittest.TestCase):
    def test_clave_cifrada(self):
        guardada = cuentas.cifrar_clave("una-clave-1")
        self.assertTrue(cuentas.verificar_clave("una-clave-1", guardada))
        self.assertFalse(cuentas.verificar_clave("otra-clave", guardada))
        self.assertFalse(cuentas.verificar_clave("una-clave-1", None))
        self.assertFalse(cuentas.verificar_clave("una-clave-1", "basura"))
        self.assertNotEqual(guardada, cuentas.cifrar_clave("una-clave-1"))  # cada una con su sal

    def test_datos_firmados(self):
        with mock.patch.object(config, "SESSION_SECRET", "s" * 40):
            token = security.firmar("cliente", {"id": 1})
            self.assertEqual(security.leer_firmado("cliente", token, 60), {"id": 1})
            self.assertIsNone(security.leer_firmado("interno", token, 60))
            self.assertIsNone(security.leer_firmado("cliente", "x" + token, 60))
            self.assertIsNone(security.leer_firmado("cliente", security.crear_token_sesion(), 60))
            with mock.patch.object(security.time, "time", return_value=time.time() + 120):
                self.assertIsNone(security.leer_firmado("cliente", token, 60))
        with mock.patch.object(config, "SESSION_SECRET", "t" * 40):
            self.assertIsNone(security.leer_firmado("cliente", token, 60))

    def test_limite_de_intentos_vence(self):
        limite = cuentas.LimiteIntentos(maximo=2, ventana_seg=60)
        limite.fallo("a")
        limite.fallo("a")
        self.assertTrue(limite.bloqueado("a"))
        self.assertFalse(limite.bloqueado("b"))
        with mock.patch.object(cuentas.time, "monotonic", return_value=time.monotonic() + 61):
            self.assertFalse(limite.bloqueado("a"))


if __name__ == "__main__":
    unittest.main()
