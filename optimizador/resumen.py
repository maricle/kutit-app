"""Métricas de la orden de corte para la cabecera del PDF. Portado de Kutit
Adrian (kutit_kleba/src/kutit/resumen.py), sin cambios de lógica."""

from __future__ import annotations

from dataclasses import dataclass

from . import colores
from .modelos import PiezaColocada, Resultado


@dataclass
class GrupoCorte:
    codigo: str
    nombre: str
    largo: float
    ancho: float
    cantidad: int
    orientacion: str
    placas: list[int]
    color_nombre: str = "-"
    color_hex: str = "#CCCCCC"


def _orientacion(colocadas: list[PiezaColocada]) -> str:
    if len(colocadas) <= 1:
        return "-"
    mismo_y = len({round(pc.y, 1) for pc in colocadas}) == 1
    mismo_x = len({round(pc.x, 1) for pc in colocadas}) == 1
    if mismo_y and not mismo_x:
        return "horizontal"
    if mismo_x and not mismo_y:
        return "vertical"
    return "mixto"


def agrupar_cortes_principales(resultado: Resultado) -> list[GrupoCorte]:
    por_clave: dict[colores.ClaveGrupo, list[PiezaColocada]] = {}
    for placa in resultado.placas:
        for pc in placa.piezas:
            clave = colores.clave_grupo(pc.pieza.nombre_base, pc.pieza.largo_final, pc.pieza.ancho_final)
            por_clave.setdefault(clave, []).append(pc)

    paleta = colores.paleta_grupo(resultado)
    codigos = colores.codigos_grupo(resultado)

    grupos: list[GrupoCorte] = []
    for clave, colocadas in por_clave.items():
        nombre_base, medida_a, medida_b = clave
        largo, ancho = max(medida_a, medida_b), min(medida_a, medida_b)

        por_placa: dict[int, list[PiezaColocada]] = {}
        for pc in colocadas:
            por_placa.setdefault(pc.indice_placa, []).append(pc)

        orientaciones = {idx: _orientacion(lst) for idx, lst in por_placa.items()}
        distintas = set(orientaciones.values())
        orientacion = distintas.pop() if len(distintas) == 1 else "mixto"

        nombre_color, color_hex = paleta.get(clave, ("-", "#CCCCCC"))

        grupos.append(
            GrupoCorte(
                codigo=codigos.get(clave, "?"),
                nombre=nombre_base,
                largo=largo,
                ancho=ancho,
                cantidad=len(colocadas),
                orientacion=orientacion,
                placas=sorted(por_placa.keys()),
                color_nombre=nombre_color,
                color_hex=color_hex,
            )
        )

    grupos.sort(key=lambda g: (len(g.codigo), g.codigo))
    return grupos


def metros_lineales_canto(resultado: Resultado) -> float:
    total_mm = 0.0
    for placa in resultado.placas:
        for pc in placa.piezas:
            c = pc.pieza.cantos
            largo, ancho = pc.pieza.largo_final, pc.pieza.ancho_final
            if c.l1 > 0:
                total_mm += largo
            if c.l2 > 0:
                total_mm += largo
            if c.a1 > 0:
                total_mm += ancho
            if c.a2 > 0:
                total_mm += ancho
    return total_mm / 1000.0


def metros_lineales_corte(resultado: Resultado) -> float:
    return sum(placa.longitud_cortes for placa in resultado.placas) / 1000.0


def metros_recorrido_router(resultado: Resultado) -> float:
    """Metros que recorre la router: el contorno de cada pieza por separado
    (con calados si tiene forma). A diferencia de `metros_lineales_corte`,
    que mide cortes de lado a lado de la placa como una seccionadora, es lo
    mismo que cobra el presupuesto de Odoo (`calculos.metros_corte`)."""
    import formas

    total = 0.0
    for placa in resultado.placas:
        for pc in placa.piezas:
            por_pieza = formas.metros_por_pieza(pc.pieza.forma)
            if por_pieza is None:
                por_pieza = 2 * (pc.ancho_x + pc.alto_y) / 1000
            total += por_pieza
    return total


def servicios_corte(resultado: Resultado) -> dict:
    """Se excluyen las divisiones del rectángulo envolvente de cada pieza CNC."""
    import formas

    rectas = cnc = cortes = 0
    metros = 0.0
    for placa in resultado.placas:
        for pc in placa.piezas:
            forma = pc.pieza.forma
            if formas.requiere_cnc(forma):
                cnc += 1
                metros += formas.metros_por_pieza(forma)
            else:
                rectas += 1
                cortes += pc.cortes_generados
    return dict(piezas_rectas=rectas, piezas_cnc=cnc, cortes_rectos=cortes, metros_cnc=metros)


def cantidad_cortes(resultado: Resultado) -> int:
    return sum(placa.cortes for placa in resultado.placas)
