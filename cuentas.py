"""Cuentas de clientes: contraseñas, ingreso con Google y límite de intentos.
Solo usa la biblioteca estándar de Python."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

import config

# ---------------------------------------------------------------- contraseñas
# scrypt: hecho para que probar contraseñas al azar sea lento y caro.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2 ** 14, 8, 1
LARGO_MINIMO_CLAVE = 8
LARGO_MAXIMO_CLAVE = 128


def _scrypt(clave: str, sal: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(clave.encode(), salt=sal, n=n, r=r, p=p, maxmem=64 * 1024 * 1024, dklen=32)


def cifrar_clave(clave: str) -> str:
    sal = secrets.token_bytes(16)
    clave_cifrada = _scrypt(clave, sal, _SCRYPT_N, _SCRYPT_R, _SCRYPT_P)
    return "$".join(["scrypt", str(_SCRYPT_N), str(_SCRYPT_R), str(_SCRYPT_P),
                     base64.b64encode(sal).decode(), base64.b64encode(clave_cifrada).decode()])


# Para tardar lo mismo cuando el correo no existe: así no se puede averiguar
# qué correos tienen cuenta midiendo el tiempo de respuesta.
_CLAVE_DE_RELLENO = cifrar_clave(secrets.token_urlsafe(16))


def verificar_clave(clave: str, guardada: str | None) -> bool:
    try:
        nombre, n, r, p, sal, esperada = (guardada or _CLAVE_DE_RELLENO).split("$")
        calculada = _scrypt(clave, base64.b64decode(sal), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return bool(guardada) and nombre == "scrypt" and hmac.compare_digest(calculada, base64.b64decode(esperada))


# ---------------------------------------------------------------- validaciones

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s.]+$")


def normalizar_email(email: str | None) -> str:
    return (email or "").strip().lower()


def error_de_datos(nombre: str, telefono: str, email: str | None = None) -> str | None:
    """El primer problema de los datos de la cuenta, o None si están bien."""
    if not 2 <= len(nombre.strip()) <= 100:
        return "Escribí tu nombre y apellido."
    if sum(ch.isdigit() for ch in telefono) < 6 or len(telefono) > 30:
        return "Escribí un número de WhatsApp válido."
    if email is not None and (len(email) > 254 or not _EMAIL.match(email)):
        return "Escribí un correo electrónico válido."
    return None


def error_de_clave(clave: str, repetida: str) -> str | None:
    if len(clave) < LARGO_MINIMO_CLAVE:
        return f"La contraseña tiene que tener al menos {LARGO_MINIMO_CLAVE} caracteres."
    if len(clave) > LARGO_MAXIMO_CLAVE:
        return f"La contraseña puede tener hasta {LARGO_MAXIMO_CLAVE} caracteres."
    if clave != repetida:
        return "Las dos contraseñas no coinciden."
    return None


def destino_seguro(siguiente: str | None, por_defecto: str = "/mi-cuenta") -> str:
    """Solo direcciones de esta misma app: evita que un enlace armado por otro
    mande al cliente a una página falsa después de ingresar."""
    s = (siguiente or "").strip()
    if not s.startswith("/") or s.startswith("//") or "\\" in s or any(ord(ch) < 32 for ch in s):
        return por_defecto
    return s


# ---------------------------------------------------------------- enlaces para nueva contraseña

VIGENCIA_ENLACE_CLAVE = 60 * 60 * 24  # 24 horas


def nuevo_enlace_clave() -> tuple[str, str]:
    """(clave para el enlace, huella para guardar en la base). La base solo
    guarda la huella: si alguien la lee, no puede armar el enlace."""
    clave = secrets.token_urlsafe(32)
    return clave, huella_enlace(clave)


def huella_enlace(clave: str) -> str:
    return hashlib.sha256(clave.encode()).hexdigest()


# ---------------------------------------------------------------- límite de intentos

class LimiteIntentos:
    """Cuenta los intentos fallidos por clave (correo o IP) en una ventana de tiempo.
    Vive en memoria: alcanza con un solo servidor y se reinicia con cada deploy."""

    def __init__(self, maximo: int, ventana_seg: int):
        self.maximo, self.ventana = maximo, ventana_seg
        self._fallas: dict[str, deque] = {}

    def _vigentes(self, clave: str) -> deque:
        fallas = self._fallas.get(clave)
        if fallas is None:
            return deque()
        limite = time.monotonic() - self.ventana
        while fallas and fallas[0] < limite:
            fallas.popleft()
        if not fallas:
            del self._fallas[clave]
        return fallas

    def bloqueado(self, *claves: str) -> bool:
        return any(len(self._vigentes(c)) >= self.maximo for c in claves)

    def fallo(self, *claves: str) -> None:
        if len(self._fallas) > 20000:  # no dejar crecer la memoria sin fin
            for c in list(self._fallas):
                self._vigentes(c)
        for c in claves:
            self._fallas.setdefault(c, deque()).append(time.monotonic())

    def limpiar(self, *claves: str) -> None:
        for c in claves:
            self._fallas.pop(c, None)


# ---------------------------------------------------------------- Google

_GOOGLE_AUTORIZAR = "https://accounts.google.com/o/oauth2/v2/auth"
_GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
_GOOGLE_EMISORES = ("https://accounts.google.com", "accounts.google.com")


class GoogleError(Exception):
    """Mensaje apto para mostrarle a la persona."""


def url_google(redirect_uri: str, state: str, nonce: str) -> str:
    return _GOOGLE_AUTORIZAR + "?" + urllib.parse.urlencode({
        "client_id": config.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "prompt": "select_account",
    })


def _pedir_token(code: str, redirect_uri: str) -> dict:
    cuerpo = urllib.parse.urlencode({
        "code": code,
        "client_id": config.GOOGLE_CLIENT_ID,
        "client_secret": config.GOOGLE_CLIENT_SECRET,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }).encode()
    pedido = urllib.request.Request(
        _GOOGLE_TOKEN, data=cuerpo, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(pedido, timeout=15) as r:
            return json.load(r)
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise GoogleError("No pudimos comprobar tu cuenta de Google. Probá de nuevo.") from exc


def datos_de_google(code: str, redirect_uri: str, nonce: str) -> dict:
    """Canjea el código que manda Google por los datos de la persona:
    {"sub", "email", "nombre"}. El token llega directo de Google por HTTPS,
    así que alcanza con revisar para quién es, quién lo emitió, que no haya
    vencido y que sea de este ingreso (OpenID Connect, 3.1.3.7)."""
    respuesta = _pedir_token(code, redirect_uri)
    try:
        payload = json.loads(base64.urlsafe_b64decode(
            (p := respuesta["id_token"].split(".")[1]) + "=" * (-len(p) % 4)))
    except (KeyError, IndexError, ValueError, AttributeError) as exc:
        raise GoogleError("No pudimos comprobar tu cuenta de Google. Probá de nuevo.") from exc
    if (payload.get("iss") not in _GOOGLE_EMISORES or payload.get("aud") != config.GOOGLE_CLIENT_ID
            or not isinstance(payload.get("exp"), (int, float)) or payload["exp"] < time.time()
            or not hmac.compare_digest(str(payload.get("nonce", "")), nonce) or not payload.get("sub")):
        raise GoogleError("No pudimos comprobar tu cuenta de Google. Probá de nuevo.")
    email = normalizar_email(payload.get("email"))
    if not email or payload.get("email_verified") not in (True, "true"):
        raise GoogleError("Tu correo de Google todavía no está verificado.")
    return {"sub": str(payload["sub"]), "email": email,
            "nombre": (payload.get("name") or email.split("@")[0]).strip()[:100]}
