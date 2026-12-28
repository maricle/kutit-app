import base64
import hashlib
import hmac
import json
import time

import config

SESSION_COOKIE_NAME = "kutit_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7  # 7 días


def _firma(payload: str) -> str:
    return hmac.new(config.SESSION_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def _firma_taller(payload: str) -> str:
    # La clave del taller entra en la firma: si se cambia DASHBOARD_API_KEY,
    # se cierran todas las sesiones abiertas del panel.
    clave = hashlib.sha256(config.DASHBOARD_API_KEY.encode()).hexdigest()
    return _firma(f"taller{chr(10)}{clave}{chr(10)}{payload}")


def crear_token_sesion() -> str:
    payload = str(int(time.time()))
    return f"{payload}.{_firma_taller(payload)}"


def token_valido(token: str | None) -> bool:
    if not token or "." not in token or not config.DASHBOARD_API_KEY:
        return False
    payload, firma = token.rsplit(".", 1)
    if not hmac.compare_digest(firma, _firma_taller(payload)):
        return False
    try:
        emitido = int(payload)
    except ValueError:
        return False
    return (time.time() - emitido) < SESSION_MAX_AGE


def api_key_valida(intentada: str) -> bool:
    if not config.DASHBOARD_API_KEY:
        return False
    return hmac.compare_digest(intentada or "", config.DASHBOARD_API_KEY)


def es_honeypot(valor) -> bool:
    return bool(valor)


# ---------------------------------------------------------------- datos firmados
# Para las cookies de las cuentas. El propósito entra en la firma: una cookie
# de un tipo no sirve como otra. Van firmadas, no cifradas: no guardar secretos.

def _b64(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


def _de_b64(texto: str) -> bytes:
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def firmar(proposito: str, datos: dict) -> str:
    payload = _b64(json.dumps({**datos, "_t": int(time.time())}, separators=(",", ":")).encode())
    return f"{payload}.{_firma(proposito + chr(10) + payload)}"


def leer_firmado(proposito: str, token: str | None, max_age: int) -> dict | None:
    """Los datos de `firmar`, o None si la firma no coincide o ya venció."""
    if not token or token.count(".") != 1:
        return None
    payload, firma = token.split(".")
    if not hmac.compare_digest(firma, _firma(proposito + chr(10) + payload)):
        return None
    try:
        datos = json.loads(_de_b64(payload))
        emitido = int(datos.pop("_t"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(datos, dict) or not 0 <= time.time() - emitido < max_age:
        return None
    return datos
