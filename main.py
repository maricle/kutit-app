import asyncio
import csv
import hashlib
import hmac
import io
import json
import re
import secrets
import unicodedata
import time
import urllib.parse
import weakref
from contextlib import asynccontextmanager
from datetime import date, timedelta, timezone

from fastapi import Depends, FastAPI, HTTPException, Request, Response, Form, File, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError

import cache_odoo
import calculos
import config
import cuentas
import db
import formas
import odoo_client
import optimizador
import security
import vision_extract
from models import (
    CalculoCortesIn,
    CancelarIn,
    ConfiguracionMaquinaIn,
    DistribucionIn,
    EmpresaIn,
    EtapaIn,
    FilaCorte,
    MaterialManualIn,
    MedidaMaterialIn,
    SolicitudCorteIn,
    TipoCorte,
    SolicitudCorteUpdate,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    # La lista de Odoo se actualiza por detrás: las páginas nunca esperan a Odoo.
    actualizacion_odoo = asyncio.create_task(cache_odoo.actualizar_cada_tanto())
    yield
    actualizacion_odoo.cancel()
    try:
        await actualizacion_odoo
    except asyncio.CancelledError:
        pass
    await db.close_db()


app = FastAPI(title="Kutit", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[config.ALLOWED_ORIGIN],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")
# Versión de los archivos estáticos: cambia en cada arranque (cada deploy), así
# el navegador no sigue usando un CSS/JS viejo de su caché.
templates.env.globals["static_v"] = str(int(time.time()))
templates.env.globals["cuentas_activas"] = lambda: config.cuentas_activas()


def sesion_activa(request: Request) -> bool:
    # Mientras falten las variables de las cuentas (config.faltantes_cuentas),
    # el panel sigue abierto, como se decidió. Con las cuentas activas, el
    # personal entra con la clave del taller (DASHBOARD_API_KEY). Google es
    # solo para los clientes.
    if not config.cuentas_activas():
        return True
    return security.token_valido(request.cookies.get(security.SESSION_COOKIE_NAME))


def requerir_sesion(request: Request):
    if not sesion_activa(request):
        raise HTTPException(status_code=401, detail="No autenticado")


def fila_vacia(c: FilaCorte) -> bool:
    return (
        not c.descripcion.strip()
        and c.alto == config.MEDIDA_LARGO_DEFAULT
        and c.ancho == config.MEDIDA_ANCHO_DEFAULT
        and c.cantidad == 1
        and not any([c.canto_1, c.canto_2, c.canto_3, c.canto_4])
    )


async def obtener_o_404(solicitud_id: int):
    solicitud = await db.obtener_solicitud(solicitud_id)
    if not solicitud:
        raise HTTPException(status_code=404, detail="Solicitud no encontrada")
    return solicitud


def _grupos_por_material(solicitud: dict) -> list[dict]:
    """Agrupa los cortes de una solicitud por material efectivo: el propio de
    cada pieza si lo tiene (ej. el fondo de 5.5 mm), si no el material
    principal de la solicitud. Vale igual si el cliente trae su propia placa
    (con_material = false): el material elegido dice qué placa es y qué
    medida tiene; con_material solo decide si se cobra.

    Cada grupo: {"material", "material_id", "material_manual_id", "cortes"},
    en el orden en que aparece cada material por primera vez."""
    principal = {
        "material": solicitud.get("material"),
        "material_id": solicitud.get("material_id"),
        "material_manual_id": solicitud.get("material_manual_id"),
    }
    grupos: dict[tuple, dict] = {}
    for c in solicitud["cortes"]:
        propio = c.get("material_id") or c.get("material_manual_id") or c.get("material")
        if propio:
            mat = {
                "material": c.get("material"),
                "material_id": c.get("material_id"),
                "material_manual_id": c.get("material_manual_id"),
            }
        else:
            mat = principal
        if mat["material_id"]:
            clave = ("odoo", mat["material_id"])
        elif mat["material_manual_id"]:
            clave = ("manual", mat["material_manual_id"])
        else:
            clave = ("nombre", mat["material"] or "")
        grupos.setdefault(clave, {**mat, "cortes": []})["cortes"].append(c)
    return list(grupos.values())


def _normalizar(texto: str) -> str:
    return unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()


def material_por_defecto(opciones: list[dict]) -> dict | None:
    """Material que se usa si nadie eligió uno: el primer MDF blanco de la
    lista (ver _opciones_material); si no hay, el primer MDF; si no, None."""
    for condicion in (
        lambda n: "mdf" in n and "blanc" in n,
        lambda n: "mdf" in n,
    ):
        for o in opciones:
            if condicion(_normalizar(o["nombre"])):
                return o
    return None


async def _completar_material_por_defecto(datos: SolicitudCorteIn) -> None:
    """Si el pedido llega sin material (por ejemplo el cliente trae su placa
    y no dijo cuál), queda MDF blanco: hace falta saber qué placa es para
    calcular el plano, aunque no se cobre."""
    elegido_por_nombre = "material" in datos.model_fields_set and datos.material
    if datos.material_id or datos.material_manual_id or elegido_por_nombre:
        return
    defecto = material_por_defecto(_opciones_material(*await _materiales_para_panel()))
    if defecto:
        datos.material = defecto["nombre"]
        datos.material_id = defecto["id"]
        datos.material_manual_id = defecto["manual_id"]


async def _preparar_solicitud_para_odoo(solicitud: dict) -> dict:
    """Recalcula desde el pedido guardado, sin confiar en importes del navegador."""
    grupos, faltantes = await _grupos_con_medida(solicitud)
    tipo = solicitud["tipo_corte"]
    if not grupos or faltantes:
        raise odoo_client.OdooError("Faltan medidas de placa. Completalas antes de presupuestar.")
    maquina = await db.obtener_configuracion_maquina()
    try:
        resultados = await _optimizar_grupos(solicitud, grupos, maquina)
    except HTTPException as exc:
        raise odoo_client.OdooError(str(exc.detail)) from exc
    servicio = _total_corte(resultados, tipo, maquina)
    if tipo == "router" and servicio is None:
        raise odoo_client.OdooError("Configurá el avance y las pasadas del router antes de cotizar.")
    materiales_odoo = [
        {"odoo_id": grupo["material_id"], "nombre": grupo["material"], "placas": resultado.placas_usadas}
        for grupo, (_, resultado) in zip(grupos, resultados)
        if solicitud.get("con_material") and grupo["material_id"]
    ]
    from optimizador.resumen import metros_lineales_canto
    canto = sum(round(metros_lineales_canto(r), 2) for _, r in resultados)
    tarifas = {}
    for clave, producto in (("corte", config.ODOO_PRODUCT_CORTE_ID), ("canto", config.ODOO_PRODUCT_CANTO_ID)):
        if (clave == "corte" and tipo != "vertical") or (clave == "canto" and not canto):
            continue
        medida = await db.obtener_medida_material(producto)
        if medida and not medida["habilitado"]:
            raise odoo_client.OdooError(f"El servicio de {clave} está deshabilitado.")
        if medida and medida.get("precio_manual") is not None:
            tarifas[clave] = float(medida["precio_manual"])
    return {**solicitud, "materiales_odoo": materiales_odoo, "servicio_corte": servicio, "tarifas": tarifas,
            "metros_canto": round(canto, 2)}


ESTADOS_LABELS = {
    "esperando_confirmacion_whatsapp": "Esperando confirmación por WhatsApp",
    "confirmada": "Confirmada",
    "cancelada": "Cancelada",
}
CORTES_PUBLICOS = {TipoCorte.vertical.value: "Sierra vertical", TipoCorte.router.value: "Router CNC"}
TIPOS_CORTE = {**CORTES_PUBLICOS, TipoCorte.laser.value: "Láser"}


def _validar_corte_publico(tipo: TipoCorte) -> None:
    if tipo not in CORTES_PUBLICOS:
        raise HTTPException(422, "El láser se selecciona en el panel interno.")


templates.env.globals.update(cortes_publicos=CORTES_PUBLICOS, nombres_maquina=TIPOS_CORTE)
ETAPAS_LABELS = {
    "por_hacer": "Por hacer",
    "en_proceso": "En proceso",
    "terminado": "Terminado",
}


# ---------------------------------------------------------------- público

@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "honeypot_field": config.HONEYPOT_FIELD_NAME,
            "whatsapp_number": config.WHATSAPP_NUMBER,
            "clever_site_url": config.CLEVER_SITE_URL,
            "cliente": await cliente_actual(request),
        },
    )


async def _crear_solicitud(datos: SolicitudCorteIn, cliente_id: int | None = None) -> int:
    datos.cortes = [c for c in datos.cortes if not fila_vacia(c)]
    if not datos.cortes:
        raise HTTPException(status_code=400, detail="Agregá al menos un corte")
    await _completar_material_por_defecto(datos)

    solicitud_id = await db.crear_solicitud(datos, cliente_id=cliente_id)

    try:
        solicitud = await _preparar_solicitud_para_odoo(await db.obtener_solicitud(solicitud_id))
        resultado = await asyncio.to_thread(odoo_client.crear_presupuesto, solicitud)
    except odoo_client.OdooError:
        resultado = None
    if resultado:
        await db.guardar_odoo_pedido(solicitud_id, resultado["odoo_pedido_id"], resultado["odoo_pedido_nombre"])

    return solicitud_id


@app.post("/solicitudes")
async def crear_solicitud_endpoint(request: Request):
    payload = await request.json()
    if security.es_honeypot(payload.get(config.HONEYPOT_FIELD_NAME)):
        return {"ok": True}

    try:
        datos = SolicitudCorteIn.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors())
    _validar_corte_publico(datos.tipo_corte)
    for c in datos.cortes:
        c.forma = None  # las piezas con forma (DXF) se cargan solo desde el panel interno

    # Si entró con su cuenta, el pedido queda en "Mis pedidos".
    cliente = await cliente_actual(request)
    solicitud_id = await _crear_solicitud(datos, cliente_id=cliente["id"] if cliente else None)
    solicitud = await db.obtener_solicitud(solicitud_id)
    return {
        "ok": True, "id": solicitud_id, "estado": "esperando_confirmacion_whatsapp",
        "url": _url_cliente(solicitud),
    }


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/materiales")
async def listar_materiales():
    # La última lista que mandó Odoo (se actualiza por detrás, ver cache_odoo).
    materiales = await cache_odoo.materiales()
    if not materiales:
        materiales = [{"id": None, "nombre": "MDF", "precio": None}, {"id": None, "nombre": "Acrilico", "precio": None}]

    medidas = await db.listar_medidas_materiales()
    visibles = []
    for m in materiales:
        medida = medidas.get(m["id"])
        if medida and not medida["habilitado"]:
            continue
        m["manual_id"] = None
        m["ancho"] = medida["ancho"] if medida else None
        m["largo"] = medida["largo"] if medida else None
        if medida and medida["precio_manual"] is not None:
            m["precio"] = float(medida["precio_manual"])
        if medida and medida["nombre"]:
            m["nombre"] = medida["nombre"]
        visibles.append(m)

    for m in await db.listar_materiales_manuales():
        if m["categoria"] != "material" or not m["habilitado"]:
            continue
        visibles.append({
            "id": None,
            "manual_id": m["id"],
            "nombre": m["nombre"],
            "precio": float(m["precio"]) if m["precio"] is not None else None,
            "ancho": m["ancho"],
            "largo": m["largo"],
        })

    return visibles


@app.get("/precios")
async def precios_servicios():
    servicios = await cache_odoo.precios_servicios()

    medidas = await db.listar_medidas_materiales()
    for clave, odoo_id in (("corte", config.ODOO_PRODUCT_CORTE_ID), ("canto", config.ODOO_PRODUCT_CANTO_ID)):
        medida = medidas.get(odoo_id)
        if medida and not medida["habilitado"]:
            servicios[clave] = None
        elif medida and medida["precio_manual"] is not None:
            servicios[clave] = float(medida["precio_manual"])
    return servicios


@app.post("/distribucion")
async def calcular_distribucion_endpoint(datos: DistribucionIn):
    """Mismo motor de nesting que el panel interno (optimizador.calcular_resultado
    — ver kutit spec/spec-optimizador-corte.md), para que el cliente vea la
    distribución, el aprovechamiento y los metros de corte/canto reales con
    los que después se va a cortar, no una estimación aparte. La única
    diferencia con el panel interno es que acá no se generan DXF/PDF/
    etiquetas: el cliente solo confirma distribución y precio."""
    cortes = [{**c.model_dump(), "forma": None} for c in datos.cortes if not fila_vacia(c)]
    if not cortes:
        raise HTTPException(status_code=400, detail="Agregá al menos un corte")
    if datos.ancho_placa <= 0 or datos.largo_placa <= 0:
        raise HTTPException(status_code=400, detail="Medida de placa inválida")

    _validar_corte_publico(datos.tipo_corte)
    medida = await _medida_material(datos.material_id, datos.material_manual_id)
    tiene_veta = medida[2] if medida else False
    maquina = await db.obtener_configuracion_maquina()

    opciones = _opciones_corte(maquina, datos.tipo_corte)
    try:
        resultado = await asyncio.to_thread(
            optimizador.calcular_resultado,
            cortes, datos.ancho_placa, datos.largo_placa,
            tiene_veta=tiene_veta, **opciones,
        )
    except optimizador.OptimizadorError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {
        **optimizador.resultado_a_resumen(resultado),
        "tipo_corte": datos.tipo_corte.value,
        "servicio_corte": calculos.servicio_corte(resultado, datos.tipo_corte, maquina),
    }


@app.post("/extraer-piezas")
async def extraer_piezas_publico_endpoint(imagen: UploadFile = File(...)):
    return await _extraer_piezas_de_imagen(imagen)


def _url_cliente(solicitud: dict) -> str:
    return f"/pedido/{solicitud['id']}?t={solicitud['token_publico']}"


def _token_cliente_valido(solicitud: dict, token: str) -> bool:
    esperado = solicitud.get("token_publico") or ""
    return bool(esperado) and hmac.compare_digest(esperado.encode(), token.encode())


async def _solicitud_de_cliente(solicitud_id: int, t: str = "") -> dict:
    """Los números de pedido son correlativos (se pueden adivinar), así que
    el plano y sus archivos exigen la clave del enlace. Responde lo mismo si
    el pedido no existe o si la clave está mal, para no revelar cuáles hay."""
    solicitud = await db.obtener_solicitud(solicitud_id)
    if not solicitud or not _token_cliente_valido(solicitud, t):
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    return solicitud


_SIN_CACHE = {"Cache-Control": "private, no-store"}


@app.get("/pedido/{solicitud_id}/plano")
async def plano_cliente_endpoint(response: Response, solicitud: dict = Depends(_solicitud_de_cliente)):
    """Plano de corte para el cliente: solo lo que necesita ver, sin los
    datos internos del resumen."""
    response.headers.update(_SIN_CACHE)
    plano, motivo = await _plano_para_cliente(solicitud)
    if not plano:
        return {"disponible": False, "motivo": motivo}
    resumen = plano["resumen"]
    imagenes = await db.obtener_plano_imagenes(solicitud["id"])
    return {
        "disponible": True,
        "num_placas": resumen["num_placas"],
        "total_piezas": resumen["total_piezas"],
        "aprovechamiento": resumen["aprovechamiento"],
        "materiales_sin_medida": resumen.get("materiales_sin_medida", []),
        "placas": _placas_con_imagenes(resumen, imagenes),
    }


@app.get("/pedido/{solicitud_id}/plano/pdf")
async def plano_cliente_pdf_endpoint(solicitud: dict = Depends(_solicitud_de_cliente)):
    """El cliente solo descarga el PDF con las placas. El DXF (archivo de
    corte) y las etiquetas son del taller: solo desde el panel interno."""
    plano, motivo = await _plano_para_cliente(solicitud)
    if not plano:
        raise HTTPException(status_code=409, detail=motivo)
    contenido = await _plano_archivo_o_404(solicitud["id"], "pdf_cliente")
    return Response(
        content=contenido, media_type="application/pdf",
        headers={
            **_SIN_CACHE,
            "Content-Disposition": f'attachment; filename="orden-{solicitud["id"]:06d}-plano-de-corte.pdf"',
        },
    )


AVISOS_PEDIDO = {
    "guardado": "Listo: el pedido quedó guardado en tu cuenta.",
    "otra": "Este pedido ya está guardado en otra cuenta.",
}


@app.get("/pedido/{solicitud_id}", response_class=HTMLResponse)
async def ver_pedido(request: Request, solicitud_id: int, t: str = "", cuenta: str = ""):
    solicitud = await db.obtener_solicitud(solicitud_id)
    if not solicitud:
        return templates.TemplateResponse(
            request, "pedido_no_encontrado.html", {}, status_code=404
        )
    cliente = await cliente_actual(request)
    es_suyo = bool(cliente) and solicitud.get("cliente_id") == cliente["id"]
    token_ok = _token_cliente_valido(solicitud, t)
    return templates.TemplateResponse(
        request,
        "ver_pedido.html",
        {
            "solicitud": solicitud,
            "estado_label": ESTADOS_LABELS.get(solicitud["estado"], solicitud["estado"]),
            "etapa_label": ETAPAS_LABELS.get(solicitud["etapa_produccion"]),
            "whatsapp_number": config.WHATSAPP_NUMBER,
            "clever_site_url": config.CLEVER_SITE_URL,
            # Quien tiene el pedido en su cuenta lo ve completo aunque entre sin el enlace.
            "token": solicitud["token_publico"] if es_suyo else (t if token_ok else None),
            "cliente": cliente,
            "es_suyo": es_suyo,
            "puede_guardar": config.cuentas_activas() and token_ok and not solicitud.get("cliente_id"),
            "url_privada": _url_cliente(solicitud) if token_ok else None,
            "aviso_cuenta": AVISOS_PEDIDO.get(cuenta),
        },
    )


# ---------------------------------------------------------------- dashboard / auth

# Medida de placa dentro del nombre de un material: "1830 X 2750", "1,22 m x 2,44m".
# También se lleva la "x" que la une al espesor: "1.83 X 2.75 X 18 MM".
_MEDIDA_PLACA = re.compile(
    r"(?:(?:(?<=\d)|\b)x\s*)?(?<![\d.,])"
    r"(?:\d{3,4}\s*(?:mm)?\s*x\s*\d{3,4}(?:\s*mm\b)?|\d[.,]\d\d\s*m?\s*x\s*\d[.,]\d\d(?:\s*m\b)?)"
    r"(?!\d)(?:\s*x\s*(?=\d))?",
    re.IGNORECASE,
)
_HORA_ARGENTINA = timezone(timedelta(hours=-3))


def _titulo_trabajo(solicitud: dict) -> str:
    """Título de la tarjeta del panel y del PDF: el nombre del trabajo si lo
    tiene ("Placard del dormitorio"); si no, se arma con el tipo de corte y el
    material, sin la medida de la placa (el nombre completo del material va
    aparte en la tarjeta)."""
    titulo = " ".join((solicitud.get("titulo") or solicitud.get("titulo_trabajo") or "").split())
    if titulo:
        return f"{titulo} (láser)" if solicitud["tipo_corte"] == "laser" else titulo
    corte = "Corte láser" if solicitud["tipo_corte"] == "laser" else "Corte"
    material = solicitud["material"] or ""
    sin_medida = " ".join(_MEDIDA_PLACA.sub(" ", material).split())
    if not solicitud["con_material"]:
        return f"{corte} {sin_medida or material} en placa del cliente".replace("  ", " ")
    return f"{corte} {sin_medida or material}".strip()


def _fecha_solicitud(solicitud: dict) -> str:
    """La fecha cargada en el pedido. Los del formulario público no la traen:
    se usa el día en que se cargaron, en hora de Argentina."""
    fecha = solicitud["fecha"]
    if not fecha:
        return solicitud["creado_en"].astimezone(_HORA_ARGENTINA).strftime("%d/%m/%Y")
    try:
        return date.fromisoformat(fecha).strftime("%d/%m/%Y")
    except ValueError:  # la columna es texto: si no es una fecha, se muestra como está
        return fecha


@app.get("/dashboard", response_class=HTMLResponse)
async def dashboard(request: Request):
    if not sesion_activa(request):
        return templates.TemplateResponse(request, "login.html")

    solicitudes = await db.listar_solicitudes()
    for s in solicitudes:
        s["titulo"] = _titulo_trabajo(s)
        s["fecha_texto"] = _fecha_solicitud(s)
    grupos = {
        "esperando": [s for s in solicitudes if s["estado"] == "esperando_confirmacion_whatsapp"],
        "por_hacer": [s for s in solicitudes if s["estado"] == "confirmada" and s["etapa_produccion"] == "por_hacer"],
        "en_proceso": [s for s in solicitudes if s["estado"] == "confirmada" and s["etapa_produccion"] == "en_proceso"],
        "terminado": [s for s in solicitudes if s["estado"] == "confirmada" and s["etapa_produccion"] == "terminado"],
        "canceladas": [s for s in solicitudes if s["estado"] == "cancelada"],
    }
    return templates.TemplateResponse(request, "dashboard.html", {"grupos": grupos, "active_nav": "panel"})


def _clave_cliente(solicitud: dict) -> str:
    """Identifica al cliente por su teléfono, sin importar cómo se escribió
    ("379 4-123456" y "3794123456" son el mismo)."""
    telefono = solicitud["telefono"] or ""
    return "".join(filter(str.isdigit, telefono)) or telefono.strip().lower()


@app.get("/dashboard/historial", response_class=HTMLResponse)
async def historial_page(request: Request, pedido: int | None = None):
    """Todos los pedidos, o solo los del cliente de `pedido`. Se filtra por
    número de pedido para no dejar el teléfono del cliente en la URL."""
    if not sesion_activa(request):
        return templates.TemplateResponse(request, "login.html")

    solicitudes = await db.listar_solicitudes()
    cliente = None
    if pedido is not None:
        cliente = next((s for s in solicitudes if s["id"] == pedido), None)
        if cliente is None:
            raise HTTPException(status_code=404, detail="Solicitud no encontrada")
        clave = _clave_cliente(cliente)
        solicitudes = [s for s in solicitudes if _clave_cliente(s) == clave]
    for s in solicitudes:
        s["titulo"] = _titulo_trabajo(s)
        s["telefono_digitos"] = "".join(filter(str.isdigit, s["telefono"] or ""))
        s["estado_label"] = ESTADOS_LABELS.get(s["estado"], s["estado"])
        s["etapa_label"] = ETAPAS_LABELS.get(s["etapa_produccion"])
    return templates.TemplateResponse(
        request, "historial.html",
        {"solicitudes": solicitudes, "cliente": cliente, "active_nav": "historial"},
    )


async def _lista_precios() -> list[dict]:
    """Arma la lista unificada de precios (servicios + materiales, de Odoo y
    manuales) que se administra en /dashboard/precios. El precio efectivo de
    cada fila de Odoo es su precio_manual local si está cargado, si no el
    último precio que mandó Odoo (ver cache_odoo)."""
    materiales_odoo = await cache_odoo.materiales() or []
    servicios_odoo = await cache_odoo.precios_servicios()

    medidas = await db.listar_medidas_materiales()
    items = []

    for odoo_id, nombre, precio_vivo in (
        (config.ODOO_PRODUCT_CORTE_ID, "Corte recto", servicios_odoo["corte"]),
        (config.ODOO_PRODUCT_CANTO_ID, "Pegado de canto", servicios_odoo["canto"]),
    ):
        medida = medidas.get(odoo_id)
        precio_manual = float(medida["precio_manual"]) if medida and medida["precio_manual"] is not None else None
        nombre_manual = medida["nombre"] if medida and medida["nombre"] else None
        items.append({
            "clave": f"odoo:{odoo_id}",
            "origen": "odoo",
            "categoria": "servicio",
            "odoo_id": odoo_id,
            "manual_id": None,
            "nombre": nombre_manual or nombre,
            "nombre_odoo": nombre,
            "precio": precio_manual if precio_manual is not None else precio_vivo,
            "precio_manual": precio_manual,
            "precio_odoo": precio_vivo,
            "ancho": None,
            "largo": None,
            "tiene_veta": None,
            "activo": bool(medida["habilitado"]) if medida else True,
        })

    for m in materiales_odoo:
        medida = medidas.get(m["id"])
        precio_manual = float(medida["precio_manual"]) if medida and medida["precio_manual"] is not None else None
        nombre_manual = medida["nombre"] if medida and medida["nombre"] else None
        items.append({
            "clave": f"odoo:{m['id']}",
            "origen": "odoo",
            "categoria": "material",
            "odoo_id": m["id"],
            "manual_id": None,
            "nombre": nombre_manual or m["nombre"],
            "nombre_odoo": m["nombre"],
            "precio": precio_manual if precio_manual is not None else m["precio"],
            "precio_manual": precio_manual,
            "precio_odoo": m["precio"],
            "ancho": medida["ancho"] if medida else None,
            "largo": medida["largo"] if medida else None,
            "tiene_veta": bool(medida["tiene_veta"]) if medida else False,
            "activo": bool(medida["habilitado"]) if medida else True,
        })

    for m in await db.listar_materiales_manuales():
        items.append({
            "clave": f"manual:{m['id']}",
            "origen": "manual",
            "categoria": m["categoria"],
            "odoo_id": None,
            "manual_id": m["id"],
            "nombre": m["nombre"],
            "nombre_odoo": None,
            "precio": float(m["precio"]) if m["precio"] is not None else None,
            "precio_manual": None,
            "precio_odoo": None,
            "ancho": m["ancho"],
            "largo": m["largo"],
            "tiene_veta": bool(m["tiene_veta"]) if m["categoria"] == "material" else None,
            "activo": bool(m["habilitado"]),
        })

    return items


@app.get("/dashboard/precios", response_class=HTMLResponse)
async def precios_page(request: Request, odoo: str = ""):
    if not sesion_activa(request):
        return templates.TemplateResponse(request, "login.html")

    return templates.TemplateResponse(
        request,
        "precios.html",
        {
            "items": await _lista_precios(),
            "odoo": await cache_odoo.estado(),
            "aviso_odoo": odoo if odoo in ("ok", "error") else None,
            "hora_argentina": _HORA_ARGENTINA,
            "active_nav": "precios",
        },
    )


@app.post("/dashboard/odoo/actualizar", dependencies=[Depends(requerir_sesion)])
async def actualizar_odoo_ahora():
    """Botón "Actualizar ahora" de Precios: trae la lista de Odoo en el momento."""
    error = await cache_odoo.actualizar()
    return RedirectResponse(url=f"/dashboard/precios?odoo={'error' if error else 'ok'}", status_code=303)


@app.post("/dashboard/precios/medidas", dependencies=[Depends(requerir_sesion)])
async def guardar_medida_material_endpoint(datos: MedidaMaterialIn):
    await db.guardar_medida_material(
        datos.odoo_id, datos.nombre, datos.ancho, datos.largo, datos.habilitado,
        datos.precio_manual, datos.tiene_veta,
    )
    return {"ok": True}


@app.delete("/dashboard/precios/medidas/{odoo_id}", dependencies=[Depends(requerir_sesion)])
async def eliminar_medida_material_endpoint(odoo_id: int):
    await db.eliminar_medida_material(odoo_id)
    return {"ok": True}


@app.post("/dashboard/precios/materiales-manuales", dependencies=[Depends(requerir_sesion)])
async def guardar_material_manual_endpoint(datos: MaterialManualIn):
    material_id = await db.guardar_material_manual(
        datos.id, datos.categoria, datos.nombre, datos.precio, datos.ancho, datos.largo,
        datos.habilitado, datos.tiene_veta,
    )
    return {"ok": True, "id": material_id}


@app.delete("/dashboard/precios/materiales-manuales/{material_id}", dependencies=[Depends(requerir_sesion)])
async def eliminar_material_manual_endpoint(material_id: int):
    await db.eliminar_material_manual(material_id)
    return {"ok": True}


@app.get("/dashboard/configuracion", response_class=HTMLResponse)
async def configuracion_page(request: Request):
    if not sesion_activa(request):
        return templates.TemplateResponse(request, "login.html")
    configuracion = await db.obtener_configuracion_maquina()
    empresa = await db.obtener_empresa()
    return templates.TemplateResponse(
        request, "configuracion.html",
        {"configuracion": configuracion, "empresa": empresa, "active_nav": "configuracion"},
    )


# ---------------------------------------------------------------- datos de la empresa

LOGO_DEFAULT = "static/img/clever-cnc-logo.png"
LOGO_MAX_BYTES = 5 * 1024 * 1024
LOGO_MAX_LADO_PX = 800


def _normalizar_logo(contenido: bytes) -> bytes:
    """Convierte el logo subido (PNG/JPG/WebP/GIF) a PNG de hasta 800 px de
    lado, conservando la transparencia: así ocupa poco en la base y
    matplotlib lo puede dibujar en el PDF sin depender del formato original."""
    from PIL import Image, UnidentifiedImageError

    try:
        imagen = Image.open(io.BytesIO(contenido))
        imagen.load()
    except (UnidentifiedImageError, OSError):
        raise HTTPException(status_code=400, detail="El archivo no es una imagen válida (usá PNG o JPG).")
    imagen = imagen.convert("RGBA")
    imagen.thumbnail((LOGO_MAX_LADO_PX, LOGO_MAX_LADO_PX))
    salida = io.BytesIO()
    imagen.save(salida, format="PNG", optimize=True)
    return salida.getvalue()


@app.get("/empresa/logo")
async def logo_empresa():
    """Logo cargado en Configuración, o el de Clever CNC si no hay ninguno.
    Lo usan la barra lateral del panel y el encabezado del PDF."""
    logo = await db.obtener_logo_empresa()
    if not logo:
        with open(LOGO_DEFAULT, "rb") as f:
            logo = f.read()
    return Response(content=logo, media_type="image/png", headers={"Cache-Control": "no-cache"})


@app.post("/dashboard/configuracion/empresa", dependencies=[Depends(requerir_sesion)])
async def guardar_empresa_endpoint(datos: EmpresaIn):
    await db.guardar_datos_empresa(datos.nombre, datos.telefono, datos.direccion)
    return {"ok": True}


@app.post("/dashboard/configuracion/empresa/logo", dependencies=[Depends(requerir_sesion)])
async def subir_logo_empresa_endpoint(logo: UploadFile = File(...)):
    contenido = await logo.read()
    if len(contenido) > LOGO_MAX_BYTES:
        raise HTTPException(status_code=413, detail="El logo es demasiado grande (máx 5 MB).")
    png = await asyncio.to_thread(_normalizar_logo, contenido)
    await db.guardar_logo_empresa(png)
    return {"ok": True}


@app.delete("/dashboard/configuracion/empresa/logo", dependencies=[Depends(requerir_sesion)])
async def eliminar_logo_empresa_endpoint():
    await db.guardar_logo_empresa(None)
    return {"ok": True}


async def _empresa_para_pdf() -> dict:
    empresa = await db.obtener_empresa()
    logo = await db.obtener_logo_empresa()
    if not logo:
        with open(LOGO_DEFAULT, "rb") as f:
            logo = f.read()
    return {**empresa, "logo": logo}


@app.post("/dashboard/configuracion", dependencies=[Depends(requerir_sesion)])
async def guardar_configuracion_endpoint(datos: ConfiguracionMaquinaIn):
    await db.guardar_configuracion_maquina(
        datos.kerf_mm, datos.margen_mm, datos.modo_canto, datos.espesor_canto_default_mm, datos.canto_umbral_mm,
        datos.laser_kerf_mm, datos.laser_margen_mm,
        datos.vertical_kerf_mm, datos.vertical_margen_mm,
        datos.router_avance_mm_min, datos.router_pasadas,
    )
    return {"ok": True}


async def _extraer_piezas_de_imagen(imagen: UploadFile) -> dict:
    contenido = await imagen.read()
    if len(contenido) > 10 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="La imagen es demasiado grande (máx 10 MB)")

    media_type = imagen.content_type or "image/jpeg"
    try:
        piezas = await asyncio.to_thread(vision_extract.extraer_piezas, contenido, media_type)
    except vision_extract.ExtraccionError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {"piezas": piezas}


@app.post("/dashboard/extraer-piezas", dependencies=[Depends(requerir_sesion)])
async def extraer_piezas_endpoint(imagen: UploadFile = File(...)):
    return await _extraer_piezas_de_imagen(imagen)


@app.post("/dashboard/importar-dxf", dependencies=[Depends(requerir_sesion)])
async def importar_dxf_endpoint(archivo: UploadFile = File(...)):
    """Separa un DXF en piezas (contorno + calados), agrupa las iguales y
    las devuelve como líneas de corte con su `forma`, listas para sumar a
    la tabla del panel. No guarda nada: se guarda con la solicitud."""
    contenido = await archivo.read(formas.MAX_BYTES_DXF + 1)
    try:
        return await asyncio.to_thread(formas.analizar_dxf, contenido, archivo.filename or "")
    except formas.DxfError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/dashboard/login")
async def dashboard_login(request: Request, api_key: str = Form(...)):
    ip = f"ip:{_ip(request)}"
    if _intentos_ip.bloqueado(ip):
        return _login_interno(request, "Hubo demasiados intentos. Esperá 15 minutos.", 429)
    if not security.api_key_valida(api_key):
        _intentos_ip.fallo(ip)
        return _login_interno(request, "API key inválida", 401)
    resp = RedirectResponse(url="/dashboard", status_code=303)
    _poner_cookie(resp, request, security.SESSION_COOKIE_NAME, security.crear_token_sesion(),
                  security.SESSION_MAX_AGE)
    return resp


@app.post("/dashboard/logout")
async def dashboard_logout():
    resp = RedirectResponse(url="/dashboard", status_code=303)
    resp.delete_cookie(security.SESSION_COOKIE_NAME)
    return resp


@app.get("/dashboard/solicitudes/nueva", response_class=HTMLResponse)
async def nueva_solicitud_page(request: Request):
    if not sesion_activa(request):
        return templates.TemplateResponse(request, "login.html")

    materiales, materiales_manuales = await _materiales_para_panel()

    return templates.TemplateResponse(
        request,
        "nueva_solicitud.html",
        {
            "materiales": materiales,
            "materiales_manuales": materiales_manuales,
            "opciones_material": _opciones_material(materiales, materiales_manuales),
            "material_defecto": material_por_defecto(_opciones_material(materiales, materiales_manuales)),
            "tipos_corte": TIPOS_CORTE,
            "active_nav": "nueva",
        },
    )


@app.post("/dashboard/solicitudes", dependencies=[Depends(requerir_sesion)])
async def crear_solicitud_staff(datos: SolicitudCorteIn):
    solicitud_id = await _crear_solicitud(datos)
    return {"ok": True, "id": solicitud_id}


async def _medida_material(material_id: int | None, material_manual_id: int | None) -> tuple[int, int, bool] | None:
    """Ancho/largo (mm) y si tiene veta, de un material por id (de Odoo o
    manual), si tiene una medida configurada en el panel de precios. None
    si no aplica. Compartido entre el panel interno (a partir de una
    solicitud ya guardada) y el formulario público (a partir del material
    elegido en el paso 3, antes de crear la solicitud)."""
    if material_id:
        medida = await db.obtener_medida_material(material_id)
        if medida and medida["ancho"] and medida["largo"]:
            return medida["ancho"], medida["largo"], bool(medida["tiene_veta"])
    elif material_manual_id:
        manual = await db.obtener_material_manual(material_manual_id)
        if manual and manual["ancho"] and manual["largo"]:
            return manual["ancho"], manual["largo"], bool(manual["tiene_veta"])
    return None


async def _grupos_con_medida(solicitud: dict) -> tuple[list[dict], list[str]]:
    """Grupos por material (ver _grupos_por_material) que tienen medida de
    placa configurada en el panel de precios — cada uno con su "medida"
    (ancho, largo, tiene_veta) —, y los nombres de los materiales que no la
    tienen (y por lo tanto no se pueden calcular). Incluye los pedidos en
    que el cliente trae su placa: la medida sale del material elegido."""
    con_medida, sin_medida = [], []
    for grupo in _grupos_por_material(solicitud):
        medida = await _medida_material(grupo["material_id"], grupo["material_manual_id"])
        if medida:
            con_medida.append({**grupo, "medida": medida})
        else:
            sin_medida.append(grupo["material"] or "sin material")
    return con_medida, sin_medida


def _opciones_material(materiales: list[dict], materiales_manuales: list[dict]) -> list[dict]:
    """Materiales para los selects del panel (material principal y material
    de cada pieza), en el formato que usa static/panel_lineas.js."""
    opciones = [
        {"nombre": m["nombre"], "id": m.get("id"), "manual_id": None, "grupo": "Odoo"}
        for m in materiales
    ]
    opciones += [
        {"nombre": m["nombre"], "id": None, "manual_id": m["id"], "grupo": "Propios"}
        for m in materiales_manuales
    ]
    return opciones


async def _materiales_para_panel() -> tuple[list[dict], list[dict]]:
    materiales = await cache_odoo.materiales()
    if not materiales:
        materiales = [{"id": None, "nombre": "MDF"}, {"id": None, "nombre": "Acrilico"}]
    materiales_manuales = [
        m for m in await db.listar_materiales_manuales() if m["habilitado"] and m["categoria"] == "material"
    ]
    return materiales, materiales_manuales


@app.get("/dashboard/solicitudes/{solicitud_id}", response_class=HTMLResponse)
async def editar_solicitud_page(request: Request, solicitud_id: int):
    if not sesion_activa(request):
        return templates.TemplateResponse(request, "login.html")
    solicitud = await obtener_o_404(solicitud_id)

    materiales, materiales_manuales = await _materiales_para_panel()

    grupos, sin_medida = await _grupos_con_medida(solicitud)
    placas_por_material = [
        {"material": g["material"], "placas": calculos.cantidad_placas(g["cortes"], g["medida"][0], g["medida"][1])}
        for g in grupos
    ]
    placas_necesarias = sum(p["placas"] for p in placas_por_material) if grupos else None

    plano_generado = await db.obtener_plano_resumen(solicitud_id)
    plano_desactualizado = bool(plano_generado) and plano_generado["huella"] != _huella_plano(solicitud)

    return templates.TemplateResponse(
        request,
        "detalle.html",
        {
            "solicitud": solicitud,
            "materiales": materiales,
            "materiales_manuales": materiales_manuales,
            "opciones_material": _opciones_material(materiales, materiales_manuales),
            "material_defecto": material_por_defecto(_opciones_material(materiales, materiales_manuales)),
            "tipos_corte": TIPOS_CORTE,
            "cortes_json": [
                {k: c[k] for k in (
                    "descripcion", "cantidad", "alto", "ancho", "canto_1", "canto_2", "canto_3", "canto_4",
                    "rotar", "material", "material_id", "material_manual_id", "forma",
                )}
                for c in solicitud["cortes"]
            ],
            "placas_necesarias": placas_necesarias,
            "placas_por_material": placas_por_material,
            "materiales_sin_medida": sin_medida,
            "tiene_medida_material": bool(grupos),
            "plano_generado": plano_generado,
            "plano_desactualizado": plano_desactualizado,
            "calcular_automatico": bool(grupos) and not plano_generado and solicitud["estado"] != "cancelada",
            "url_cliente": _url_cliente(solicitud),
            "estado_label": ESTADOS_LABELS.get(solicitud["estado"], solicitud["estado"]),
            "etapa_label": ETAPAS_LABELS.get(solicitud["etapa_produccion"]),
            "active_nav": "panel",
        },
    )


# ---------------------------------------------------------------- API interna (requiere sesión)

@app.get("/solicitudes/{solicitud_id}", dependencies=[Depends(requerir_sesion)])
async def detalle_solicitud(solicitud_id: int):
    return await obtener_o_404(solicitud_id)


@app.get("/solicitudes/{solicitud_id}/csv", dependencies=[Depends(requerir_sesion)])
async def csv_solicitud(solicitud_id: int):
    solicitud = await obtener_o_404(solicitud_id)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["descripcion", "cantidad", "largo", "ancho", "l1", "l2", "a1", "a2", "rotar", "material"])
    for c in solicitud["cortes"]:
        material = c.get("material") or solicitud.get("material") or ""
        if not solicitud.get("con_material"):
            material = f"{material} (placa del cliente)".strip()
        writer.writerow([
            c["descripcion"], c["cantidad"], c["alto"], c["ancho"],
            str(bool(c["canto_1"])).lower(), str(bool(c["canto_2"])).lower(),
            str(bool(c["canto_3"])).lower(), str(bool(c["canto_4"])).lower(),
            str(bool(c["rotar"])).lower(), material,
        ])
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="orden-{solicitud_id:06d}.csv"'},
    )


@app.put("/solicitudes/{solicitud_id}", dependencies=[Depends(requerir_sesion)])
async def editar_solicitud(solicitud_id: int, datos: SolicitudCorteUpdate):
    solicitud = await obtener_o_404(solicitud_id)
    if solicitud["etapa_produccion"] == "terminado":
        raise HTTPException(status_code=409, detail="No se puede editar una solicitud terminada")
    await db.actualizar_solicitud(solicitud_id, datos)
    return await db.obtener_solicitud(solicitud_id)


@app.post("/solicitudes/{solicitud_id}/confirmar", dependencies=[Depends(requerir_sesion)])
async def confirmar(solicitud_id: int):
    await obtener_o_404(solicitud_id)
    await db.confirmar_solicitud(solicitud_id)
    return {"ok": True}


@app.post("/solicitudes/{solicitud_id}/etapa", dependencies=[Depends(requerir_sesion)])
async def cambiar_etapa(solicitud_id: int, datos: EtapaIn):
    solicitud = await obtener_o_404(solicitud_id)
    if solicitud["etapa_produccion"] == "terminado":
        raise HTTPException(status_code=409, detail="Una solicitud terminada no cambia de etapa")
    await db.mover_etapa(solicitud_id, datos.etapa.value)
    return {"ok": True}


@app.post("/solicitudes/{solicitud_id}/cancelar", dependencies=[Depends(requerir_sesion)])
async def cancelar(solicitud_id: int, datos: CancelarIn):
    await obtener_o_404(solicitud_id)
    await db.cancelar_solicitud(solicitud_id, datos.motivo)
    return {"ok": True}


@app.delete("/solicitudes/{solicitud_id}", dependencies=[Depends(requerir_sesion)])
async def eliminar(solicitud_id: int):
    await obtener_o_404(solicitud_id)
    await db.eliminar_solicitud(solicitud_id)
    return {"ok": True}


@app.post("/solicitudes/{solicitud_id}/odoo", dependencies=[Depends(requerir_sesion)])
async def enviar_a_odoo(solicitud_id: int):
    solicitud = await obtener_o_404(solicitud_id)
    if solicitud["estado"] == "cancelada":
        raise HTTPException(status_code=409, detail="No se puede enviar a Odoo una solicitud cancelada")

    try:
        solicitud = await _preparar_solicitud_para_odoo(solicitud)
        resultado = await asyncio.to_thread(odoo_client.crear_presupuesto, solicitud)
    except odoo_client.OdooError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    await db.guardar_odoo_pedido(solicitud_id, resultado["odoo_pedido_id"], resultado["odoo_pedido_nombre"])
    return {"ok": True, **resultado}


# ---------------------------------------------------------------- plano de corte (panel interno)

def _opciones_corte(maquina: dict, tipo: TipoCorte, espesor_canto=None) -> dict:
    """Parámetros comunes a la vista previa pública y la orden del taller."""
    prefijo = "" if tipo == TipoCorte.router else f"{tipo.value}_"
    disco = float(maquina[f"{prefijo}kerf_mm"])
    margen = float(maquina[f"{prefijo}margen_mm"])
    if espesor_canto is None:
        espesor_canto = maquina["espesor_canto_default_mm"]
    return {
        "vertical": tipo == TipoCorte.vertical,
        "permitir_repaso": tipo == TipoCorte.vertical,
        "kerf_mm": disco,
        "margen_mm": margen,
        "modo_canto": maquina["modo_canto"],
        "espesor_canto_mm": float(espesor_canto),
        "canto_umbral_mm": float(maquina["canto_umbral_mm"]),
        "tipo_corte": f"{TIPOS_CORTE[tipo]} ({disco:g} mm)",
    }


def _total_corte(resultados, tipo, maquina):
    return calculos.total_servicios([calculos.servicio_corte(r, tipo, maquina) for _, r in resultados])


async def _optimizar_grupos(solicitud, grupos, maquina):
    """El plano y el presupuesto comparten la distribución por material."""
    opciones = _opciones_corte(maquina, TipoCorte(solicitud["tipo_corte"]), solicitud.get("espesor_canto_mm"))
    resultados = []
    for grupo in grupos:
        ancho, largo, tiene_veta = grupo["medida"]
        try:
            resultado = await asyncio.to_thread(
                optimizador.calcular_resultado,
                grupo["cortes"], ancho, largo,
                **opciones,
                tiene_veta=tiene_veta,
                numero_orden=str(solicitud.get("id") or "-"), cliente=solicitud.get("contacto") or "-",
                titulo_trabajo=_titulo_trabajo(solicitud),
                fecha=str(solicitud["creado_en"].date()) if solicitud.get("creado_en") else "-",
            )
        except optimizador.OptimizadorError as exc:
            raise HTTPException(status_code=400, detail=f"{grupo['material'] or 'Material'}: {exc}")
        resultados.append((grupo["material"], resultado))

    return resultados


async def _calcular_plano(solicitud: dict) -> tuple[list[tuple[str | None, optimizador.Resultado]], dict]:
    """Corre el nesting por separado para cada material del pedido (nunca se
    mezclan piezas de distinto material en una misma placa). Devuelve
    [(nombre de material, Resultado)] y el resumen con las imágenes. No
    guarda nada: `solicitud` puede ser una que todavía no se creó."""
    grupos, sin_medida = await _grupos_con_medida(solicitud)
    if not grupos:
        if sin_medida:
            detalle = f"Falta la medida de placa de {', '.join(sin_medida)}. Cargala en Precios para poder calcular."
            if not any(g["material"] or g["material_id"] or g["material_manual_id"]
                       for g in _grupos_por_material(solicitud)):
                detalle = "Elegí el material (aunque el cliente traiga su placa) para poder calcular."
        else:
            detalle = "Cargá al menos un corte."
        raise HTTPException(status_code=400, detail=detalle)
    maquina = await db.obtener_configuracion_maquina()
    tipo_corte = solicitud["tipo_corte"]
    opciones = _opciones_corte(maquina, TipoCorte(tipo_corte), solicitud.get("espesor_canto_mm"))
    resultados = await _optimizar_grupos(solicitud, grupos, maquina)
    resumen = await asyncio.to_thread(optimizador.resumen_de_grupos, resultados)
    from optimizador.seccionadora import metricas, por_material
    resumen["seccionadora"] = [s for _, r in resultados for s in por_material(r)]
    resumen.update(metricas(resumen["seccionadora"]) or {})
    if tipo_corte == "router" and not sin_medida:
        resumen["estimacion_router"] = _total_corte(resultados, tipo_corte, maquina)
    resumen.update(
        materiales_sin_medida=sin_medida, tipo_corte=tipo_corte, tipo_corte_nombre=TIPOS_CORTE[tipo_corte],
        corte_mm=opciones["kerf_mm"], margen_mm=opciones["margen_mm"],
    )
    return resultados, resumen


def _generar_archivos_plano(grupos, empresa: dict | None = None) -> tuple[bytes, bytes, bytes | None, bytes]:
    """Genera los archivos descargables (el último, el PDF para el cliente) de una sola vez, a partir de
    los Resultados ya calculados (uno por material) — se llama una sola vez
    por cálculo (ver calcular_plano_endpoint) en vez de una vez por
    descarga."""
    return (
        optimizador.generar_dxf_zip(grupos),
        optimizador.generar_pdf(grupos, empresa),
        optimizador.generar_etiquetas_pdf(grupos),
        optimizador.generar_pdf(grupos, empresa, para_cliente=True),
    )


_CAMPOS_HUELLA_CORTE = (
    "descripcion", "cantidad", "alto", "ancho", "canto_1", "canto_2", "canto_3", "canto_4",
    "rotar", "material", "material_id", "material_manual_id", "forma",
)


def _huella_plano(solicitud: dict) -> str:
    """Identifica el contenido del pedido que determina el plano. Si cambia
    (se editó una pieza o un material), el plano guardado quedó viejo. No
    incluye la configuración de máquina ni la medida de placa a propósito:
    cambiarlas no invalida los planos de pedidos ya calculados."""
    espesor = solicitud.get("espesor_canto_mm")
    datos = {
        "con_material": bool(solicitud.get("con_material")),
        "material": solicitud.get("material"),
        "material_id": solicitud.get("material_id"),
        "material_manual_id": solicitud.get("material_manual_id"),
        "tipo_corte": solicitud["tipo_corte"],
        "espesor_canto_mm": float(espesor) if espesor is not None else None,
        "cortes": [{k: c.get(k) for k in _CAMPOS_HUELLA_CORTE} for c in solicitud["cortes"]],
    }
    return hashlib.sha256(json.dumps(datos, sort_keys=True).encode()).hexdigest()


def _placas_con_imagenes(resumen: dict, imagenes: list[str]) -> list[dict]:
    if len(imagenes) != len(resumen["placas"]):
        return []
    return [{**p, "imagen_base64": img} for p, img in zip(resumen["placas"], imagenes)]


async def _generar_y_guardar_plano(solicitud: dict) -> dict:
    # El plano y la huella salen del mismo pedido ya leído: si alguien lo
    # edita mientras tanto, queda marcado como desactualizado.
    huella = _huella_plano(solicitud)
    grupos, resumen = await _calcular_plano(solicitud)
    empresa = await _empresa_para_pdf()
    dxf_zip, pdf, etiquetas_pdf, pdf_cliente = await asyncio.to_thread(_generar_archivos_plano, grupos, empresa)
    await db.guardar_plano_generado(
        solicitud["id"], _resumen_sin_imagenes(resumen), dxf_zip, pdf, etiquetas_pdf,
        [p["imagen_base64"] for p in resumen["placas"]], huella, pdf_cliente,
    )
    return resumen


# Un candado por pedido: si el cliente recarga la página mientras se calcula
# el plano, la segunda visita espera el resultado en vez de recalcularlo.
_candados_plano: weakref.WeakValueDictionary[int, asyncio.Lock] = weakref.WeakValueDictionary()


def _candado_plano(solicitud_id: int) -> asyncio.Lock:
    candado = _candados_plano.get(solicitud_id)
    if candado is None:
        candado = _candados_plano[solicitud_id] = asyncio.Lock()
    return candado


async def _plano_guardado(solicitud_id: int) -> dict | None:
    """Resumen + imágenes del último plano calculado, sin recalcular nada."""
    plano = await db.obtener_plano_resumen(solicitud_id)
    if not plano:
        return None
    imagenes = await db.obtener_plano_imagenes(solicitud_id)
    return {**plano["resumen"], "placas": _placas_con_imagenes(plano["resumen"], imagenes)}


async def _plano_para_cliente(solicitud: dict) -> tuple[dict | None, str | None]:
    """(plano, None) si hay un plano al día para mostrarle al cliente, o
    (None, motivo). Si todavía no hay ninguno lo calcula, pero NUNCA
    reemplaza uno existente: ese archivo puede estar usándose en el taller,
    y solo el personal lo recalcula."""
    if solicitud["estado"] == "cancelada":
        return None, "Este pedido está cancelado."

    async with _candado_plano(solicitud["id"]):
        plano = await db.obtener_plano_resumen(solicitud["id"])
        if plano is None:
            try:
                await _generar_y_guardar_plano(solicitud)
            except HTTPException:
                # El detalle es para el personal (ej. falta la medida de placa).
                return None, "El plano de corte todavía no está listo. Te avisamos por WhatsApp."
            plano = await db.obtener_plano_resumen(solicitud["id"])

    if plano is None or plano["huella"] != _huella_plano(solicitud):
        return None, "Estamos actualizando el plano de corte de tu pedido. Volvé a entrar más tarde."
    return plano, None


def _resumen_sin_imagenes(resumen: dict) -> dict:
    """Copia de `resumen` sin el PNG de cada placa: es lo que se persiste en
    `planos_generados.resumen`. Las imágenes van en su propia columna, para
    no cargarlas cada vez que se lee el resumen."""
    return {
        **resumen,
        "placas": [{k: v for k, v in p.items() if k != "imagen_base64"} for p in resumen["placas"]],
    }


@app.post("/dashboard/calcular-cortes", dependencies=[Depends(requerir_sesion)])
async def calcular_cortes_endpoint(datos: CalculoCortesIn):
    """Diagrama de una solicitud que todavía no se creó (Nueva solicitud).
    No guarda nada ni pasa por Odoo."""
    _, resumen = await _calcular_plano(datos.model_dump(mode="json"))
    return resumen


@app.post("/dashboard/solicitudes/{solicitud_id}/plano", dependencies=[Depends(requerir_sesion)])
async def calcular_plano_endpoint(solicitud_id: int, solo_si_falta: bool = False):
    """Calcula y guarda el plano. Con `solo_si_falta` (cálculo automático al
    abrir el pedido) nunca reemplaza uno existente: devuelve el guardado."""
    async with _candado_plano(solicitud_id):
        if solo_si_falta:
            guardado = await _plano_guardado(solicitud_id)
            if guardado:
                return guardado
        return await _generar_y_guardar_plano(await obtener_o_404(solicitud_id))


@app.get("/dashboard/solicitudes/{solicitud_id}/plano", dependencies=[Depends(requerir_sesion)])
async def plano_guardado_endpoint(solicitud_id: int):
    """El último plano calculado, con sus imágenes, sin recalcular nada."""
    guardado = await _plano_guardado(solicitud_id)
    if not guardado:
        raise HTTPException(status_code=404, detail="Todavía no se calculó el plano de corte")
    return guardado


async def _plano_archivo_o_404(solicitud_id: int, clave: str) -> bytes | None:
    archivos = await db.obtener_plano_archivos(solicitud_id)
    if not archivos:
        raise HTTPException(
            status_code=404,
            detail="Todavía no se calculó el plano de corte de esta solicitud — apretá 'Calcular plano de corte' primero.",
        )
    return archivos[clave]


@app.get("/dashboard/solicitudes/{solicitud_id}/plano/dxf", dependencies=[Depends(requerir_sesion)])
async def plano_dxf_endpoint(solicitud_id: int, maquina: bool = False):
    from optimizador.dxf_export import preparar_descarga
    if maquina:
        archivos = await db.obtener_plano_archivos(solicitud_id)
        solicitud = await obtener_o_404(solicitud_id)
        if not archivos or archivos["huella"] != _huella_plano(solicitud):
            raise HTTPException(409, "Recalculá el plano antes de descargar el DXF de máquina.")
        plano = await db.obtener_plano_resumen(solicitud_id)
        if not plano or plano["resumen"].get("materiales_sin_medida"):
            raise HTTPException(409, "Completá las medidas de todos los materiales y recalculá el plano.")
        try:
            datos, ext = await asyncio.to_thread(preparar_descarga, archivos["dxf_zip"], solicitud_id, True)
        except ValueError:
            raise HTTPException(409, "No se pudo validar el DXF. Revisá y recalculá el plano.")
        return Response(datos, media_type="application/dxf" if ext == "dxf" else "application/zip",
                        headers={"Content-Disposition": f'attachment; filename="orden-{solicitud_id:06d}-CAM.{ext}"',
                                 "Cache-Control": "no-store"})
    archivo = await _plano_archivo_o_404(solicitud_id, "dxf_zip")
    contenido, _ = await asyncio.to_thread(preparar_descarga, archivo, solicitud_id, False)
    return Response(
        content=contenido, media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="orden-{solicitud_id:06d}-dxf.zip"'},
    )


@app.get("/dashboard/solicitudes/{solicitud_id}/plano/pdf", dependencies=[Depends(requerir_sesion)])
async def plano_pdf_endpoint(solicitud_id: int, imprimir: bool = False):
    contenido = await _plano_archivo_o_404(solicitud_id, "pdf")
    if not contenido:
        raise HTTPException(status_code=409, detail="Recalculá el plano para generar este PDF.")
    modo = "inline" if imprimir else "attachment"
    tipo = "operativo"
    return Response(
        content=contenido, media_type="application/pdf",
        headers={"Content-Disposition": f'{modo}; filename="orden-{solicitud_id:06d}-{tipo}.pdf"',
                 "Cache-Control": "no-store"},
    )


@app.get("/dashboard/solicitudes/{solicitud_id}/plano/etiquetas", dependencies=[Depends(requerir_sesion)])
async def plano_etiquetas_endpoint(solicitud_id: int):
    contenido = await _plano_archivo_o_404(solicitud_id, "etiquetas_pdf")
    if contenido is None:
        raise HTTPException(status_code=404, detail="No hay piezas colocadas para generar etiquetas")
    return Response(
        content=contenido, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="orden-{solicitud_id:06d}-etiquetas.pdf"'},
    )


# ---------------------------------------------------------------- cuentas de clientes
# Se activan solo con las variables de config.faltantes_cuentas(); mientras
# tanto estas páginas no existen (404) y el formulario sigue como siempre.

COOKIE_CLIENTE = "kutit_cliente"
DURACION_SESION_CLIENTE = 60 * 60 * 24 * 30  # 30 días
COOKIE_GOOGLE = "kutit_google"
DURACION_INGRESO_GOOGLE = 60 * 10  # para volver de Google
_intentos_email = cuentas.LimiteIntentos(maximo=8, ventana_seg=15 * 60)
_intentos_ip = cuentas.LimiteIntentos(maximo=40, ventana_seg=15 * 60)
_registros_ip = cuentas.LimiteIntentos(maximo=10, ventana_seg=60 * 60)

AVISOS_CUENTA = {
    "datos": "Guardamos tus datos.",
    "clave": "Listo: tu contraseña nueva ya está activa.",
    "clave_anulada": ("Uniste tu cuenta con Google. Por seguridad, la contraseña que tenía quedó sin efecto: "
                      "podés seguir entrando con Google o crear una nueva más abajo."),
    "google_cancelado": "No se completó el ingreso con Google.",
    "google_vencido": "Pasó demasiado tiempo. Probá ingresar de nuevo.",
}


def requerir_cuentas():
    if not config.cuentas_activas():
        raise HTTPException(status_code=404, detail="No encontrado")


def _url_base(request: Request) -> str:
    if config.PUBLIC_BASE_URL:
        return config.PUBLIC_BASE_URL
    # Railway atiende por HTTPS y le pasa la visita a la app por HTTP.
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip() or request.url.scheme
    return f"{proto}://{request.headers.get('host') or request.url.netloc}"


def _ip(request: Request) -> str:
    reenviada = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return reenviada or (request.client.host if request.client else "")


def _poner_cookie(resp: Response, request: Request, nombre: str, valor: str, max_age: int) -> None:
    resp.set_cookie(nombre, valor, max_age=max_age, httponly=True, samesite="lax",
                    secure=_url_base(request).startswith("https://"))


def _redirigir(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def _login_interno(request: Request, error: str, status_code: int):
    return templates.TemplateResponse(request, "login.html", {"error": error}, status_code=status_code)


async def cliente_actual(request: Request) -> dict | None:
    """La cuenta del cliente que está navegando, o None."""
    if not config.cuentas_activas():
        return None
    datos = security.leer_firmado("cliente", request.cookies.get(COOKIE_CLIENTE), DURACION_SESION_CLIENTE)
    if not datos or not isinstance(datos.get("id"), int):
        return None
    cliente = await db.obtener_cliente(datos["id"])
    if not cliente or not cliente["activo"] or cliente["sesion_version"] != datos.get("v"):
        return None
    return cliente


def _iniciar_sesion_cliente(resp: Response, request: Request, cliente_id: int, version: int) -> None:
    _poner_cookie(resp, request, COOKIE_CLIENTE, security.firmar("cliente", {"id": cliente_id, "v": version}),
                  DURACION_SESION_CLIENTE)


async def _entrar(request: Request, cliente: dict, siguiente: str) -> RedirectResponse:
    await db.registrar_ingreso(cliente["id"])
    destino = cuentas.destino_seguro(siguiente)
    if not cliente["telefono"]:  # las cuentas de Google llegan sin teléfono
        destino = "/mi-cuenta/completar?" + urllib.parse.urlencode({"siguiente": destino})
    resp = _redirigir(destino)
    _iniciar_sesion_cliente(resp, request, cliente["id"], cliente["sesion_version"])
    return resp


def _pagina_cuenta(request: Request, plantilla: str, contexto: dict | None = None, status_code: int = 200):
    return templates.TemplateResponse(request, plantilla, {
        "whatsapp_number": config.WHATSAPP_NUMBER, "clever_site_url": config.CLEVER_SITE_URL, **(contexto or {}),
    }, status_code=status_code)


@app.get("/ingresar", response_class=HTMLResponse, dependencies=[Depends(requerir_cuentas)])
async def ingresar_page(request: Request, siguiente: str = "", aviso: str = ""):
    siguiente = cuentas.destino_seguro(siguiente)
    if await cliente_actual(request):
        return _redirigir(siguiente)
    return _pagina_cuenta(request, "cuenta_ingresar.html", {"siguiente": siguiente, "aviso": AVISOS_CUENTA.get(aviso)})


@app.post("/ingresar", dependencies=[Depends(requerir_cuentas)])
async def ingresar(request: Request, email: str = Form(""), clave: str = Form(""), siguiente: str = Form("")):
    email = cuentas.normalizar_email(email)
    claves = (f"email:{email}", f"ip:{_ip(request)}")
    contexto = {"siguiente": cuentas.destino_seguro(siguiente), "email": email}
    if _intentos_email.bloqueado(claves[0]) or _intentos_ip.bloqueado(claves[1]):
        return _pagina_cuenta(request, "cuenta_ingresar.html", {
            **contexto, "error": "Hubo demasiados intentos. Esperá 15 minutos o ingresá con Google."}, 429)
    cliente = await db.obtener_cliente_por_email(email) if email else None
    correcta = await asyncio.to_thread(cuentas.verificar_clave, clave[:cuentas.LARGO_MAXIMO_CLAVE],
                                       cliente["clave_hash"] if cliente else None)
    if not correcta or not cliente["activo"]:
        _intentos_email.fallo(claves[0])
        _intentos_ip.fallo(claves[1])
        return _pagina_cuenta(request, "cuenta_ingresar.html", {
            **contexto, "error": "El correo o la contraseña no son correctos."}, 401)
    _intentos_email.limpiar(claves[0])
    return await _entrar(request, cliente, siguiente)


@app.get("/registrarme", response_class=HTMLResponse, dependencies=[Depends(requerir_cuentas)])
async def registrarme_page(request: Request, siguiente: str = ""):
    siguiente = cuentas.destino_seguro(siguiente)
    if await cliente_actual(request):
        return _redirigir(siguiente)
    return _pagina_cuenta(request, "cuenta_registrarme.html", {"siguiente": siguiente})


@app.post("/registrarme", dependencies=[Depends(requerir_cuentas)])
async def registrarme(request: Request, nombre: str = Form(""), telefono: str = Form(""), email: str = Form(""),
                      clave: str = Form(""), clave2: str = Form(""), acepto: str = Form(""),
                      siguiente: str = Form("")):
    nombre, telefono, email = nombre.strip(), telefono.strip(), cuentas.normalizar_email(email)
    contexto = {"siguiente": cuentas.destino_seguro(siguiente), "nombre": nombre, "telefono": telefono,
                "email": email}
    error = (cuentas.error_de_datos(nombre, telefono, email) or cuentas.error_de_clave(clave, clave2)
             or (None if acepto else "Para crear la cuenta tenés que aceptar la política de privacidad."))
    ip = f"ip:{_ip(request)}"
    if not error and _registros_ip.bloqueado(ip):
        error = "Se crearon demasiadas cuentas desde esta conexión. Probá más tarde."
    if error:
        return _pagina_cuenta(request, "cuenta_registrarme.html", {**contexto, "error": error}, 400)
    clave_hash = await asyncio.to_thread(cuentas.cifrar_clave, clave)
    cliente_id = await db.crear_cliente(nombre, email, telefono, clave_hash)
    if cliente_id is None:
        return _pagina_cuenta(request, "cuenta_registrarme.html", {
            **contexto, "error": "Ya hay una cuenta con ese correo. Ingresá con tu contraseña o con Google."}, 409)
    _registros_ip.fallo(ip)
    return await _entrar(request, await db.obtener_cliente(cliente_id), siguiente)


@app.post("/salir")
async def salir():
    resp = _redirigir("/")
    resp.delete_cookie(COOKIE_CLIENTE)
    return resp


async def _cliente_o_ingresar(request: Request, volver: str):
    """(cliente, None) o (None, redirección a /ingresar)."""
    cliente = await cliente_actual(request)
    if not cliente:
        return None, _redirigir("/ingresar?" + urllib.parse.urlencode({"siguiente": volver}))
    return cliente, None


async def _pagina_mi_cuenta(request: Request, cliente: dict, aviso: str | None = None, error: str | None = None,
                            status_code: int = 200):
    return _pagina_cuenta(request, "cuenta_mi_cuenta.html", {
        "cliente": cliente, "aviso": aviso, "error": error}, status_code)


@app.get("/mis-pedidos", response_class=HTMLResponse, dependencies=[Depends(requerir_cuentas)])
async def mis_pedidos_page(request: Request):
    cliente, ingresar_primero = await _cliente_o_ingresar(request, "/mis-pedidos")
    if ingresar_primero:
        return ingresar_primero
    pedidos = await db.listar_solicitudes_de_cliente(cliente["id"])
    for p in pedidos:
        p["titulo"] = _titulo_trabajo(p)
        p["fecha_texto"] = _fecha_solicitud(p)
        p["url"] = _url_cliente(p)
        p["estado_texto"] = ESTADOS_LABELS.get(p["estado"], p["estado"])
        if p["estado"] == "confirmada" and p["etapa_produccion"]:
            p["estado_texto"] = ETAPAS_LABELS.get(p["etapa_produccion"], p["estado_texto"])
    return _pagina_cuenta(request, "cuenta_mis_pedidos.html", {
        "cliente": cliente, "pedidos": pedidos})


@app.get("/mi-cuenta", response_class=HTMLResponse, dependencies=[Depends(requerir_cuentas)])
async def mi_cuenta_page(request: Request, ok: str = ""):
    cliente, ingresar_primero = await _cliente_o_ingresar(request, "/mi-cuenta")
    if ingresar_primero:
        return ingresar_primero
    if not cliente["telefono"]:
        return _redirigir("/mi-cuenta/completar")
    return await _pagina_mi_cuenta(request, cliente, aviso=AVISOS_CUENTA.get(ok))


@app.post("/mi-cuenta/datos", dependencies=[Depends(requerir_cuentas)])
async def mi_cuenta_datos(request: Request, nombre: str = Form(""), telefono: str = Form("")):
    cliente, ingresar_primero = await _cliente_o_ingresar(request, "/mi-cuenta")
    if ingresar_primero:
        return ingresar_primero
    nombre, telefono = nombre.strip(), telefono.strip()
    error = cuentas.error_de_datos(nombre, telefono)
    if error:
        return await _pagina_mi_cuenta(request, cliente, error=error, status_code=400)
    await db.actualizar_datos_cliente(cliente["id"], nombre, telefono)
    return _redirigir("/mi-cuenta?ok=datos")


@app.post("/mi-cuenta/clave", dependencies=[Depends(requerir_cuentas)])
async def mi_cuenta_clave(request: Request, actual: str = Form(""), nueva: str = Form(""), nueva2: str = Form("")):
    cliente, ingresar_primero = await _cliente_o_ingresar(request, "/mi-cuenta")
    if ingresar_primero:
        return ingresar_primero
    clave_intentos = f"email:{cliente['email'].lower()}"
    if cliente["clave_hash"]:
        if _intentos_email.bloqueado(clave_intentos):
            return await _pagina_mi_cuenta(request, cliente, error="Hubo demasiados intentos. Esperá 15 minutos.",
                                           status_code=429)
        if not await asyncio.to_thread(cuentas.verificar_clave, actual[:cuentas.LARGO_MAXIMO_CLAVE],
                                       cliente["clave_hash"]):
            _intentos_email.fallo(clave_intentos)
            return await _pagina_mi_cuenta(request, cliente, error="La contraseña actual no es correcta.",
                                           status_code=400)
    error = cuentas.error_de_clave(nueva, nueva2)
    if error:
        return await _pagina_mi_cuenta(request, cliente, error=error, status_code=400)
    version = await db.cambiar_clave_cliente(cliente["id"], await asyncio.to_thread(cuentas.cifrar_clave, nueva))
    resp = _redirigir("/mi-cuenta?ok=clave")
    _iniciar_sesion_cliente(resp, request, cliente["id"], version)  # las otras sesiones se cierran
    return resp


@app.get("/mi-cuenta/completar", response_class=HTMLResponse, dependencies=[Depends(requerir_cuentas)])
async def completar_page(request: Request, siguiente: str = ""):
    cliente, ingresar_primero = await _cliente_o_ingresar(request, "/mi-cuenta")
    if ingresar_primero:
        return ingresar_primero
    return _pagina_cuenta(request, "cuenta_completar.html", {
        "cliente": cliente, "siguiente": cuentas.destino_seguro(siguiente),
        "nombre": cliente["nombre"], "telefono": cliente["telefono"] or ""})


@app.post("/mi-cuenta/completar", dependencies=[Depends(requerir_cuentas)])
async def completar(request: Request, nombre: str = Form(""), telefono: str = Form(""), siguiente: str = Form("")):
    cliente, ingresar_primero = await _cliente_o_ingresar(request, "/mi-cuenta")
    if ingresar_primero:
        return ingresar_primero
    nombre, telefono = nombre.strip(), telefono.strip()
    error = cuentas.error_de_datos(nombre, telefono)
    if error:
        return _pagina_cuenta(request, "cuenta_completar.html", {
            "cliente": cliente, "siguiente": cuentas.destino_seguro(siguiente), "nombre": nombre,
            "telefono": telefono, "error": error}, 400)
    await db.actualizar_datos_cliente(cliente["id"], nombre, telefono)
    return _redirigir(cuentas.destino_seguro(siguiente))


@app.post("/pedido/{solicitud_id}/guardar", dependencies=[Depends(requerir_cuentas)])
async def guardar_pedido_en_cuenta(request: Request, solicitud_id: int, t: str = Form("")):
    """Suma a la cuenta un pedido que se hizo sin ingresar. Hace falta el
    enlace privado del pedido: quien lo tiene ya podía verlo completo."""
    solicitud = await db.obtener_solicitud(solicitud_id)
    if not solicitud or not _token_cliente_valido(solicitud, t):
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
    url = _url_cliente(solicitud)
    cliente, ingresar_primero = await _cliente_o_ingresar(request, url)
    if ingresar_primero:
        return ingresar_primero
    guardado = await db.asociar_solicitud_a_cliente(solicitud_id, cliente["id"])
    return _redirigir(url + ("&cuenta=guardado" if guardado else "&cuenta=otra"))


@app.get("/restablecer", response_class=HTMLResponse, dependencies=[Depends(requerir_cuentas)])
async def restablecer_page(request: Request, t: str = ""):
    cliente = await db.obtener_cliente_por_enlace_clave(cuentas.huella_enlace(t)) if t else None
    return _pagina_cuenta(request, "cuenta_restablecer.html", {"t": t, "valido": bool(cliente)},
                          200 if cliente else 404)


@app.post("/restablecer", dependencies=[Depends(requerir_cuentas)])
async def restablecer(request: Request, t: str = Form(""), nueva: str = Form(""), nueva2: str = Form("")):
    cliente = await db.obtener_cliente_por_enlace_clave(cuentas.huella_enlace(t)) if t else None
    if not cliente:
        return _pagina_cuenta(request, "cuenta_restablecer.html", {"t": t, "valido": False}, 404)
    error = cuentas.error_de_clave(nueva, nueva2)
    if error:
        return _pagina_cuenta(request, "cuenta_restablecer.html", {"t": t, "valido": True, "error": error}, 400)
    version = await db.cambiar_clave_cliente(cliente["id"], await asyncio.to_thread(cuentas.cifrar_clave, nueva))
    await db.registrar_ingreso(cliente["id"])
    resp = _redirigir("/mi-cuenta?ok=clave")
    _iniciar_sesion_cliente(resp, request, cliente["id"], version)
    return resp


@app.get("/privacidad", response_class=HTMLResponse)
async def privacidad_page(request: Request):
    return _pagina_cuenta(request, "privacidad.html", {"cliente": await cliente_actual(request)})


# ---------------------------------------------------------------- ingreso con Google
# Solo para los clientes (el personal entra con la clave del taller). El estado
# viaja en una cookie firmada de 10 minutos, para que nadie pueda completar el
# ingreso de otro.

def _url_vuelta_google(request: Request) -> str:
    return _url_base(request) + "/auth/google/callback"


@app.get("/auth/google", dependencies=[Depends(requerir_cuentas)])
async def google_inicio(request: Request, siguiente: str = ""):
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    resp = _redirigir(cuentas.url_google(_url_vuelta_google(request), state, nonce))
    _poner_cookie(resp, request, COOKIE_GOOGLE,
                  security.firmar("google", {"s": state, "n": nonce, "d": cuentas.destino_seguro(siguiente)}),
                  DURACION_INGRESO_GOOGLE)
    return resp


@app.get("/auth/google/callback", dependencies=[Depends(requerir_cuentas)])
async def google_vuelta(request: Request, code: str = "", state: str = "", error: str = ""):
    datos = security.leer_firmado("google", request.cookies.get(COOKIE_GOOGLE), DURACION_INGRESO_GOOGLE)
    resp = await _resolver_google(request, datos, code, state, error)
    resp.delete_cookie(COOKIE_GOOGLE)
    return resp


async def _resolver_google(request: Request, datos: dict | None, code: str, state: str, error: str):
    if not datos or not state or not secrets.compare_digest(state, str(datos.get("s", ""))):
        return _redirigir("/ingresar?aviso=google_vencido")
    destino = datos["d"]
    if error or not code:
        return _redirigir("/ingresar?" + urllib.parse.urlencode({"aviso": "google_cancelado", "siguiente": destino}))
    try:
        google = await asyncio.to_thread(cuentas.datos_de_google, code, _url_vuelta_google(request), datos["n"])
    except cuentas.GoogleError as exc:
        return _pagina_cuenta(request, "cuenta_ingresar.html", {"siguiente": destino, "error": str(exc)}, 400)

    cliente = await db.obtener_cliente_por_google(google["sub"])
    if not cliente:
        cliente = await db.obtener_cliente_por_email(google["email"])
        if cliente and cliente["google_sub"]:
            return _pagina_cuenta(request, "cuenta_ingresar.html", {
                "siguiente": destino,
                "error": "Ese correo ya está unido a otra cuenta de Google. Escribinos por WhatsApp."}, 409)
        if cliente:
            # La cuenta se creó con contraseña y ese correo nunca se comprobó: si
            # la creó otra persona con este correo, pierde el acceso.
            anular = not cliente["email_verificado"] and bool(cliente["clave_hash"])
            await db.vincular_google(cliente["id"], google["sub"], anular_clave=anular)
            if anular:
                destino = "/mi-cuenta?ok=clave_anulada"
        else:
            await db.crear_cliente(google["nombre"], google["email"], None, google_sub=google["sub"],
                                   email_verificado=True)
        cliente = await db.obtener_cliente_por_google(google["sub"])
    if not cliente or not cliente["activo"]:
        return _pagina_cuenta(request, "cuenta_ingresar.html", {
            "siguiente": destino, "error": "No pudimos abrir tu cuenta. Escribinos por WhatsApp."}, 403)
    return await _entrar(request, cliente, destino)


# ---------------------------------------------------------------- panel: cuentas de clientes

@app.get("/dashboard/clientes", response_class=HTMLResponse)
async def clientes_page(request: Request, q: str = ""):
    if not sesion_activa(request):
        return templates.TemplateResponse(request, "login.html")
    activas = config.cuentas_activas()
    return templates.TemplateResponse(request, "clientes.html", {
        # Con las cuentas apagadas el panel queda abierto: no se listan.
        "clientes": await db.listar_clientes(q.strip()[:100]) if activas else [],
        "q": q, "faltantes": config.faltantes_cuentas(), "active_nav": "clientes",
        "url_vuelta_google": _url_vuelta_google(request), "hora_argentina": _HORA_ARGENTINA,
    })


@app.post("/dashboard/clientes/{cliente_id}/enlace-clave",
          dependencies=[Depends(requerir_sesion), Depends(requerir_cuentas)])
async def enlace_clave_cliente(request: Request, cliente_id: int):
    """Enlace de un solo uso, válido 24 horas, para que el cliente cree una
    contraseña nueva. El taller se lo manda por WhatsApp."""
    cliente = await db.obtener_cliente(cliente_id)
    if not cliente:
        raise HTTPException(status_code=404, detail="Cuenta no encontrada")
    clave, huella = cuentas.nuevo_enlace_clave()
    await db.guardar_enlace_clave(cliente_id, huella, cuentas.VIGENCIA_ENLACE_CLAVE)
    url = f"{_url_base(request)}/restablecer?t={clave}"
    texto = (f"Hola {cliente['nombre'].split(' ')[0]}! Para crear tu nueva contraseña de Clever CNC entrá acá "
             f"(vale por 24 horas y una sola vez): {url}")
    return {"url": url, "telefono": cliente["telefono"], "whatsapp": "https://wa.me/?" + urllib.parse.urlencode(
        {"text": texto}, quote_via=urllib.parse.quote)}
