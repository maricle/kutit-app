import http.client
import xmlrpc.client
from xml.parsers.expat import ExpatError

import calculos
import config

#: Máximo que se espera a Odoo en cada llamada. Sin esto, un Odoo colgado
#: dejaría colgado también el pedido del cliente.
TIMEOUT_SEG = 30


class OdooError(Exception):
    """Cualquier problema con Odoo: el que llama decide qué hacer (usar la
    lista guardada, guardar el pedido sin presupuesto, mostrar el motivo)."""


class OdooRechazo(OdooError):
    """Odoo respondió, pero rechazó la operación (xmlrpc Fault): un registro
    que ya no existe, un campo que no reconoce, falta de permisos."""


class _ConTiempoLimite:
    def make_connection(self, host):
        conexion = super().make_connection(host)
        conexion.timeout = TIMEOUT_SEG
        return conexion


class _Transporte(_ConTiempoLimite, xmlrpc.client.Transport):
    pass


class _TransporteSeguro(_ConTiempoLimite, xmlrpc.client.SafeTransport):
    pass


def _proxy(servicio: str) -> xmlrpc.client.ServerProxy:
    url = f"{config.ODOO_URL}/xmlrpc/2/{servicio}"
    transporte = _TransporteSeguro() if url.lower().startswith("https://") else _Transporte()
    return xmlrpc.client.ServerProxy(url, transport=transporte)


def _traducir(exc: Exception) -> OdooError:
    """El error de conexión o de protocolo, como OdooError con un motivo que
    se entienda en el panel."""
    if isinstance(exc, xmlrpc.client.Fault):
        lineas = [l.strip() for l in str(exc.faultString or "").splitlines() if l.strip()]
        return OdooRechazo(f"Odoo rechazó la operación: {(lineas[-1] if lineas else exc.faultCode)}"[:300])
    if isinstance(exc, xmlrpc.client.ProtocolError):
        if exc.errcode in (301, 302, 303, 307, 308):
            destino = (exc.headers.get("Location") if exc.headers else None) or ""
            base = destino.split("/xmlrpc/")[0]
            sugerencia = f" Cambiá ODOO_URL a {base}" if base else " Revisá ODOO_URL"
            return OdooError(f"Odoo redirige la conexión (HTTP {exc.errcode}).{sugerencia} en Railway.")
        return OdooError(f"Odoo respondió con un error HTTP {exc.errcode} ({exc.errmsg}).")
    if isinstance(exc, TimeoutError):
        return OdooError(f"Odoo no respondió en {TIMEOUT_SEG} segundos.")
    if isinstance(exc, ExpatError):
        return OdooError("Odoo respondió algo que no es una respuesta de la API (¿página de mantenimiento?).")
    return OdooError(f"No se pudo conectar con Odoo: {exc}"[:300])


def _rpc(metodo, *args):
    try:
        return metodo(*args)
    except (xmlrpc.client.Error, OSError, http.client.HTTPException, ExpatError) as exc:
        raise _traducir(exc) from exc


def _conectar():
    if not (config.ODOO_URL and config.ODOO_DB and config.ODOO_USERNAME and config.ODOO_API_KEY):
        raise OdooError(
            "Falta configurar la conexión a Odoo (ODOO_URL / ODOO_DB / ODOO_USERNAME / ODOO_API_KEY)"
        )
    common = _proxy("common")
    uid = _rpc(common.authenticate, config.ODOO_DB, config.ODOO_USERNAME, config.ODOO_API_KEY, {})
    if not uid:
        raise OdooError("Odoo rechazó las credenciales")
    return uid, _proxy("object")


def _llamar(models, uid, modelo, metodo, *args, **kwargs):
    return _rpc(models.execute_kw, config.ODOO_DB, uid, config.ODOO_API_KEY, modelo, metodo, list(args), kwargs)


def _buscar_o_crear_partner(models, uid, solicitud: dict) -> int:
    """Identifica al cliente por teléfono: usa el res.partner existente con
    ese teléfono si lo encuentra, o crea uno nuevo. Así Odoo acumula el
    historial real de cada cliente en vez de agrupar todo bajo un partner
    genérico de "Consumidor final"."""
    telefono = (solicitud.get("telefono") or "").strip()
    if telefono:
        encontrados = _llamar(
            models, uid, "res.partner", "search", [["phone", "=", telefono]], limit=1
        )
        if encontrados:
            return encontrados[0]

    return _llamar(
        models, uid, "res.partner", "create",
        {
            "name": solicitud.get("contacto") or telefono or "Cliente web",
            "phone": telefono or False,
            "email": solicitud.get("email") or False,
        },
    )


def _describir_cortes(cortes):
    lineas = []
    for c in cortes:
        cantos = sum([bool(c["canto_1"]), bool(c["canto_2"]), bool(c["canto_3"]), bool(c["canto_4"])])
        detalle = f"- {c['cantidad']} x {c['descripcion'] or 'sin descripción'} ({c['alto']}x{c['ancho']} mm)"
        if cantos:
            detalle += f" - {cantos} canto(s)"
        if c.get("material"):
            detalle += f" - {c['material']}"
        lineas.append(detalle)
    return "\n".join(lineas)


def _resolver_variante(models, uid, id_dado):
    """Acepta un id de product.template (caso normal: los ids que configuramos
    y los que devuelve listar_materiales son de product.template) o, si no
    existe como plantilla, de product.product. Devuelve (id de product.product,
    list_price).

    Importante: product.product y product.template tienen secuencias de id
    independientes, así que un mismo número puede existir en los dos modelos
    apuntando a productos distintos — por eso hay que resolver primero por
    product.template (que es el caso real) y no al revés."""
    plantillas = _llamar(
        models, uid, "product.template", "read", [id_dado],
        fields=["list_price", "product_variant_id"],
    )
    if plantillas and plantillas[0].get("product_variant_id"):
        return plantillas[0]["product_variant_id"][0], plantillas[0]["list_price"]

    variantes = _llamar(models, uid, "product.product", "read", [id_dado], fields=["list_price"])
    if variantes:
        return id_dado, variantes[0]["list_price"]

    return None, None


def listar_materiales() -> list[dict]:
    uid, models = _conectar()
    productos = _llamar(
        models, uid, "product.template", "search_read",
        [
            ["public_categ_ids", "in", [config.ODOO_CATEGORIA_MATERIALES_ID]],
            ["sale_ok", "=", True],
            ["is_published", "=", True],
        ],
        fields=["id", "name", "list_price"],
    )
    return [{"id": p["id"], "nombre": p["name"], "precio": p["list_price"]} for p in productos]


def obtener_precios_servicios() -> dict:
    uid, models = _conectar()
    _, precio_corte = _resolver_variante(models, uid, config.ODOO_PRODUCT_CORTE_ID)
    _, precio_canto = _resolver_variante(models, uid, config.ODOO_PRODUCT_CANTO_ID)
    return {"corte": precio_corte, "canto": precio_canto}


#: Estados de sale.order en los que la cotización todavía no se confirmó
#: como venta — en estos casos "reenviar" actualiza la misma cotización en
#: vez de duplicarla. "sale"/"done" (ya confirmada) o "cancel" quedan afuera
#: a propósito: no se pisa una venta ya cerrada.
_ESTADOS_NO_CONFIRMADOS = ("draft", "sent")


def _estado_pedido_existente(models, uid, pedido_id: int) -> str | None:
    """Estado actual de una cotización ya enviada, o None si ya no existe
    en Odoo (se borró a mano)."""
    try:
        registros = _llamar(models, uid, "sale.order", "read", [pedido_id], fields=["state"])
    except OdooRechazo:
        return None
    return registros[0]["state"] if registros else None


def _linea_corte(solicitud):
    """Odoo tiene CNC en unidades. Una unidad equivale al mecanizado del trabajo completo."""
    tipo = solicitud.get("tipo_corte", "router")
    servicio = solicitud.get("servicio_corte")
    if tipo == "vertical":
        if servicio is None:
            raise OdooError("Falta calcular las pasadas de la sierra.")
        return config.ODOO_PRODUCT_CORTE_ID, {
            "product_uom_qty": servicio["cortes"], "name": "Corte recto con sierra vertical",
        }
    if tipo == "router":
        if servicio is None:
            raise OdooError("Falta el tiempo de mecanizado del router.")
        return config.ODOO_PRODUCT_CNC_ID, {
            "product_uom_qty": 1,
            "price_unit": servicio["importe"],
            "name": f"Corte CNC · {servicio['minutos']:.2f} min a ${servicio['tarifa_hora']}/h",
        }
    return config.ODOO_PRODUCT_CORTE_ID, {
        "product_uom_qty": round(calculos.metros_corte(solicitud["cortes"]), 2),
        "name": "Servicio de corte Láser",
    }


def crear_presupuesto(solicitud: dict) -> dict:
    uid, models = _conectar()
    producto, linea = _linea_corte(solicitud)
    variante, precio = _resolver_variante(models, uid, producto)
    if not variante:
        raise OdooError(f"No se encontró el producto de corte de Odoo (id {producto})")
    linea["product_id"] = variante
    linea["name"] += f" - Solicitud #{solicitud['id']}\n{_describir_cortes(solicitud['cortes'])}"
    lineas_valores = [linea] if linea["product_uom_qty"] > 0 else []
    if solicitud.get("tipo_corte") == "vertical":
        linea["price_unit"] = solicitud.get("tarifas", {}).get("corte", precio)
    if solicitud["metros_canto"] > 0:
        canto_id, precio_canto = _resolver_variante(models, uid, config.ODOO_PRODUCT_CANTO_ID)
        if not canto_id:
            raise OdooError("Falta el producto de pegado de canto en Odoo.")
        lineas_valores.append({
            "product_id": canto_id, "product_uom_qty": solicitud["metros_canto"],
            "price_unit": solicitud.get("tarifas", {}).get("canto", precio_canto),
            "name": "Servicio de pegado de canto Simple",
        })

    for material in solicitud.get("materiales_odoo") or []:
        producto_material_id, _ = _resolver_variante(models, uid, material["odoo_id"])
        if not producto_material_id:
            raise OdooError("Falta un material del pedido en Odoo.")
        lineas_valores.append({
            "product_id": producto_material_id, "product_uom_qty": material["placas"],
            "name": material.get("nombre") or "Placa",
        })
    if not lineas_valores:
        raise OdooError("No hay conceptos para presupuestar.")

    partner_id = _buscar_o_crear_partner(models, uid, solicitud)
    titulo = f"{solicitud['contacto']} - {solicitud['telefono']}"

    pedido_existente_id = solicitud.get("odoo_pedido_id")
    if pedido_existente_id:
        estado = _estado_pedido_existente(models, uid, pedido_existente_id)
        if estado in _ESTADOS_NO_CONFIRMADOS:
            # Todavía es una cotización sin confirmar: se actualiza en vez
            # de crear una duplicada. (5, 0, 0) borra las líneas actuales
            # antes de agregar las nuevas, en el mismo write.
            _llamar(
                models, uid, "sale.order", "write", [pedido_existente_id],
                {
                    "partner_id": partner_id,
                    "x_studio_titulo": titulo,
                    "order_line": [(5, 0, 0)] + [(0, 0, v) for v in lineas_valores],
                },
            )
            pedido = _llamar(models, uid, "sale.order", "read", [pedido_existente_id], fields=["name"])[0]
            return {"odoo_pedido_id": pedido_existente_id, "odoo_pedido_nombre": pedido["name"]}
        # Ya confirmada (o cancelada/borrada): no se toca, se crea una nueva abajo.

    pedido_id = _llamar(
        models, uid, "sale.order", "create",
        {
            "partner_id": partner_id,
            "x_studio_titulo": titulo,
            "order_line": [(0, 0, v) for v in lineas_valores],
        },
    )
    pedido = _llamar(models, uid, "sale.order", "read", [pedido_id], fields=["name"])[0]

    return {"odoo_pedido_id": pedido_id, "odoo_pedido_nombre": pedido["name"]}
