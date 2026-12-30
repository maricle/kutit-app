import os

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.environ.get("DATABASE_URL")

DASHBOARD_API_KEY = os.environ.get("DASHBOARD_API_KEY", "")
SESSION_SECRET = os.environ.get("SESSION_SECRET") or DASHBOARD_API_KEY or "kutit-dev-secret"

HONEYPOT_FIELD_NAME = os.environ.get("HONEYPOT_FIELD_NAME", "_hp")
ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "*")
WHATSAPP_NUMBER = os.environ.get("WHATSAPP_NUMBER", "5493794099636")
CLEVER_SITE_URL = os.environ.get("CLEVER_SITE_URL", "https://clevercnc.com.ar/")

MEDIDA_LARGO_DEFAULT = 2750
MEDIDA_ANCHO_DEFAULT = 1830

ODOO_URL = (os.environ.get("ODOO_URL") or "").rstrip("/") or None
ODOO_DB = os.environ.get("ODOO_DB") or None
ODOO_USERNAME = os.environ.get("ODOO_USERNAME") or None
ODOO_API_KEY = os.environ.get("ODOO_API_KEY") or None
ODOO_PRODUCT_CORTE_ID = int(os.environ.get("ODOO_PRODUCT_CORTE_ID", "4488"))
ODOO_PRODUCT_CNC_ID = int(os.environ.get("ODOO_PRODUCT_CNC_ID", "1"))
ODOO_PRODUCT_CANTO_ID = int(os.environ.get("ODOO_PRODUCT_CANTO_ID", "3364"))
ODOO_CATEGORIA_MATERIALES_ID = int(os.environ.get("ODOO_CATEGORIA_MATERIALES_ID", "3"))
ODOO_PARTNER_CONSUMIDOR_FINAL_ID = int(os.environ.get("ODOO_PARTNER_CONSUMIDOR_FINAL_ID", "7"))

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY") or None

# ---------------------------------------------------------------- cuentas
# Cuentas de clientes (correo y contraseña, o Google). Google es solo para
# los clientes: el personal entra al panel con la clave del taller
# (DASHBOARD_API_KEY). Las cuentas y la clave del panel se activan juntas,
# solo cuando están las cuatro variables: así nunca hay cuentas de clientes
# con el panel abierto.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
# La clave propia de las sesiones. La de reserva de SESSION_SECRET está en el
# código (y el repo es público): con ella cualquiera podría falsificar una sesión.
SESSION_SECRET_PROPIO = os.environ.get("SESSION_SECRET", "")
LARGO_MINIMO_SESSION_SECRET = 32
# Dirección pública de la app (por ejemplo https://kutit-app-production.up.railway.app).
# Si falta, se toma de la visita. Google solo acepta las direcciones de regreso registradas.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")


def faltantes_cuentas() -> list[str]:
    """Nombres de las variables que faltan para activar las cuentas (sin sus valores)."""
    faltan = []
    if not GOOGLE_CLIENT_ID:
        faltan.append("GOOGLE_CLIENT_ID")
    if not GOOGLE_CLIENT_SECRET:
        faltan.append("GOOGLE_CLIENT_SECRET")
    if len(SESSION_SECRET_PROPIO) < LARGO_MINIMO_SESSION_SECRET:
        faltan.append(f"SESSION_SECRET (de {LARGO_MINIMO_SESSION_SECRET} caracteres o más)")
    if not DASHBOARD_API_KEY:
        faltan.append("DASHBOARD_API_KEY (la clave del taller para el panel)")
    return faltan


def cuentas_activas() -> bool:
    return not faltantes_cuentas()


# Los parámetros del optimizador de corte (kerf, margen, modo de canto,
# espesor de canto, veta por material) ya no viven acá — son editables sin
# redeploy desde /dashboard/configuracion y /dashboard/precios. Ver kutit
# spec/spec-optimizador-corte.md.
