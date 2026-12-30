"""Punto de entrada único del paquete `optimizador`: arma la `Config` a
partir de los parámetros configurables de kutit-app, corre el empaquetador
y genera las descargas (PDF, DXF, etiquetas). Ver kutit spec/
spec-optimizador-corte.md para el porqué de cada default."""

from __future__ import annotations

import io
import re
import zipfile

import base64

from . import colores
from .adaptador import piezas_desde_cortes
from .cantos import aplicar_modo_canto_a_todas
from .dxf_export import generar_dxf_bytes_por_placa
from .empaquetador import optimizar
from .etiquetas_export import generar_etiquetas_bytes
from .modelos import Config as OptimizadorConfig, ModoCanto, ModoPlaca, Resultado
from .pdf_export import generar_pdf_bytes
from .visualizacion import dibujar_placa


def calcular_resultado(
    cortes: list[dict],
    ancho_placa: int,
    largo_placa: int,
    kerf_mm: float,
    margen_mm: float,
    modo_canto: str,
    espesor_canto_mm: float,
    canto_umbral_mm: float,
    tiene_veta: bool,
    numero_orden: str = "-",
    cliente: str = "-",
    fecha: str = "-",
    tipo_corte: str = "",
    titulo_trabajo: str = "",
    vertical: bool = False,
    permitir_repaso: bool = False,
) -> Resultado:
    """Corre el nesting real (empaquetador guillotina de Kutit Adrian) sobre
    los cortes dados. Todos los parámetros de máquina/canto/veta vienen
    resueltos por el llamador (ver main.py: combina Configuración de
    máquina + espesor de canto de la solicitud + veta del material elegido
    — ver kutit spec/spec-optimizador-corte.md). Lanza
    `optimizador.errores.OptimizadorError` (o una subclase) si algo no es
    válido."""
    cfg = OptimizadorConfig(
        placa_largo=float(largo_placa),
        placa_ancho=float(ancho_placa),
        kerf=kerf_mm,
        margen=margen_mm,
        modo_placa=ModoPlaca.DIBUJO if tiene_veta else ModoPlaca.LISA,
        modo_canto=ModoCanto(modo_canto),
        espesor_canto=espesor_canto_mm,
        canto_umbral=canto_umbral_mm,
        numero_orden=numero_orden,
        titulo_trabajo=titulo_trabajo,
        vertical=vertical,
        cliente=cliente,
        fecha=fecha,
        tipo_corte=tipo_corte,
    )
    piezas = piezas_desde_cortes(cortes, cfg.espesor_canto)
    aplicar_modo_canto_a_todas(piezas, cfg.modo_canto, cfg.canto_umbral)
    if vertical:
        from .vertical import optimizar_vertical
        return optimizar_vertical(piezas, cfg, permitir_repaso)
    return optimizar(piezas, cfg)


def _preview_png_base64(placa, resultado: Resultado, colores_grupo: dict) -> str:
    """Dibuja una placa con matplotlib (mismo código que usa el PDF: color
    por grupo de tamaño, cantos de color, sobrante rayado) y la devuelve
    como PNG en base64, lista para un <img src="data:image/png;base64,...">."""
    import matplotlib.pyplot as plt

    ancho_fig = 9.0
    alto_fig = max(3.0, ancho_fig * (placa.ancho / placa.largo))
    fig, ax = plt.subplots(figsize=(ancho_fig, alto_fig))
    dibujar_placa(ax, placa, resultado, colores_grupo)
    fig.tight_layout()

    buffer = io.BytesIO()
    # 180 dpi: la vista previa se puede agrandar con zoom en el formulario
    # público y en el panel (y bajar como JPG), así que tiene que aguantar
    # verse a varias veces su tamaño de tarjeta sin pixelarse.
    fig.savefig(buffer, format="png", dpi=180, facecolor="white")
    plt.close(fig)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def resultado_a_resumen(resultado: Resultado) -> dict:
    """Convierte un Resultado a JSON para el panel interno: los datos
    numéricos de cada placa más una vista previa PNG ya coloreada por
    grupo de tamaño (ver _preview_png_base64) — no un dibujo aparte en el
    frontend, para no duplicar la lógica de colores/leyenda que ya usan el
    PDF y el DXF."""
    from .resumen import cantidad_cortes, metros_lineales_canto, metros_lineales_corte, metros_recorrido_router, servicios_corte

    colores_grupo = colores.asignar_colores_grupo(resultado)

    placas = []
    for placa in resultado.placas:
        placas.append({
            **({"medida_sierra": (
                f"{placa.largo:g} × {placa.ancho:g} mm · útil tras refilado "
                f"{resultado.config.largo_util:g} × {resultado.config.ancho_util:g} mm"
            )} if resultado.config.vertical else {}),
            "ancho": placa.ancho,
            "largo": placa.largo,
            "piezas": len(placa.piezas),
            "aprovechamiento": round(placa.aprovechamiento, 1),
            "sobrante": round(100 - placa.aprovechamiento, 1),
            "imagen_base64": _preview_png_base64(placa, resultado, colores_grupo),
        })

    return {
        "num_placas": resultado.placas_usadas,
        "placas": placas,
        "total_piezas": resultado.total_piezas,
        "aprovechamiento": round(resultado.aprovechamiento_global, 1),
        "sobrante": round(100 - resultado.aprovechamiento_global, 1),
        "cantidad_cortes": cantidad_cortes(resultado),
        **servicios_corte(resultado),
        "metros_corte": round(metros_lineales_corte(resultado), 2),
        "metros_canto": round(metros_lineales_canto(resultado), 2),
        "metros_recorrido": round(metros_recorrido_router(resultado), 2),
    }


def resumen_de_grupos(grupos: list[tuple[str | None, Resultado]]) -> dict:
    """Resumen combinado de un pedido con varios materiales (un Resultado
    por material). Los totales suman todos los materiales; el
    aprovechamiento global se pondera por área de placa. Cada placa lleva
    el nombre de su material, y `grupos` trae el resumen de cada uno por
    separado."""
    resumenes = []
    for material, resultado in grupos:
        r = resultado_a_resumen(resultado)
        r["material"] = material
        for placa in r["placas"]:
            placa["material"] = material
        resumenes.append(r)

    area_total = sum(p["ancho"] * p["largo"] for r in resumenes for p in r["placas"])
    area_usada = sum(p["ancho"] * p["largo"] * p["aprovechamiento"] for r in resumenes for p in r["placas"])
    aprovechamiento = round(area_usada / area_total, 1) if area_total else 0.0

    return {
        "num_placas": sum(r["num_placas"] for r in resumenes),
        "placas": [p for r in resumenes for p in r["placas"]],
        "total_piezas": sum(r["total_piezas"] for r in resumenes),
        "aprovechamiento": aprovechamiento,
        "sobrante": round(100 - aprovechamiento, 1),
        "cantidad_cortes": sum(r["cantidad_cortes"] for r in resumenes),
        **{k: sum(r[k] for r in resumenes) for k in ("piezas_rectas", "piezas_cnc", "cortes_rectos", "metros_cnc")},
        "metros_corte": round(sum(r["metros_corte"] for r in resumenes), 2),
        "metros_canto": round(sum(r["metros_canto"] for r in resumenes), 2),
        "metros_recorrido": round(sum(r["metros_recorrido"] for r in resumenes), 2),
        "grupos": [{k: v for k, v in r.items() if k != "placas"} for r in resumenes],
    }


def generar_pdf(
    grupos: list[tuple[str | None, Resultado]], empresa: dict | None = None, para_cliente: bool = False,
) -> bytes:
    return generar_pdf_bytes(grupos, empresa, para_cliente)


def generar_etiquetas_pdf(grupos: list[tuple[str | None, Resultado]]) -> bytes | None:
    return generar_etiquetas_bytes(grupos)


def _nombre_carpeta(material: str | None, indice: int) -> str:
    limpio = re.sub(r"[^A-Za-z0-9._-]+", "-", material or "").strip("-")
    return f"{indice}-{limpio or 'material'}"


def generar_dxf_zip(grupos: list[tuple[str | None, Resultado]]) -> bytes:
    """Zipea los DXF de todas las placas en un solo archivo descargable.
    Con más de un material, cada material va en su propia carpeta."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for indice, (material, resultado) in enumerate(grupos, start=1):
            prefijo = f"{_nombre_carpeta(material, indice)}/" if len(grupos) > 1 else ""
            for nombre, contenido in generar_dxf_bytes_por_placa(resultado):
                zf.writestr(prefijo + nombre, contenido)
    return buffer.getvalue()
