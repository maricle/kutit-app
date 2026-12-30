"""Piezas que no son rectángulos: lectura de DXF y métricas de contorno.

Una pieza con forma se guarda en `lineas_corte.forma` como:

    {
      "origen": "dxf",
      "archivo": "cama.dxf",
      "contornos": [
        {"puntos": [[x, y], ...], "hueco": false},   # contorno exterior
        {"puntos": [[x, y], ...], "hueco": true},    # calado interior
      ],
      "metros_exterior": 6.468,
      "metros_calados": 2.928,
      "calados": 4,
      "area_m2": 0.899,
    }

Los puntos están en mm, con la esquina inferior izquierda del rectángulo
que ocupa la pieza en (0, 0) y el lado más largo sobre X — la misma
orientación que usa el optimizador para una pieza sin rotar (`alto` de la
línea = largo sobre X). Las curvas ya vienen convertidas en tramos rectos
cortos (ver TOLERANCIA_MM), así que medir, dibujar y exportar usan
siempre los mismos puntos.

Lo que corta la router es el contorno exterior más todos los calados, por
eso los metros de corte de la pieza son `metros_exterior + metros_calados`
(ver `calculos.metros_corte`).
"""

from __future__ import annotations

import io
import math
from pathlib import PurePath

import ezdxf
from ezdxf import path as dxf_path
from ezdxf import recover

# Distancia máxima entre una curva y los tramos rectos que la reemplazan.
# 0.1 mm: el error en metros es despreciable (< 0.01 %) y un DXF típico de
# mueble queda en unos pocos miles de puntos.
TOLERANCIA_MM = 0.1
# Dos extremos a menos de esto se consideran el mismo punto al unir
# líneas/arcos sueltos en un contorno cerrado.
TOLERANCIA_UNION_MM = 0.05

# $INSUNITS del DXF → factor a mm. 0/ausente = sin unidades (se asume mm).
_FACTOR_UNIDADES = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0}
_NOMBRE_UNIDADES = {1: "pulgadas", 2: "pies", 4: "mm", 5: "cm", 6: "metros"}

_TIPOS_SOPORTADOS = {
    "LINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE", "LWPOLYLINE", "POLYLINE",
}
_CAPAS_GENERICAS = {"0", "defpoints"}

MAX_BYTES_DXF = 10 * 1024 * 1024


class DxfError(Exception):
    pass


# ---------------------------------------------------------------- geometría

def _longitud(puntos: list[list[float]]) -> float:
    """Perímetro de un contorno cerrado (incluye el tramo de cierre)."""
    if len(puntos) < 2:
        return 0.0
    total = 0.0
    for i in range(len(puntos)):
        x0, y0 = puntos[i - 1]
        x1, y1 = puntos[i]
        total += math.hypot(x1 - x0, y1 - y0)
    return total


def _area(puntos: list[list[float]]) -> float:
    s = 0.0
    for i in range(len(puntos)):
        x0, y0 = puntos[i - 1]
        x1, y1 = puntos[i]
        s += x0 * y1 - x1 * y0
    return abs(s) / 2


def _punto_adentro(x: float, y: float, poligono: list[list[float]]) -> bool:
    adentro = False
    j = len(poligono) - 1
    for i in range(len(poligono)):
        xi, yi = poligono[i]
        xj, yj = poligono[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            adentro = not adentro
        j = i
    return adentro


def metricas(contornos: list[dict]) -> dict:
    """Metros de corte y superficie a partir de los contornos guardados."""
    exterior = [c for c in contornos if not c.get("hueco")]
    huecos = [c for c in contornos if c.get("hueco")]
    area = sum(_area(c["puntos"]) for c in exterior) - sum(_area(c["puntos"]) for c in huecos)
    return {
        "metros_exterior": round(sum(_longitud(c["puntos"]) for c in exterior) / 1000, 3),
        "metros_calados": round(sum(_longitud(c["puntos"]) for c in huecos) / 1000, 3),
        "calados": len(huecos),
        "area_m2": round(area / 1e6, 4),
    }


def requiere_cnc(forma: dict | None) -> bool:
    """Solo un rectángulo sin calados, alineado con la placa, admite corte recto."""
    if not forma:
        return False
    contornos = forma.get("contornos", [])
    if len(contornos) != 1 or contornos[0].get("hueco"):
        return True
    puntos = contornos[0]["puntos"]
    if len(puntos) < 4:
        return True
    xs, ys = zip(*puntos)
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    for (x, y), (u, v) in zip(puntos, puntos[1:] + puntos[:1]):
        vertical = x == u and x in (xmin, xmax)
        horizontal = y == v and y in (ymin, ymax)
        if not (vertical or horizontal):
            return True
    return not math.isclose(_area(puntos), (xmax - xmin) * (ymax - ymin))


def metros_por_pieza(forma: dict | None) -> float | None:
    """Metros que recorre la router para UNA pieza, o None si es rectangular."""
    if not forma or not forma.get("contornos"):
        return None
    m = metricas(forma["contornos"])
    return m["metros_exterior"] + m["metros_calados"]


def ubicar(forma: dict, x: float, y: float, rotada: bool) -> list[dict]:
    """Contornos de la pieza en coordenadas de la placa, para una pieza
    colocada por el optimizador en (x, y). Rotada = girada 90° antihorario
    (el largo queda sobre Y), igual que el rectángulo que ocupa."""
    contornos = forma.get("contornos") or []
    alto_y = max((py for c in contornos for _, py in c["puntos"]), default=0)
    ubicados = []
    for c in contornos:
        if rotada:
            pts = [(x + (alto_y - py), y + px) for px, py in c["puntos"]]
        else:
            pts = [(x + px, y + py) for px, py in c["puntos"]]
        ubicados.append({"puntos": pts, "hueco": bool(c.get("hueco"))})
    return ubicados


# ---------------------------------------------------------------- lectura DXF

def _paths_de_entidad(entidad, profundidad: int = 0):
    tipo = entidad.dxftype()
    if tipo == "INSERT" and profundidad < 8:
        for sub in entidad.virtual_entities():
            yield from _paths_de_entidad(sub, profundidad + 1)
        return
    if tipo not in _TIPOS_SOPORTADOS:
        return
    try:
        p = dxf_path.make_path(entidad)
    except Exception:  # entidad corrupta: se ignora y se avisa por conteo
        return
    if len(p) == 0 and tipo not in ("CIRCLE", "ELLIPSE"):
        return
    yield entidad.dxf.get("layer", "0"), p


def _puntos(p, factor: float) -> list[list[float]]:
    pts = [[v.x * factor, v.y * factor] for v in p.flattening(TOLERANCIA_MM / factor)]
    if len(pts) > 1 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < TOLERANCIA_UNION_MM:
        pts.pop()  # el cierre queda implícito
    return pts


def _cerrado(p, factor: float) -> bool:
    return p.is_closed or (p.start - p.end).magnitude * factor < TOLERANCIA_UNION_MM


def _unir_abiertos(abiertos: list, factor: float) -> tuple[list, list]:
    """Encadena líneas/arcos sueltos que comparten extremos (dibujos hechos
    con LINE + ARC en vez de polilíneas). Devuelve (cerrados, sueltos)."""
    tol = TOLERANCIA_UNION_MM / factor
    pendientes = list(abiertos)
    cerrados, sueltos = [], []
    while pendientes:
        capa, actual = pendientes.pop(0)
        avanzo = True
        while avanzo and (actual.start - actual.end).magnitude > tol:
            avanzo = False
            for i, (_, otro) in enumerate(pendientes):
                if (otro.start - actual.end).magnitude <= tol:
                    actual.append_path(otro)
                elif (otro.end - actual.end).magnitude <= tol:
                    actual.append_path(otro.reversed())
                else:
                    continue
                pendientes.pop(i)
                avanzo = True
                break
        if (actual.start - actual.end).magnitude <= tol:
            cerrados.append((capa, actual))
        else:
            sueltos.append((capa, actual))
    return cerrados, sueltos


def _normalizar(contornos: list[dict]) -> tuple[list[dict], float, float]:
    """Lleva la pieza a (0, 0) con el lado largo sobre X. Devuelve los
    contornos, el largo (X) y el ancho (Y) del rectángulo que ocupa."""
    xs = [x for c in contornos for x, _ in c["puntos"]]
    ys = [y for c in contornos for _, y in c["puntos"]]
    minx, miny, maxx, maxy = min(xs), min(ys), max(xs), max(ys)
    w, h = maxx - minx, maxy - miny
    girar = h > w
    nuevos = []
    for c in contornos:
        if girar:  # 90° antihorario: (x, y) → (h - y, x), ya trasladado
            pts = [[round(maxy - y, 2), round(x - minx, 2)] for x, y in c["puntos"]]
        else:
            pts = [[round(x - minx, 2), round(y - miny, 2)] for x, y in c["puntos"]]
        nuevos.append({"puntos": pts, "hueco": c["hueco"]})
    largo, ancho = (h, w) if girar else (w, h)
    return nuevos, largo, ancho


def _firma(largo: float, ancho: float, m: dict) -> tuple:
    """Dos piezas con la misma firma se cuentan como la misma pieza (aunque
    en el dibujo estén giradas o espejadas). Redondeo a 0.5 mm / 1 cm²."""
    return (
        round(largo * 2), round(ancho * 2),
        round(m["metros_exterior"] * 2000), round(m["metros_calados"] * 2000),
        m["calados"], round(m["area_m2"] * 1e4),
    )


def _leer_documento(contenido: bytes):
    try:
        doc, auditor = recover.read(io.BytesIO(contenido))
    except (ezdxf.DXFStructureError, IOError) as exc:
        raise DxfError(f"No se pudo leer el DXF: {exc}") from exc
    return doc


def analizar_dxf(contenido: bytes, nombre_archivo: str = "") -> dict:
    """Separa un DXF en piezas: cada contorno cerrado exterior con los
    contornos que tiene adentro (calados). Las piezas iguales se agrupan en
    una sola línea con su cantidad.

    Devuelve {"piezas": [...], "advertencias": [...], "unidades": str,
    "metros_total": float}. Cada pieza tiene el formato de una línea de
    corte (descripcion, cantidad, alto, ancho, rotar) más `forma`."""
    if len(contenido) > MAX_BYTES_DXF:
        raise DxfError("El DXF es demasiado grande (máx 10 MB)")
    doc = _leer_documento(contenido)
    advertencias: list[str] = []

    codigo_unidades = doc.header.get("$INSUNITS", 0) or 0
    factor = _FACTOR_UNIDADES.get(codigo_unidades)
    if factor is None:
        factor = 1.0
        unidades = "mm (supuesto)"
        advertencias.append("El archivo no indica unidades: se tomaron como milímetros.")
    else:
        unidades = _NOMBRE_UNIDADES[codigo_unidades]

    abiertos, cerrados = [], []
    ignoradas: dict[str, int] = {}
    for entidad in doc.modelspace():
        tipo = entidad.dxftype()
        if tipo not in _TIPOS_SOPORTADOS and tipo != "INSERT":
            if tipo not in ("TEXT", "MTEXT", "DIMENSION", "HATCH", "POINT"):
                ignoradas[tipo] = ignoradas.get(tipo, 0) + 1
            continue
        for capa, p in _paths_de_entidad(entidad):
            (cerrados if _cerrado(p, factor) else abiertos).append((capa, p))

    unidos, sueltos = _unir_abiertos(abiertos, factor)
    cerrados += unidos
    if sueltos:
        metros_sueltos = sum(_longitud(_puntos(p, factor)) for _, p in sueltos) / 1000
        advertencias.append(
            f"{len(sueltos)} trazo(s) abierto(s) ({metros_sueltos:.2f} m) no forman un contorno "
            "cerrado y no se contaron. Pueden ser grabados o un dibujo con huecos entre tramos."
        )
    if ignoradas:
        detalle = ", ".join(f"{n} {t}" for t, n in sorted(ignoradas.items()))
        advertencias.append(f"Se ignoraron elementos que no son contornos: {detalle}.")

    lazos = []
    for capa, p in cerrados:
        pts = _puntos(p, factor)
        if len(pts) < 3:
            continue
        area = _area(pts)
        if area < 1.0:  # < 1 mm²: basura de dibujo
            continue
        lazos.append({"capa": capa, "puntos": pts, "area": area})
    if not lazos:
        raise DxfError("El DXF no tiene ningún contorno cerrado.")

    # Cada lazo: cuántos lazos más grandes lo contienen. Par = pieza (o isla
    # dentro de un calado), impar = calado de la pieza que lo contiene.
    lazos.sort(key=lambda l: -l["area"])
    for i, lazo in enumerate(lazos):
        x, y = lazo["puntos"][0]
        contenedores = [j for j in range(i) if _punto_adentro(x, y, lazos[j]["puntos"])]
        lazo["nivel"] = len(contenedores)
        lazo["padre"] = contenedores[-1] if contenedores else None  # el más chico que lo contiene

    piezas_crudas = []
    for i, lazo in enumerate(lazos):
        if lazo["nivel"] % 2:
            continue
        contornos = [{"puntos": lazo["puntos"], "hueco": False}]
        contornos += [{"puntos": l["puntos"], "hueco": True} for l in lazos if l["padre"] == i and l["nivel"] % 2]
        contornos, largo, ancho = _normalizar(contornos)
        piezas_crudas.append((lazo["capa"], contornos, largo, ancho))

    nombre = PurePath(nombre_archivo).name if nombre_archivo else ""
    grupos: dict[tuple, dict] = {}
    for capa, contornos, largo, ancho in piezas_crudas:
        m = metricas(contornos)
        firma = (_firma(largo, ancho, m), requiere_cnc({"contornos": contornos}))
        if firma in grupos:
            grupos[firma]["cantidad"] += 1
            continue
        grupos[firma] = {
            "capa": capa,
            "cantidad": 1,
            "alto": int(round(largo)),
            "ancho": int(round(ancho)),
            "rotar": True,
            "forma": {"origen": "dxf", "archivo": nombre, "contornos": contornos, **m},
        }

    piezas = sorted(grupos.values(), key=lambda p: -(p["alto"] * p["ancho"]))
    for n, p in enumerate(piezas, start=1):
        capa = p.pop("capa")
        p["descripcion"] = capa if capa.lower() not in _CAPAS_GENERICAS else f"Pieza {n}"

    mayor = max(max(p["alto"], p["ancho"]) for p in piezas)
    if mayor < 100 and "supuesto" in unidades:
        advertencias.append(
            f"La pieza más grande mide {mayor} mm: ¿el dibujo estará en centímetros o pulgadas?"
        )
    if mayor > 3000:
        advertencias.append(f"Hay una pieza de {mayor} mm, más grande que una placa estándar.")

    metros_total = sum(
        p["cantidad"] * (p["forma"]["metros_exterior"] + p["forma"]["metros_calados"]) for p in piezas
    )
    return {
        "piezas": piezas,
        "advertencias": advertencias,
        "unidades": unidades,
        "total_piezas": sum(p["cantidad"] for p in piezas),
        "metros_total": round(metros_total, 2),
    }
