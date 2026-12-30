"""Lista de materiales y precios de servicios de Odoo, guardada en la base.

El formulario del cliente y el panel leen siempre lo guardado: cargan al
instante aunque Odoo esté lento, caído o mal configurado. Una tarea de
fondo le pide la lista a Odoo al arrancar y cada INTERVALO_SEG (y el panel
puede pedirla en el momento con "Actualizar ahora"). Si Odoo falla, queda
la última lista buena y se anota el motivo, que se ve en Panel → Precios.
"""

from __future__ import annotations

import asyncio
import logging

import db
import odoo_client

INTERVALO_SEG = 600

MATERIALES = "materiales"
SERVICIOS = "precios_servicios"
_SIN_PRECIOS = {"corte": None, "canto": None}

log = logging.getLogger("kutit.cache_odoo")
_candado: asyncio.Lock | None = None


async def _traer(clave: str, funcion) -> str | None:
    """Pide un dato a Odoo y lo guarda. Devuelve el error, o None si salió bien."""
    try:
        datos = await asyncio.to_thread(funcion)
    except odoo_client.OdooError as exc:
        error = str(exc)
        log.warning("No se pudo actualizar %s desde Odoo: %s", clave, error)
    except Exception as exc:  # un error nuestro no puede dejar la lista sin actualizar para siempre
        error = f"Error inesperado al leer Odoo ({type(exc).__name__})."
        log.exception("Error inesperado al actualizar %s desde Odoo", clave)
    else:
        await db.guardar_cache_odoo(clave, datos)
        return None
    await db.anotar_error_cache_odoo(clave, error)
    return error


async def actualizar() -> str | None:
    """Trae de Odoo los materiales y los precios de corte y canto y los
    guarda. Devuelve el motivo si algo falló (lo que salió bien se guarda
    igual), o None."""
    global _candado
    if _candado is None:
        _candado = asyncio.Lock()
    async with _candado:
        errores = [
            await _traer(MATERIALES, odoo_client.listar_materiales),
            await _traer(SERVICIOS, odoo_client.obtener_precios_servicios),
        ]
    errores = list(dict.fromkeys(e for e in errores if e))
    return " · ".join(errores) or None


async def actualizar_cada_tanto() -> None:
    """Tarea de fondo: actualiza al arrancar y después cada INTERVALO_SEG."""
    while True:
        try:
            await actualizar()
        except Exception:  # por ejemplo, la base no responde: se reintenta en la próxima vuelta
            log.exception("Falló la actualización de la lista de Odoo")
        await asyncio.sleep(INTERVALO_SEG)


async def materiales() -> list[dict] | None:
    """La última lista de materiales que mandó Odoo, o None si nunca llegó ninguna."""
    fila = await db.obtener_cache_odoo(MATERIALES)
    return fila["datos"] if fila and fila["datos"] is not None else None


async def precios_servicios() -> dict:
    """Los últimos precios de corte y canto que mandó Odoo (None si no hay)."""
    fila = await db.obtener_cache_odoo(SERVICIOS)
    datos = fila["datos"] if fila and fila["datos"] else {}
    return {**_SIN_PRECIOS, **datos}


async def estado() -> dict:
    """Para el panel: cuándo se actualizó por última vez y si Odoo está fallando."""
    filas = [await db.obtener_cache_odoo(clave) for clave in (MATERIALES, SERVICIOS)]
    hechas = [f["actualizado_en"] for f in filas if f and f["actualizado_en"]]
    intentos = [f["ultimo_intento"] for f in filas if f and f["ultimo_intento"]]
    errores = list(dict.fromkeys(f["error"] for f in filas if f and f["error"]))
    return {
        "actualizado_en": min(hechas) if hechas else None,
        "ultimo_intento": max(intentos) if intentos else None,
        "error": " · ".join(errores) or None,
        "intervalo_min": INTERVALO_SEG // 60,
    }
