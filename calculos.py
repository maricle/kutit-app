import math

import formas


TARIFA_HORA_CNC = 85_000


def servicio_corte(resultado, tipo, maquina):
    """Una sola unidad de cobro por máquina. No incluye refilado ni tiempos auxiliares."""
    from optimizador.resumen import cantidad_cortes, metros_recorrido_router

    if tipo == "vertical":
        return {"cortes": cantidad_cortes(resultado)}
    if tipo == "router":
        pasadas = maquina.get("router_pasadas")
        avance = maquina.get("router_avance_mm_min")
        if not pasadas or not avance:
            return None
        return estimar_cnc(metros_recorrido_router(resultado), pasadas=pasadas, avance_mm_min=avance)
    return None


def total_servicios(servicios):
    if not servicios or any(s is None for s in servicios):
        return None
    if "cortes" in servicios[0]:
        return {"cortes": sum(s["cortes"] for s in servicios)}
    return {
        "recorrido_m": sum(s["recorrido_m"] for s in servicios),
        "minutos": sum(s["minutos"] for s in servicios),
        "tarifa_hora": TARIFA_HORA_CNC,
        "importe": round(sum(s["importe"] for s in servicios), 2),
    }


def estimar_cnc(metros_por_pasada: float, *, pasadas: int, avance_mm_min: float) -> dict:
    """Tiempo de corte para piezas CNC con el mismo avance y número de pasadas.

    No incluye posicionamiento, entradas ni cambios de herramienta.
    """
    if type(pasadas) is not int or pasadas < 1:
        raise ValueError("Las pasadas deben ser un entero positivo")
    if not math.isfinite(avance_mm_min) or avance_mm_min <= 0:
        raise ValueError("El avance debe ser positivo y finito")
    recorrido_m = metros_por_pasada * pasadas
    minutos = recorrido_m * 1000 / avance_mm_min
    return {"recorrido_m": recorrido_m, "minutos": minutos, "tarifa_hora": TARIFA_HORA_CNC,
            "importe": round(minutos * TARIFA_HORA_CNC / 60, 2)}


def metros_corte(cortes) -> float:
    """Metros que recorre la router: el contorno de cada pieza. Para una
    pieza con forma (DXF) es su contorno real más los calados; para una
    rectangular, el perímetro del rectángulo."""
    total = 0.0
    for c in cortes:
        por_pieza = formas.metros_por_pieza(c.get("forma"))
        if por_pieza is None:
            por_pieza = 2 * (c["alto"] + c["ancho"]) / 1000
        total += c["cantidad"] * por_pieza
    return total


def metros_canto(cortes) -> float:
    return sum(
        c["cantidad"] * (
            (c["alto"] if c["canto_1"] else 0) + (c["alto"] if c["canto_2"] else 0)
            + (c["ancho"] if c["canto_3"] else 0) + (c["ancho"] if c["canto_4"] else 0)
        )
        for c in cortes
    ) / 1000


def cantidad_placas(cortes, ancho_placa: int, largo_placa: int) -> int:
    area_piezas = sum(c["cantidad"] * c["alto"] * c["ancho"] for c in cortes)
    area_placa = ancho_placa * largo_placa
    return math.ceil(area_piezas / area_placa) if area_placa else 0
