"""Guillotina por tiras. Coordenadas locales: u cruza tiras, v recorre la tira."""

from collections import Counter
from dataclasses import dataclass, field

import formas

from .empaquetador import EPS, puede_rotar, validar_config, validar_piezas_entran
from .errores import ErrorConfiguracion, ErrorPiezaInvalida
from .modelos import Pieza, PiezaColocada, Placa, Resultado, Sobrante
from .seccionadora import por_material


@dataclass
class Tira:
    ancho: float
    libre: float
    piezas: list[tuple[Pieza, float, float, bool]] = field(default_factory=list)


def _cabe(medida, libre, disco):
    return abs(libre - medida) < EPS or libre - medida >= disco - EPS


def _redistribuir(tiras, nueva, largo, disco):
    """Antes de abrir otra tira, repartir las piezas largas entre las del mismo ancho."""
    ancho = nueva[1]
    indices = [i for i, t in enumerate(tiras) if abs(t.ancho - ancho) < EPS]
    if len(indices) < 2 or sum(tiras[i].libre for i in indices) < nueva[2] - EPS:
        return False
    piezas = [p for i in indices for p in tiras[i].piezas]
    piezas.append(nueva)
    alternativas = [Tira(ancho, largo) for _ in indices]
    for pieza in sorted(piezas, key=lambda p: -p[2]):
        destino = max(alternativas, key=lambda t: t.libre)
        if not _cabe(pieza[2], destino.libre, disco):
            return False
        destino.piezas.append(pieza)
        destino.libre -= pieza[2] + disco
    for i, tira in zip(indices, alternativas):
        tiras[i] = tira
    return True


def _armar_tiras(piezas, cfg, horizontal, criterio, repaso):
    ancho, largo = (cfg.ancho_util, cfg.largo_util) if horizontal else (cfg.largo_util, cfg.ancho_util)
    k = cfg.kerf
    opciones = []
    frecuencia = Counter()
    for pieza in piezas:
        posibles = []
        for rotada in (False, True):
            if rotada and not puede_rotar(pieza, cfg.modo_placa):
                continue
            a, b = pieza.largo_corte, pieza.ancho_corte
            if horizontal != rotada:
                a, b = b, a
            if _cabe(a, ancho, k) and _cabe(b, largo, k):
                posibles.append((a, b, rotada))
        if not posibles:
            return None
        frecuencia.update({a for a, _, _ in posibles})
        opciones.append((pieza, posibles))

    tiras = []
    for pieza, posibles in sorted(opciones, key=lambda par: (len(par[1]), -par[0].area_corte)):

        def prioridad(op):
            a, b, _ = op
            if criterio in ("comun", "repartir"):
                return (-frecuencia[a], a if criterio == "repartir" else -a)
            if criterio == "ajuste":
                return (round((largo + k) % (b + k), 5), -a)
            return (a if criterio == "angosta" else -a,)

        encajes = [
            (t.ancho - a, t.libre - b, i, a, b, rotada)
            for a, b, rotada in posibles
            for i, t in enumerate(tiras)
            if _cabe(b, t.libre, k) and (abs(t.ancho - a) < EPS or (repaso and _cabe(a, t.ancho, k)))
        ]
        if encajes:
            _, _, i, a, b, rotada = min(encajes)
            tira = tiras[i]
        else:
            a, b, rotada = min(posibles, key=prioridad)
            if criterio == "repartir" and _redistribuir(tiras, (pieza, a, b, rotada), largo, k):
                continue
            tira = Tira(a, largo)
            tiras.append(tira)
        tira.piezas.append((pieza, a, b, rotada))
        tira.libre -= b + k

    paquetes = []
    libres = []
    for tira in sorted(tiras, key=lambda t: -t.ancho):
        i = min(
            (i for i, v in enumerate(libres) if _cabe(tira.ancho, v, k)), key=libres.__getitem__, default=None
        )
        if i is None:
            i = len(paquetes)
            paquetes.append([])
            libres.append(ancho)
        paquetes[i].append(tira)
        libres[i] -= tira.ancho + k
    placas = [_placa(i, grupo, cfg, horizontal, ancho, largo) for i, grupo in enumerate(paquetes, 1)]
    return Resultado(placas, [], len(piezas), cfg)


def _placa(indice, tiras, cfg, horizontal, ancho, largo):
    k, m = cfg.kerf, cfg.margen
    placa = Placa(indice, cfg.placa_largo, cfg.placa_ancho)
    primarios, secundarios, repasos = [], [], []

    def xy(u, v):
        return (v, u) if horizontal else (u, v)

    def sobrante(u, v, a, b):
        if min(a, b) > EPS:
            placa.sobrantes.append(Sobrante(*xy(u + m, v + m), *xy(a, b)))

    u = 0
    for tira in tiras:
        a = tira.ancho
        cortar = ancho - u - a > EPS
        if cortar:
            primarios.append((*xy(u, 0), *xy(ancho - u + k, largo + k), "H" if horizontal else "V", a + k))
            placa.longitud_cortes += largo
        v = 0
        for pieza, ancho_pieza, b, rotada in tira.piezas:
            transversal = largo - v - b > EPS
            if transversal:
                secundarios.append((*xy(u, v), *xy(a + k, largo - v + k), "V" if horizontal else "H", b + k))
                placa.longitud_cortes += a
            repaso = a - ancho_pieza > EPS
            if repaso:
                repasos.append((*xy(u, v), *xy(a + k, b + k), "H" if horizontal else "V", ancho_pieza + k))
                placa.longitud_cortes += b
                sobrante(u + ancho_pieza + k, v, a - ancho_pieza - k, b)
            placa.piezas.append(
                PiezaColocada(
                    pieza,
                    indice,
                    *xy(u + m, v + m),
                    *xy(ancho_pieza, b),
                    rotada,
                    int(cortar and v == 0) + int(transversal) + int(repaso),
                )
            )
            v += b + k
        sobrante(u, v, a, largo - v)
        u += a + k
    sobrante(u, 0, ancho - u, largo)
    placa.divisiones = primarios + secundarios + repasos
    placa.repasos = len(repasos)
    placa.cortes = len(placa.divisiones)
    return placa


def _puntaje(resultado):
    pasos = [g.get("pasos") for g in por_material(resultado)]
    if any(p is None or len(p) != placa.cortes for p, placa in zip(pasos, resultado.placas)):
        return None
    cambios = sum(a["eje"] != b["eje"] for guia in pasos for a, b in zip(guia, guia[1:]))
    ajustes = sum(a["medida"] != b["medida"] for guia in pasos for a, b in zip(guia, guia[1:]))
    retazo = max((s.area for p in resultado.placas for s in p.sobrantes), default=0)
    return (
        len(pasos),
        sum(map(len, pasos)),
        -retazo,
        cambios,
        ajustes,
        sum(p.longitud_cortes for p in resultado.placas),
    )


def optimizar_vertical(piezas, config, permitir_repaso=False):
    validar_config(config)
    if config.kerf <= 0:
        raise ErrorConfiguracion("IndicÃ¡ el ancho de corte del disco.")
    validar_piezas_entran(piezas, config)
    if any(formas.requiere_cnc(p.forma) for p in piezas):
        raise ErrorPiezaInvalida("Hay piezas con forma o calados. Separalas para el router CNC.")
    mejor = puntaje = None
    for repaso in [False, True] if permitir_repaso else [False]:
        limite = len(mejor.placas) if mejor else None
        if limite == 1:
            break
        for horizontal in (True, False):
            for criterio in ("comun", "angosta", "ancha", "ajuste", "repartir"):
                resultado = _armar_tiras(piezas, config, horizontal, criterio, repaso)
                if resultado is None or (limite and len(resultado.placas) >= limite):
                    continue
                valor = _puntaje(resultado)
                if valor is not None and (puntaje is None or valor < puntaje):
                    mejor, puntaje = resultado, valor
    if mejor is None:
        raise ErrorConfiguracion("No hay una secuencia vÃ¡lida con ese disco y refilado.")
    return mejor
