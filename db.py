import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import asyncpg

import config

_pool: asyncpg.Pool | None = None


def _decimal_limpio(valor: float) -> Decimal:
    """Convierte un float de JS a Decimal pasando por su representación en
    texto (`str(round(valor, 2))`), no por su valor binario exacto —
    `Decimal(0.45)` da 0.450000000000000011102230246251565404236316680908203125
    porque 0.45 no es representable exacto en binario; así queda limpio
    para guardarlo en una columna NUMERIC."""
    return Decimal(str(round(valor, 2)))

SCHEMA_SOLICITUDES = """
CREATE TABLE IF NOT EXISTS solicitudes (
    id SERIAL PRIMARY KEY,
    contacto TEXT NOT NULL,
    telefono TEXT NOT NULL,
    email TEXT,
    fecha TEXT,
    con_material INTEGER NOT NULL DEFAULT 1,
    material TEXT,
    estado TEXT NOT NULL DEFAULT 'esperando_confirmacion_whatsapp',
    etapa_produccion TEXT,
    motivo_cancelacion TEXT,
    odoo_pedido_id INTEGER,
    odoo_pedido_nombre TEXT,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

SCHEMA_LINEAS = """
CREATE TABLE IF NOT EXISTS lineas_corte (
    id SERIAL PRIMARY KEY,
    solicitud_id INTEGER NOT NULL REFERENCES solicitudes(id),
    descripcion TEXT,
    cantidad INTEGER DEFAULT 1,
    alto INTEGER,
    ancho INTEGER,
    canto_1 INTEGER DEFAULT 0,
    canto_2 INTEGER DEFAULT 0,
    canto_3 INTEGER DEFAULT 0,
    canto_4 INTEGER DEFAULT 0,
    rotar INTEGER DEFAULT 1
);
"""

SCHEMA_MEDIDAS_MATERIAL = """
CREATE TABLE IF NOT EXISTS medidas_material (
    odoo_id INTEGER PRIMARY KEY,
    nombre TEXT,
    ancho INTEGER,
    largo INTEGER,
    habilitado INTEGER NOT NULL DEFAULT 1
);
"""

SCHEMA_MATERIALES_MANUALES = """
CREATE TABLE IF NOT EXISTS materiales_manuales (
    id SERIAL PRIMARY KEY,
    categoria TEXT NOT NULL DEFAULT 'material',
    nombre TEXT NOT NULL,
    precio NUMERIC,
    ancho INTEGER,
    largo INTEGER,
    habilitado INTEGER NOT NULL DEFAULT 1
);
"""

SCHEMA_CONFIGURACION_MAQUINA = """
CREATE TABLE IF NOT EXISTS configuracion_maquina (
    id INTEGER PRIMARY KEY DEFAULT 1,
    kerf_mm NUMERIC NOT NULL DEFAULT 4,
    margen_mm NUMERIC NOT NULL DEFAULT 0,
    modo_canto TEXT NOT NULL DEFAULT 'agregar',
    espesor_canto_default_mm NUMERIC NOT NULL DEFAULT 0.45,
    canto_umbral_mm NUMERIC NOT NULL DEFAULT 0,
    CONSTRAINT configuracion_maquina_una_fila CHECK (id = 1)
);
"""

SCHEMA_PLANOS_GENERADOS = """
CREATE TABLE IF NOT EXISTS planos_generados (
    solicitud_id INTEGER PRIMARY KEY REFERENCES solicitudes(id) ON DELETE CASCADE,
    generado_en TIMESTAMPTZ NOT NULL DEFAULT now(),
    resumen JSONB NOT NULL,
    dxf_zip BYTEA NOT NULL,
    pdf BYTEA NOT NULL,
    etiquetas_pdf BYTEA
);
"""


SCHEMA_EMPRESA = """
CREATE TABLE IF NOT EXISTS empresa (
    id INTEGER PRIMARY KEY DEFAULT 1,
    nombre TEXT,
    telefono TEXT,
    direccion TEXT,
    logo BYTEA,
    logo_actualizado_en TIMESTAMPTZ,
    CONSTRAINT empresa_una_fila CHECK (id = 1)
);
"""


# Cuentas de los clientes externos. La contraseña se guarda cifrada (ver
# cuentas.py) y puede faltar si la cuenta entra solo con Google.
# email_verificado: lo confirmó Google. sesion_version: al cambiarla se cierran
# todas las sesiones abiertas de esa cuenta. reset_huella: del enlace para crear
# una contraseña nueva (la base guarda la huella, no el enlace).
SCHEMA_CLIENTES = """
CREATE TABLE IF NOT EXISTS clientes (
    id SERIAL PRIMARY KEY,
    nombre TEXT NOT NULL,
    email TEXT NOT NULL,
    telefono TEXT,
    clave_hash TEXT,
    google_sub TEXT UNIQUE,
    email_verificado BOOLEAN NOT NULL DEFAULT FALSE,
    sesion_version INTEGER NOT NULL DEFAULT 1,
    reset_huella TEXT,
    reset_vence TIMESTAMPTZ,
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    creado_en TIMESTAMPTZ NOT NULL DEFAULT now(),
    ultimo_ingreso TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS clientes_email_unico ON clientes (lower(email));
"""

# Última respuesta buena de Odoo por clave ("materiales", "precios_servicios"),
# para no depender de Odoo en cada página (ver cache_odoo.py).
SCHEMA_CACHE_ODOO = """
CREATE TABLE IF NOT EXISTS cache_odoo (
    clave TEXT PRIMARY KEY,
    datos JSONB,
    actualizado_en TIMESTAMPTZ,
    ultimo_intento TIMESTAMPTZ NOT NULL DEFAULT now(),
    error TEXT
);
"""


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(dsn=config.DATABASE_URL)
    return _pool


async def init_db():
    pool = await get_pool()
    async with pool.acquire() as con:
        await con.execute(SCHEMA_SOLICITUDES)
        await con.execute(SCHEMA_LINEAS)
        await con.execute(SCHEMA_MEDIDAS_MATERIAL)
        await con.execute(SCHEMA_MATERIALES_MANUALES)
        await con.execute(SCHEMA_CONFIGURACION_MAQUINA)
        await con.execute(SCHEMA_PLANOS_GENERADOS)
        await con.execute(SCHEMA_EMPRESA)
        await con.execute(SCHEMA_CLIENTES)
        await con.execute(SCHEMA_CACHE_ODOO)
        await con.execute("INSERT INTO empresa (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
        for columna in (
            "odoo_pedido_id INTEGER",
            "odoo_pedido_nombre TEXT",
            "con_material INTEGER NOT NULL DEFAULT 1",
            "material_id INTEGER",
            "material_manual_id INTEGER",
            "espesor_canto_mm NUMERIC",
            # Nombre del trabajo ("Placard del dormitorio"). NULL = se arma con el material.
            "titulo TEXT",
        ):
            await con.execute(f"ALTER TABLE solicitudes ADD COLUMN IF NOT EXISTS {columna}")
        # Material por pieza (NULL = el material principal de la solicitud).
        # Clave del enlace privado del cliente (/pedido/{id}?t=...). El default
        # es volátil: cada pedido, también los ya existentes, recibe la suya.
        await con.execute(
            "ALTER TABLE solicitudes ADD COLUMN IF NOT EXISTS token_publico TEXT NOT NULL "
            "DEFAULT replace(gen_random_uuid()::text, '-', '')"
        )
        # Cuenta del cliente que hizo el pedido (NULL = sin cuenta).
        await con.execute(
            "ALTER TABLE solicitudes ADD COLUMN IF NOT EXISTS cliente_id INTEGER "
            "REFERENCES clientes(id) ON DELETE SET NULL"
        )
        await con.execute("CREATE INDEX IF NOT EXISTS solicitudes_cliente_id ON solicitudes (cliente_id)")
        # Los pedidos que ya existían se cortaban con la router.
        await con.execute(
            "ALTER TABLE solicitudes ADD COLUMN IF NOT EXISTS tipo_corte TEXT NOT NULL DEFAULT 'router'"
        )
        # kerf_mm y margen_mm (sin prefijo) son los de la router.
        for columna in ("vertical_kerf_mm NUMERIC NOT NULL DEFAULT 4",
                        "vertical_margen_mm NUMERIC NOT NULL DEFAULT 10",
                        "laser_kerf_mm NUMERIC NOT NULL DEFAULT 0.2", "laser_margen_mm NUMERIC NOT NULL DEFAULT 0.2",
                        "router_avance_mm_min DOUBLE PRECISION", "router_pasadas INTEGER"):
            await con.execute(f"ALTER TABLE configuracion_maquina ADD COLUMN IF NOT EXISTS {columna}")
        # imagenes: PNG en base64 de cada placa, del mismo cálculo que los
        # archivos. huella: identifica el pedido con el que se calculó.
        # pdf_cliente: el PDF sin las métricas de facturación internas.
        for columna in ("imagenes JSONB", "huella TEXT", "pdf_cliente BYTEA"):
            await con.execute(f"ALTER TABLE planos_generados ADD COLUMN IF NOT EXISTS {columna}")
        # forma: contorno real de una pieza no rectangular (ver formas.py).
        for columna in ("material TEXT", "material_id INTEGER", "material_manual_id INTEGER", "forma JSONB"):
            await con.execute(f"ALTER TABLE lineas_corte ADD COLUMN IF NOT EXISTS {columna}")
        await con.execute(
            "ALTER TABLE medidas_material ADD COLUMN IF NOT EXISTS habilitado INTEGER NOT NULL DEFAULT 1"
        )
        await con.execute(
            "ALTER TABLE medidas_material ADD COLUMN IF NOT EXISTS precio_manual NUMERIC"
        )
        await con.execute(
            "ALTER TABLE medidas_material ADD COLUMN IF NOT EXISTS tiene_veta INTEGER NOT NULL DEFAULT 0"
        )
        await con.execute(
            "ALTER TABLE materiales_manuales ADD COLUMN IF NOT EXISTS categoria TEXT NOT NULL DEFAULT 'material'"
        )
        await con.execute(
            "ALTER TABLE materiales_manuales ADD COLUMN IF NOT EXISTS tiene_veta INTEGER NOT NULL DEFAULT 0"
        )
        await con.execute(
            "INSERT INTO configuracion_maquina (id) VALUES (1) ON CONFLICT (id) DO NOTHING"
        )


async def close_db():
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def _rows_a_dicts(rows):
    return [dict(r) for r in rows]


async def _insertar_linea(con, solicitud_id: int, c) -> None:
    await con.execute(
        """INSERT INTO lineas_corte
           (solicitud_id, descripcion, cantidad, alto, ancho, canto_1, canto_2, canto_3, canto_4, rotar,
            material, material_id, material_manual_id, forma)
           VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14::jsonb)""",
        solicitud_id, c.descripcion, c.cantidad, c.alto, c.ancho,
        int(c.canto_1), int(c.canto_2), int(c.canto_3), int(c.canto_4), int(c.rotar),
        c.material or None, c.material_id, c.material_manual_id,
        json.dumps(c.forma.model_dump()) if c.forma else None,
    )


def _linea_a_dict(fila) -> dict:
    linea = dict(fila)
    # asyncpg devuelve JSONB como texto si no se registra un codec.
    if isinstance(linea.get("forma"), str):
        linea["forma"] = json.loads(linea["forma"])
    return linea


def _hoy_argentina() -> str:
    """Fecha de hoy en Argentina (UTC-3, sin horario de verano) como YYYY-MM-DD.
    El servidor corre en UTC: sin esto, después de las 21 h saldría mañana."""
    return (datetime.now(timezone.utc) - timedelta(hours=3)).date().isoformat()


async def crear_solicitud(datos, cliente_id: int | None = None) -> int:
    pool = await get_pool()
    async with pool.acquire() as con, con.transaction():
        solicitud_id = await con.fetchval(
            """INSERT INTO solicitudes
               (contacto, telefono, email, fecha, con_material, material, material_id, material_manual_id,
                tipo_corte, estado, cliente_id, titulo)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'esperando_confirmacion_whatsapp', $10, $11)
               RETURNING id""",
            datos.contacto, datos.telefono, datos.email, datos.fecha or _hoy_argentina(),
            int(datos.con_material), datos.material, datos.material_id, datos.material_manual_id,
            datos.tipo_corte.value, cliente_id, datos.titulo,
        )
        for c in datos.cortes:
            await _insertar_linea(con, solicitud_id, c)
    return solicitud_id


async def obtener_solicitud(solicitud_id: int):
    pool = await get_pool()
    fila = await pool.fetchrow("SELECT * FROM solicitudes WHERE id = $1", solicitud_id)
    if not fila:
        return None
    solicitud = dict(fila)
    lineas = await pool.fetch(
        "SELECT * FROM lineas_corte WHERE solicitud_id = $1 ORDER BY id", solicitud_id
    )
    solicitud["cortes"] = [_linea_a_dict(f) for f in lineas]
    return solicitud


async def listar_solicitudes():
    pool = await get_pool()
    filas = await pool.fetch("SELECT * FROM solicitudes ORDER BY creado_en DESC")
    return _rows_a_dicts(filas)


async def actualizar_solicitud(solicitud_id: int, datos):
    pool = await get_pool()
    async with pool.acquire() as con, con.transaction():
        campos, valores = [], []
        for campo in ("contacto", "telefono", "email", "fecha", "espesor_canto_mm", "titulo"):
            valor = getattr(datos, campo, None)
            if valor is not None:
                valores.append(_decimal_limpio(valor) if campo == "espesor_canto_mm" else valor)
                campos.append(f"{campo} = ${len(valores)}")
        if datos.tipo_corte is not None:
            valores.append(datos.tipo_corte.value)
            campos.append(f"tipo_corte = ${len(valores)}")
        if datos.con_material is not None:
            # material/material_id/material_manual_id sólo tienen sentido junto con
            # con_material, y a diferencia de los campos de arriba sí necesitan poder
            # limpiarse a NULL (ej. al pasar de un material de Odoo a uno manual) —
            # por eso van siempre los cuatro juntos en vez de saltear los que sean None.
            valores.append(int(datos.con_material))
            campos.append(f"con_material = ${len(valores)}")
            valores.append(datos.material)
            campos.append(f"material = ${len(valores)}")
            valores.append(datos.material_id)
            campos.append(f"material_id = ${len(valores)}")
            valores.append(datos.material_manual_id)
            campos.append(f"material_manual_id = ${len(valores)}")
        if campos:
            valores.append(solicitud_id)
            await con.execute(
                f"UPDATE solicitudes SET {', '.join(campos)} WHERE id = ${len(valores)}", *valores
            )

        if datos.cortes is not None:
            await con.execute("DELETE FROM lineas_corte WHERE solicitud_id = $1", solicitud_id)
            for c in datos.cortes:
                await _insertar_linea(con, solicitud_id, c)


async def confirmar_solicitud(solicitud_id: int):
    pool = await get_pool()
    await pool.execute(
        "UPDATE solicitudes SET estado = 'confirmada', etapa_produccion = 'por_hacer' WHERE id = $1",
        solicitud_id,
    )


async def cancelar_solicitud(solicitud_id: int, motivo: str | None):
    pool = await get_pool()
    await pool.execute(
        "UPDATE solicitudes SET estado = 'cancelada', motivo_cancelacion = $1 WHERE id = $2",
        motivo, solicitud_id,
    )


async def mover_etapa(solicitud_id: int, etapa: str):
    pool = await get_pool()
    await pool.execute("UPDATE solicitudes SET etapa_produccion = $1 WHERE id = $2", etapa, solicitud_id)


async def eliminar_solicitud(solicitud_id: int):
    pool = await get_pool()
    async with pool.acquire() as con, con.transaction():
        await con.execute("DELETE FROM lineas_corte WHERE solicitud_id = $1", solicitud_id)
        await con.execute("DELETE FROM solicitudes WHERE id = $1", solicitud_id)


async def guardar_odoo_pedido(solicitud_id: int, odoo_pedido_id: int, odoo_pedido_nombre: str):
    pool = await get_pool()
    await pool.execute(
        "UPDATE solicitudes SET odoo_pedido_id = $1, odoo_pedido_nombre = $2 WHERE id = $3",
        odoo_pedido_id, odoo_pedido_nombre, solicitud_id,
    )


async def listar_medidas_materiales():
    pool = await get_pool()
    filas = await pool.fetch("SELECT * FROM medidas_material")
    return {f["odoo_id"]: dict(f) for f in filas}


async def obtener_medida_material(odoo_id: int):
    pool = await get_pool()
    fila = await pool.fetchrow("SELECT * FROM medidas_material WHERE odoo_id = $1", odoo_id)
    return dict(fila) if fila else None


async def eliminar_medida_material(odoo_id: int):
    pool = await get_pool()
    await pool.execute("DELETE FROM medidas_material WHERE odoo_id = $1", odoo_id)


async def guardar_medida_material(
    odoo_id: int,
    nombre: str,
    ancho: int | None,
    largo: int | None,
    habilitado: bool,
    precio_manual: float | None = None,
    tiene_veta: bool = False,
):
    pool = await get_pool()
    await pool.execute(
        """INSERT INTO medidas_material (odoo_id, nombre, ancho, largo, habilitado, precio_manual, tiene_veta)
           VALUES ($1, $2, $3, $4, $5, $6, $7)
           ON CONFLICT (odoo_id) DO UPDATE SET nombre = $2, ancho = $3, largo = $4, habilitado = $5, precio_manual = $6, tiene_veta = $7""",
        odoo_id, nombre, ancho, largo, int(habilitado),
        _decimal_limpio(precio_manual) if precio_manual is not None else None, int(tiene_veta),
    )


async def listar_materiales_manuales():
    pool = await get_pool()
    filas = await pool.fetch("SELECT * FROM materiales_manuales ORDER BY id")
    return _rows_a_dicts(filas)


async def obtener_material_manual(material_id: int):
    pool = await get_pool()
    fila = await pool.fetchrow("SELECT * FROM materiales_manuales WHERE id = $1", material_id)
    return dict(fila) if fila else None


async def guardar_material_manual(
    material_id: int | None,
    categoria: str,
    nombre: str,
    precio: float,
    ancho: int | None,
    largo: int | None,
    habilitado: bool,
    tiene_veta: bool = False,
) -> int:
    pool = await get_pool()
    precio_limpio = _decimal_limpio(precio)
    if material_id is None:
        return await pool.fetchval(
            """INSERT INTO materiales_manuales (categoria, nombre, precio, ancho, largo, habilitado, tiene_veta)
               VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id""",
            categoria, nombre, precio_limpio, ancho, largo, int(habilitado), int(tiene_veta),
        )
    await pool.execute(
        """UPDATE materiales_manuales
           SET categoria = $2, nombre = $3, precio = $4, ancho = $5, largo = $6, habilitado = $7, tiene_veta = $8
           WHERE id = $1""",
        material_id, categoria, nombre, precio_limpio, ancho, largo, int(habilitado), int(tiene_veta),
    )
    return material_id


async def eliminar_material_manual(material_id: int):
    pool = await get_pool()
    await pool.execute("DELETE FROM materiales_manuales WHERE id = $1", material_id)


async def obtener_configuracion_maquina() -> dict:
    pool = await get_pool()
    fila = await pool.fetchrow("SELECT * FROM configuracion_maquina WHERE id = 1")
    return dict(fila)


async def guardar_configuracion_maquina(
    kerf_mm: float, margen_mm: float, modo_canto: str, espesor_canto_default_mm: float, canto_umbral_mm: float,
    laser_kerf_mm: float, laser_margen_mm: float,
    vertical_kerf_mm: float, vertical_margen_mm: float,
    router_avance_mm_min: float | None = None, router_pasadas: int | None = None,
):
    pool = await get_pool()
    await pool.execute(
        """UPDATE configuracion_maquina
           SET kerf_mm = $1, margen_mm = $2, modo_canto = $3, espesor_canto_default_mm = $4, canto_umbral_mm = $5,
               laser_kerf_mm = $6, laser_margen_mm = $7,
               vertical_kerf_mm = $8, vertical_margen_mm = $9,
               router_avance_mm_min = $10, router_pasadas = $11
           WHERE id = 1""",
        _decimal_limpio(kerf_mm), _decimal_limpio(margen_mm), modo_canto,
        _decimal_limpio(espesor_canto_default_mm), _decimal_limpio(canto_umbral_mm),
        _decimal_limpio(laser_kerf_mm), _decimal_limpio(laser_margen_mm),
        _decimal_limpio(vertical_kerf_mm), _decimal_limpio(vertical_margen_mm),
        router_avance_mm_min, router_pasadas,
    )


async def guardar_plano_generado(
    solicitud_id: int, resumen: dict, dxf_zip: bytes, pdf: bytes, etiquetas_pdf: bytes | None,
    imagenes: list[str], huella: str, pdf_cliente: bytes,
) -> None:
    """Guarda (o reemplaza, si ya había uno) el plano de corte calculado
    para esta solicitud: el resumen, la imagen de cada placa (aparte, para
    no cargarlas cuando solo hace falta el resumen) y los tres archivos
    descargables. Todo sale del mismo cálculo, así lo que se ve en pantalla
    siempre coincide con lo que se descarga."""
    pool = await get_pool()
    await pool.execute(
        """INSERT INTO planos_generados
               (solicitud_id, resumen, dxf_zip, pdf, etiquetas_pdf, imagenes, huella, pdf_cliente)
           VALUES ($1, $2::jsonb, $3, $4, $5, $6::jsonb, $7, $8)
           ON CONFLICT (solicitud_id) DO UPDATE SET
               generado_en = now(), resumen = $2::jsonb, dxf_zip = $3, pdf = $4, etiquetas_pdf = $5,
               imagenes = $6::jsonb, huella = $7, pdf_cliente = $8""",
        solicitud_id, json.dumps(resumen), dxf_zip, pdf, etiquetas_pdf, json.dumps(imagenes), huella,
        pdf_cliente,
    )


async def obtener_plano_imagenes(solicitud_id: int) -> list[str]:
    """PNG (base64) de cada placa del plano guardado, en el mismo orden que
    `resumen["placas"]`. Vacío si el plano es anterior a que se guardaran."""
    pool = await get_pool()
    valor = await pool.fetchval(
        "SELECT imagenes FROM planos_generados WHERE solicitud_id = $1", solicitud_id
    )
    return json.loads(valor) if valor else []


async def obtener_plano_resumen(solicitud_id: int) -> dict | None:
    """Metadatos + resumen (sin los archivos binarios) del último plano
    calculado para esta solicitud, o None si todavía no se calculó
    ninguno. Para mostrar en la página sin traer los blobs completos."""
    pool = await get_pool()
    fila = await pool.fetchrow(
        "SELECT generado_en, resumen, huella FROM planos_generados WHERE solicitud_id = $1", solicitud_id
    )
    if not fila:
        return None
    return {
        "generado_en": fila["generado_en"],
        "resumen": json.loads(fila["resumen"]),
        "huella": fila["huella"],
    }


async def obtener_plano_archivos(solicitud_id: int) -> dict | None:
    """DXF/PDF/etiquetas guardados para esta solicitud, o None si todavía
    no se calculó ningún plano."""
    pool = await get_pool()
    fila = await pool.fetchrow(
        "SELECT dxf_zip, pdf, etiquetas_pdf, pdf_cliente, huella FROM planos_generados WHERE solicitud_id = $1", solicitud_id
    )
    return dict(fila) if fila else None


async def obtener_empresa() -> dict:
    """Datos de la empresa (nombre, teléfono, dirección) para el encabezado
    del PDF y la barra lateral. `tiene_logo` dice si hay logo cargado; el
    logo en sí se trae aparte con obtener_logo_empresa (no hace falta
    cargar los bytes en cada página)."""
    pool = await get_pool()
    fila = await pool.fetchrow(
        """SELECT nombre, telefono, direccion, logo IS NOT NULL AS tiene_logo, logo_actualizado_en
           FROM empresa WHERE id = 1"""
    )
    return dict(fila) if fila else {
        "nombre": None, "telefono": None, "direccion": None, "tiene_logo": False, "logo_actualizado_en": None,
    }


async def obtener_logo_empresa() -> bytes | None:
    pool = await get_pool()
    return await pool.fetchval("SELECT logo FROM empresa WHERE id = 1")


async def guardar_datos_empresa(nombre: str | None, telefono: str | None, direccion: str | None) -> None:
    pool = await get_pool()
    await pool.execute(
        "UPDATE empresa SET nombre = $1, telefono = $2, direccion = $3 WHERE id = 1",
        nombre, telefono, direccion,
    )


async def guardar_logo_empresa(logo_png: bytes | None) -> None:
    """Guarda (o borra, con None) el logo, ya normalizado a PNG."""
    pool = await get_pool()
    await pool.execute(
        "UPDATE empresa SET logo = $1, logo_actualizado_en = CASE WHEN $1::bytea IS NULL THEN NULL ELSE now() END WHERE id = 1",
        logo_png,
    )


# ---------------------------------------------------------------- clientes

_CAMPOS_CLIENTE = """id, nombre, email, telefono, clave_hash, google_sub, email_verificado,
    sesion_version, activo, creado_en, ultimo_ingreso"""


async def crear_cliente(nombre: str, email: str, telefono: str | None, clave_hash: str | None = None,
                        google_sub: str | None = None, email_verificado: bool = False) -> int | None:
    """El id de la cuenta nueva, o None si ya hay una con ese correo o esa cuenta de Google."""
    pool = await get_pool()
    try:
        return await pool.fetchval(
            """INSERT INTO clientes (nombre, email, telefono, clave_hash, google_sub, email_verificado)
               VALUES ($1, $2, $3, $4, $5, $6) RETURNING id""",
            nombre, email, telefono, clave_hash, google_sub, email_verificado,
        )
    except asyncpg.UniqueViolationError:
        return None


async def _cliente_donde(condicion: str, valor):
    pool = await get_pool()
    fila = await pool.fetchrow(f"SELECT {_CAMPOS_CLIENTE} FROM clientes WHERE {condicion}", valor)
    return dict(fila) if fila else None


async def obtener_cliente(cliente_id: int):
    return await _cliente_donde("id = $1", cliente_id)


async def obtener_cliente_por_email(email: str):
    return await _cliente_donde("lower(email) = lower($1)", email)


async def obtener_cliente_por_google(google_sub: str):
    return await _cliente_donde("google_sub = $1", google_sub)


async def vincular_google(cliente_id: int, google_sub: str, anular_clave: bool) -> None:
    """Une la cuenta con Google. Si el correo no estaba verificado, la contraseña
    pudo ponerla otra persona que usó ese correo: se anula y se cierran sus sesiones."""
    pool = await get_pool()
    await pool.execute(
        """UPDATE clientes SET google_sub = $2, email_verificado = TRUE,
               clave_hash = CASE WHEN $3 THEN NULL ELSE clave_hash END,
               sesion_version = sesion_version + CASE WHEN $3 THEN 1 ELSE 0 END
           WHERE id = $1""",
        cliente_id, google_sub, anular_clave,
    )


async def registrar_ingreso(cliente_id: int) -> None:
    pool = await get_pool()
    await pool.execute("UPDATE clientes SET ultimo_ingreso = now() WHERE id = $1", cliente_id)


async def actualizar_datos_cliente(cliente_id: int, nombre: str, telefono: str) -> None:
    pool = await get_pool()
    await pool.execute("UPDATE clientes SET nombre = $2, telefono = $3 WHERE id = $1", cliente_id, nombre, telefono)


async def cambiar_clave_cliente(cliente_id: int, clave_hash: str) -> int:
    """Guarda la contraseña nueva, anula el enlace pendiente y cierra las demás
    sesiones. Devuelve la versión nueva de la sesión."""
    pool = await get_pool()
    return await pool.fetchval(
        """UPDATE clientes SET clave_hash = $2, sesion_version = sesion_version + 1,
               reset_huella = NULL, reset_vence = NULL
           WHERE id = $1 RETURNING sesion_version""",
        cliente_id, clave_hash,
    )


async def guardar_enlace_clave(cliente_id: int, huella: str, vigencia_seg: int) -> None:
    pool = await get_pool()
    await pool.execute(
        "UPDATE clientes SET reset_huella = $2, reset_vence = now() + make_interval(secs => $3) WHERE id = $1",
        cliente_id, huella, float(vigencia_seg),
    )


async def obtener_cliente_por_enlace_clave(huella: str):
    return await _cliente_donde("reset_huella = $1 AND reset_vence > now() AND activo", huella)


async def listar_clientes(busqueda: str = "") -> list[dict]:
    pool = await get_pool()
    filas = await pool.fetch(
        """SELECT c.id, c.nombre, c.email, c.telefono, c.google_sub IS NOT NULL AS con_google,
                  c.clave_hash IS NOT NULL AS con_clave, c.activo, c.creado_en, c.ultimo_ingreso,
                  count(s.id) AS pedidos
           FROM clientes c LEFT JOIN solicitudes s ON s.cliente_id = c.id
           WHERE $1 = '' OR c.nombre ILIKE '%' || $1 || '%' OR c.email ILIKE '%' || $1 || '%'
                 OR c.telefono ILIKE '%' || $1 || '%'
           GROUP BY c.id ORDER BY c.creado_en DESC LIMIT 200""",
        busqueda,
    )
    return _rows_a_dicts(filas)


async def listar_solicitudes_de_cliente(cliente_id: int) -> list[dict]:
    pool = await get_pool()
    filas = await pool.fetch(
        """SELECT id, fecha, material, con_material, tipo_corte, estado, etapa_produccion, token_publico,
                  creado_en
           FROM solicitudes WHERE cliente_id = $1 ORDER BY creado_en DESC""",
        cliente_id,
    )
    return _rows_a_dicts(filas)


async def asociar_solicitud_a_cliente(solicitud_id: int, cliente_id: int) -> bool:
    """Guarda el pedido en la cuenta. No lo saca de otra cuenta."""
    pool = await get_pool()
    return bool(await pool.fetchval(
        """UPDATE solicitudes SET cliente_id = $2
           WHERE id = $1 AND (cliente_id IS NULL OR cliente_id = $2) RETURNING id""",
        solicitud_id, cliente_id,
    ))


# ---------------------------------------------------------------- lista guardada de Odoo

async def guardar_cache_odoo(clave: str, datos) -> None:
    """Guarda una respuesta buena de Odoo y borra el error anterior."""
    pool = await get_pool()
    await pool.execute(
        """INSERT INTO cache_odoo (clave, datos, actualizado_en, ultimo_intento, error)
           VALUES ($1, $2::jsonb, now(), now(), NULL)
           ON CONFLICT (clave) DO UPDATE
           SET datos = EXCLUDED.datos, actualizado_en = now(), ultimo_intento = now(), error = NULL""",
        clave, json.dumps(datos),
    )


async def anotar_error_cache_odoo(clave: str, error: str) -> None:
    """Anota que Odoo falló, sin tocar la última respuesta buena."""
    pool = await get_pool()
    await pool.execute(
        """INSERT INTO cache_odoo (clave, ultimo_intento, error) VALUES ($1, now(), $2)
           ON CONFLICT (clave) DO UPDATE SET ultimo_intento = now(), error = EXCLUDED.error""",
        clave, error[:500],
    )


async def obtener_cache_odoo(clave: str) -> dict | None:
    pool = await get_pool()
    fila = await pool.fetchrow(
        "SELECT datos, actualizado_en, ultimo_intento, error FROM cache_odoo WHERE clave = $1", clave,
    )
    if not fila:
        return None
    resultado = dict(fila)
    # asyncpg devuelve JSONB como texto si no se registra un codec.
    resultado["datos"] = json.loads(resultado["datos"]) if resultado["datos"] is not None else None
    return resultado
