"""Una hoja por placa y, solo en el operativo, el detalle de piezas al final."""
from __future__ import annotations

import io
from pathlib import Path

from . import colores
from .modelos import Resultado
from .seccionadora import por_material
from .visualizacion import dibujar_placa

_A4 = (210 / 25.4, 297 / 25.4)


def _recortar(texto: str, maximo: int) -> str:
    return texto if len(texto) <= maximo else texto[: maximo - 1] + "…"


def _logo(fig, imagen, izquierda):
    # Coordenadas físicas independientes de la orientación de la hoja A4.
    alto = 20 / (25.4 * fig.get_figheight())
    ancho = 20 * imagen.shape[1] / imagen.shape[0] / (25.4 * fig.get_figwidth())
    if ancho > .17:
        alto *= .17 / ancho
        ancho = .17
    arriba = 1 - 10 / (25.4 * fig.get_figheight())
    caja = fig.add_axes((izquierda, arriba - alto, ancho, alto))
    caja.imshow(imagen, interpolation="none")
    caja.axis("off")
    return izquierda + ancho + .018


def _lineas_trabajo(titulo, ancho_pt):
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextToPath
    fuente = FontProperties(size=11, weight="bold")
    medidor = TextToPath()
    texto = _recortar(" ".join(titulo.split()), 150)
    lineas = []
    while texto:
        n = len(texto)
        while n > 1 and medidor.get_text_width_height_descent(texto[:n], fuente, False)[0] > ancho_pt:
            n -= 1
        if n < len(texto):
            espacio = texto.rfind(" ", 0, n + 1)
            if espacio > 0:
                n = espacio
        lineas.append(texto[:n])
        texto = texto[n:].lstrip()
    return lineas


def _rotulo_trabajo(fig, lineas, x, y):
    if lineas:
        texto = lineas[0] + ("…" if len(lineas) > 1 else "")
        fig.text(x, y, f"Trabajo: {texto}", fontsize=11, fontweight="bold", parse_math=False)


def generar_pdf_bytes(
    grupos: list[tuple[str | None, Resultado]], empresa: dict | None = None, para_cliente: bool = False,
) -> bytes:
    """La orden interna incluye las pasadas y las cantidades de cada placa."""
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages

    import matplotlib.image as mpimg

    empresa = empresa or {}
    predeterminado = Path(__file__).resolve().parents[1] / "static/img/clever-cnc-logo.png"
    try:
        imagen = mpimg.imread(io.BytesIO(empresa.get("logo") or predeterminado.read_bytes()), format="png")
    except (ValueError, OSError, SyntaxError):
        imagen = mpimg.imread(predeterminado)

    buffer = io.BytesIO()

    with PdfPages(buffer) as pdf:
        for material, resultado in grupos:
            colores_grupo = colores.asignar_colores_grupo(resultado)
            cfg = resultado.config
            trabajo = _lineas_trabajo(cfg.titulo_trabajo, 453 if para_cliente else 390)
            guias = por_material(resultado) if cfg.vertical and not para_cliente else None
            for i, placa in enumerate(resultado.placas):
                fig = plt.figure(figsize=_A4[::-1])
                try:
                    guia = guias[i] if guias else {}
                    densas = sum(p["eje"] == "V" for p in guia.get("pasos", [])) > 26
                    caja = (.03, .035, .94, .785)
                    if guia.get("pasos"):
                        caja = (.113, .115, .774, .618) if densas else (.113, .085, .774, .675)
                    ax = fig.add_axes(caja)
                    dibujar_placa(ax, placa, resultado, colores_grupo,
                                  impresion=True, operativo=not para_cliente)
                    _cabecera_placa(fig, ax, imagen, cfg, material, trabajo, para_cliente)
                    if guia.get("pasos"):
                        _pasadas(ax, guia, cfg, densas)
                        fig.text(.955, .866, f"{len(guia['pasos'])} cortes · Disco {cfg.kerf:g} mm · Refilado {cfg.margen:g} mm",
                                 fontsize=10, ha="right")
                        fig.text(.955, .835, "Cotas desde el borde original, izquierdo e inferior (mm)",
                                 fontsize=10, ha="right")
                    pdf.savefig(fig)
                finally:
                    plt.close(fig)
        if not para_cliente and grupos:
            _detalle_piezas(pdf, grupos, imagen)
    return buffer.getvalue()


def _cabecera_placa(fig, ax, imagen, cfg, material, trabajo, cliente):
    x = _logo(fig, imagen, .045)
    y = .920
    nombre = _recortar(cfg.cliente or "-", 48 if cliente else 30)
    fig.text(x, y, f"Orden #{cfg.numero_orden}   ·   {nombre}",
             fontsize=13, fontweight="bold", parse_math=False)
    fig.text(.955, y, cfg.fecha, fontsize=11, ha="right")
    paso = .029
    _rotulo_trabajo(fig, trabajo, x, y - paso)
    fig.text(x, y - 2*paso, _recortar(material or "", 68), fontsize=11, parse_math=False)
    fig.text(x, y - 3*paso, ax.get_title(), fontsize=11)
    ax.set_title("")


def _pasadas(ax, guia, cfg, densas):
    """Seguir los orígenes A/B validados, con el mismo orden que Iniciar corte."""
    bloques = {"Placa": (cfg.margen, cfg.margen, cfg.largo_util, cfg.ancho_util)}
    tinta = "#204b95"
    cotas = {"V": [], "H": []}
    segmentos = []
    for p in guia.get("pasos", []):
        x, y, w, h = bloques.pop(p["origen"])
        d, n = p["medida"], p["numero"]
        avance = d + cfg.kerf
        if p["eje"] == "V":
            a, b = (x, y, d, h), (x+avance, y, w-avance, h)
            inicio, fin = (x+d, y), (x+d, y+h)
        else:
            a, b = (x, y, w, d), (x, y+avance, w, h-avance)
            inicio, fin = (x, y+d), (x+w, y+d)
        bloques[f"{n}A"], bloques[f"{n}B"] = a, b
        ax.plot(*zip(inicio, fin), color=tinta, linewidth=.9, linestyle="--", zorder=8)
        vertical = p["eje"] == "V"
        posicion = inicio[0] if vertical else inicio[1]
        cotas[p["eje"]].append((posicion, n))
        segmentos.append((p["recorrido"], n, inicio, fin))

    _numeros_interiores(ax, segmentos, tinta)
    _cotas_externas(ax, cotas, cfg, densas)


def _numeros_interiores(ax, segmentos, tinta):
    """Reservar primero las letras y las pasadas cortas, con menos posiciones posibles."""
    ax.apply_aspect()
    escala = ax.bbox.width * 72 / ax.figure.dpi / (ax.get_xlim()[1]-ax.get_xlim()[0])
    ocupados = [(*texto.get_position(), 7 + 4*(len(texto.get_text())-1)) for texto in ax.texts]
    ubicaciones = {}
    for _, n, inicio, fin in sorted(segmentos):
        dx, dy = fin[0]-inicio[0], fin[1]-inicio[1]
        radio = 4 + 3*(len(str(n))-1)
        opciones = []
        for i in sorted(range(5, 96, 2), key=lambda i: abs(i-23)):
            x, y = inicio[0]+dx*i/100, inicio[1]+dy*i/100
            distancia = min((max(abs(x-u)*escala-r-radio, abs(y-v)*escala-13)
                             for u,v,r in ocupados), default=20)
            opciones.append((distancia, x, y))
            if distancia >= 1:
                break
        _, x, y = max(opciones)
        ocupados.append((x, y, radio))
        ubicaciones[n] = (x, y)
    for n, (x, y) in sorted(ubicaciones.items()):
        ax.text(x, y, str(n), fontsize=10, ha="center", va="center", color=tinta, zorder=9,
                bbox=dict(boxstyle="round,pad=.06", fc="white", ec=tinta, lw=.7))


def _cotas_externas(ax, cotas, cfg, densas):
    """Cota acumulada al inicio del disco desde el borde original de la placa."""
    ax.apply_aspect()
    tinta = "#204b95"
    for eje, valores in cotas.items():
        vertical = eje == "V"
        longitud = cfg.placa_largo if vertical else cfg.placa_ancho
        extension = ax.bbox.width if vertical else ax.bbox.height
        escala = extension * 72 / ax.figure.dpi / (longitud + .016*max(cfg.placa_largo, cfg.placa_ancho))
        girar = vertical and densas
        separacion = 16 if girar or not vertical else 37
        lados = [[], []]
        for i, (posicion, n) in enumerate(sorted(valores)):
            punto = posicion * escala
            lado = i % 2
            lados[lado].append((punto, posicion, n))
        for lado, lista in enumerate(lados):
            if not lista:
                continue
            signo = -1 if lado else 1
            espacio = min(separacion, longitud*escala / max(1, len(lista)-1))
            anterior = -espacio
            for i, (punto, posicion, n) in enumerate(lista):
                limite = longitud*escala - (len(lista)-1-i)*espacio
                centro = min(limite, max(punto, anterior+espacio))
                anterior = centro
                delta = centro-punto
                if vertical:
                    borde = (posicion, 0 if lado else cfg.placa_ancho)
                    numero, texto = (delta, signo*14), (delta, signo*(39 if girar else 30))
                else:
                    borde = (cfg.placa_largo if lado else 0, posicion)
                    numero, texto = (-signo*16, delta), (-signo*45, delta)
                ax.annotate(str(n), borde, xytext=numero, textcoords="offset points",
                            ha="center", va="center", fontsize=10, color=tinta,
                            bbox=dict(boxstyle="round,pad=.06", fc="white", ec=tinta, lw=.7),
                            arrowprops=dict(arrowstyle="-|>", color=tinta, lw=.7, shrinkB=0))
                ax.annotate(f"{posicion:.3f}".rstrip("0").rstrip("."), borde, xytext=texto, textcoords="offset points",
                            ha="center", va="center", fontsize=10, fontweight="bold", rotation=90 if girar else 0)


def _detalle_piezas(pdf, grupos, imagen):
    """Consolidar las cantidades de todas las placas sin mezclar materiales."""
    import matplotlib.pyplot as plt
    from collections import Counter

    filas = []
    total = 0
    for material, resultado in grupos:
        codigos = colores.codigos_grupo(resultado)
        cantidades = {}
        for placa in resultado.placas:
            for pc in placa.piezas:
                p = pc.pieza
                clave = colores.clave_grupo(p.nombre_base, p.largo_final, p.ancho_final)
                fila = (codigos[clave], p.nombre_base, p.largo_corte, p.ancho_corte)
                cantidades.setdefault(fila, Counter())[placa.indice] += 1
                total += 1
        for fila in sorted(cantidades, key=lambda f: (len(f[0]), f[0])):
            filas.append((material or "Material", *fila, cantidades[fila]))

    cfg = grupos[0][1].config
    capacidad = 38
    for inicio in range(0, len(filas), capacidad):
        fig = plt.figure(figsize=_A4)
        try:
            x = _logo(fig, imagen, .045)
            fig.text(x, .944, f"Orden #{cfg.numero_orden}   ·   {_recortar(cfg.cliente or '-', 30)}",
                     fontsize=13, fontweight="bold", parse_math=False)
            fig.text(.95, .944, cfg.fecha, ha="right", fontsize=10)
            _rotulo_trabajo(fig, _lineas_trabajo(cfg.titulo_trabajo, 385), x, .918)
            fig.text(.05, .86, "Detalle de piezas", fontsize=15, fontweight="bold")
            fig.text(.95, .86, f"{total} piezas · {sum(len(r.placas) for _,r in grupos)} placas",
                     fontsize=11, ha="right")
            varias = len(grupos) > 1
            fig.text(.05, .833, "Medidas de corte en mm" if varias else
                     _recortar(f"{filas[0][0]}   ·   Medidas de corte en mm", 77), fontsize=10, parse_math=False)
            xs = (.05, .12, .395, .60, .89)
            def fila_texto(y, valores, titulo=False):
                for pos, valor in zip(xs, valores):
                    fig.text(pos, y, valor, fontsize=10, fontweight="bold" if titulo or pos==xs[0] else "normal",
                             parse_math=False)
            fila_texto(.796, ("Ref.", "Pieza", "Corte (mm)", "Placa × cantidad", "Total"), True)
            for j, (mat, ref, nombre, largo, ancho, cuenta) in enumerate(filas[inicio:inicio+capacidad]):
                y = .772 - j*.019
                if j % 2 == 0:
                    fig.add_artist(plt.Rectangle((.042,y-.004), .916, .0185, transform=fig.transFigure,
                                                 facecolor="#f0f4f8", zorder=-1))
                nombre = f"{mat} · {nombre}" if varias else nombre
                placas = "  ".join(f"{k}×{n}" for k,n in cuenta.items())
                fila_texto(y, (ref, _recortar(nombre, 22), f"{largo:g} × {ancho:g}",
                               _recortar(placas, 23), str(sum(cuenta.values()))))
            pdf.savefig(fig)
        finally:
            plt.close(fig)
