"""Dibujo de una placa con matplotlib. Portado de Kutit Adrian
(kutit_kleba/src/kutit/visualizacion.py), recortado a solo `dibujar_placa`
(la usa `pdf_export.py` para la página de cada placa) — se saca
`generar_figura`/`_leyenda`, que generaban un PNG suelto con ventana
interactiva (`plt.show()`), pensado para uso de escritorio; acá no se
genera PNG, solo el PDF y el DXF.

* Cada pieza es un rectángulo con una etiqueta compacta ("A #4 764x190"):
  el código del corte, cuántas copias hay en total, y su medida final (con
  "↻" si quedó rotada). Relleno de color según su corte, al 50% opacidad.
* Los cantos se dibujan como líneas de color encima del borde
  correspondiente, siempre 100% opacas, respetando la rotación.
* El título muestra número de placa, medidas, piezas, cortes y
  aprovechamiento.
"""

from __future__ import annotations

import formas

from . import colores
from .modelos import PiezaColocada, Placa, Resultado

COLOR_PLACA = "white"
COLOR_BORDE_PLACA = "black"
COLOR_BORDE_PIEZA = "black"
ANCHO_LINEA_CANTO = 3.0


def _dibujar_cantos(ax, pc: PiezaColocada, impresion=False) -> None:
    x0, y0 = pc.x, pc.y
    x1, y1 = pc.x + pc.ancho_x, pc.y + pc.alto_y

    coordenadas = {
        "abajo": ((x0, x1), (y0, y0)),
        "arriba": ((x0, x1), (y1, y1)),
        "izquierda": ((x0, x0), (y0, y1)),
        "derecha": ((x1, x1), (y0, y1)),
    }

    for lado, espesor in colores.lados_con_canto(pc):
        xs, ys = coordenadas[lado]
        ax.plot(
            xs, ys,
            color=colores.color_de_canto(espesor),
            alpha=colores.ALPHA_CANTO,
            linewidth=1.5 if impresion else ANCHO_LINEA_CANTO,
            solid_capstyle="butt",
            zorder=5,
        )


def _dibujar_etiqueta(ax, pc: PiezaColocada, placa: Placa, codigo: str, cantidad_grupo: int) -> None:
    cx = pc.x + pc.ancho_x / 2
    cy = pc.y + pc.alto_y / 2
    lado_menor = min(pc.ancho_x, pc.alto_y)
    lado_mayor = max(pc.ancho_x, pc.alto_y)

    if lado_menor < 14 or lado_mayor < 28:
        return

    texto = colores.texto_codigo_pieza(pc, codigo, cantidad_grupo)
    tamano = max(4.0, min(7.0, lado_menor / placa.ancho * 35))
    rotacion_texto = 90 if pc.alto_y > pc.ancho_x * 1.6 else 0

    ax.text(
        cx, cy, texto,
        ha="center", va="center", fontsize=tamano, fontweight="bold",
        rotation=rotacion_texto, zorder=6,
    )


def _referencias_pdf(ax, piezas, operativo):
    """Ubicar referencias en puntos de impresión, sin reducir la tipografía."""
    from functools import lru_cache
    from matplotlib.font_manager import FontProperties
    from matplotlib.textpath import TextToPath

    fuente = FontProperties(size=11, weight="bold")
    medidor = TextToPath()

    @lru_cache(maxsize=512)
    def ancho_texto(texto):
        return medidor.get_text_width_height_descent(texto, fuente, False)[0] + 6

    ax.apply_aspect()
    escala = 72 / ax.figure.dpi
    ancho, alto = ax.bbox.width * escala, ax.bbox.height * escala
    sx = ancho / (ax.get_xlim()[1] - ax.get_xlim()[0])
    sy = alto / (ax.get_ylim()[1] - ax.get_ylim()[0])
    ocupadas = []
    contornos = []
    pendientes = []
    estilo = dict(fontsize=11, fontweight="bold", ha="center", va="center", zorder=7)
    for pc, codigo, cantidad in piezas:
        x, y = pc.x + pc.ancho_x / 2, pc.y + pc.alto_y / 2
        cx = (x - ax.get_xlim()[0]) * sx
        cy = (y - ax.get_ylim()[0]) * sy
        w, h = pc.ancho_x * sx, pc.alto_y * sy
        contornos.append((cx, cy, w, h))
        vertical = h > w
        disponible, fondo = max(w, h), min(w, h)
        texto = colores.texto_codigo_pieza(pc, codigo, cantidad)
        medidas = texto.split(" ", 2)[2]
        opciones = (
            texto, f"{codigo}#{cantidad} {medidas}", f"{codigo} #{cantidad}\n{medidas}",
            f"{codigo} {medidas}", f"{codigo}\n{medidas}", codigo,
        )
        if operativo:
            ax.text(x, y, codigo, rotation=90 if vertical else 0,
                    **{**estilo, "fontsize": 10 if fondo < 16 else 11})
            continue
        for etiqueta in opciones:
            lineas = etiqueta.splitlines()
            largo = max(map(ancho_texto, lineas))
            espesor = 15 * len(lineas)
            if disponible >= largo and fondo >= espesor:
                ax.text(x, y, etiqueta, rotation=90 if vertical else 0, **estilo)
                ocupadas.append((cx, cy, espesor if vertical else largo, largo if vertical else espesor))
                break
        else:
            pendientes.append((cx, cy, ancho_texto(codigo), codigo, x, y, w, h))

    for i, (cx, cy, largo, codigo, x, y, w, h) in enumerate(pendientes):
        # Escalonar las flechas en tiras contiguas para que no coincidan.
        desplazamiento = ((i % 4) - 1.5) * min(16, max(w, h) / 4)
        if h > w:
            cy += desplazamiento
            y += desplazamiento / sy
        else:
            cx += desplazamiento
            x += desplazamiento / sx
        # Buscar alrededor de la pieza, evitando tapar otras letras.
        def candidatos():
            for radio in range(16, int(max(ancho, alto)) + 32, 16):
                for delta in range(0, radio + 1, 16):
                    for signo in (1, -1):
                        for lado in (radio, -radio):
                            yield cx + lado, cy + signo * delta
                            yield cx + signo * delta, cy + lado
        alternativa = None
        for u, v in candidatos():
            if not (largo/2 <= u <= ancho-largo/2 and 8 <= v <= alto-8):
                continue
            if all(abs(u-a)*2 >= largo+w or abs(v-b)*2 >= 15+h for a,b,w,h in ocupadas):
                if alternativa is None:
                    alternativa = u, v
                if max(abs(u-cx), abs(v-cy)) > 80:
                    u, v = alternativa
                    break
                if all(abs(u-a)*2 >= largo+w or abs(v-b)*2 >= 15+h for a,b,w,h in contornos):
                    break
        else:
            u, v = alternativa or (cx, cy)
        ocupadas.append((u, v, largo, 15))
        ax.annotate(codigo, (x, y), xytext=(u-cx, v-cy), textcoords="offset points",
                    arrowprops=dict(arrowstyle="->", color="#333333", lw=.8, shrinkB=0, mutation_scale=7),
                    bbox=dict(boxstyle="square,pad=0.05", fc="white", ec="none"), **estilo)


def dibujar_placa(ax, placa: Placa, resultado: Resultado, colores_grupo: dict[colores.ClaveGrupo, str],
                  *, impresion=False, operativo=False) -> None:
    """Dibuja una placa completa con todas sus piezas en el eje dado."""
    from matplotlib.colors import to_rgba
    from matplotlib.patches import Polygon, Rectangle

    config = resultado.config
    codigos_grupo = colores.codigos_grupo(resultado)
    conteo = colores.conteo_grupo(resultado)

    ax.add_patch(
        Rectangle((0, 0), placa.largo, placa.ancho, facecolor=COLOR_PLACA, edgecolor=COLOR_BORDE_PLACA,
                   linewidth=1.6, zorder=1)
    )

    if config.margen > 0:
        ax.add_patch(
            Rectangle(
                (config.margen, config.margen), config.largo_util, config.ancho_util,
                facecolor="none", edgecolor="#9E9E9E", linewidth=0.8, linestyle="--", zorder=2,
            )
        )

    for sobrante in (placa.sobrantes if not impresion or operativo else []):
        ax.add_patch(
            Rectangle(
                (sobrante.x, sobrante.y), sobrante.ancho_x, sobrante.alto_y,
                facecolor="white", edgecolor="#d5d5d5" if impresion else colores.COLOR_SOBRANTE, hatch=colores.HATCH_SOBRANTE,
                linewidth=0.0, zorder=2,
            )
        )

    referencias = []
    for pc in placa.piezas:
        clave = colores.clave_grupo(pc.pieza.nombre_base, pc.pieza.largo_final, pc.pieza.ancho_final)
        color_relleno = to_rgba(colores_grupo[clave], .25 if impresion else colores.ALPHA_GRUPO)
        if pc.pieza.forma:
            # Pieza con forma: rectángulo que ocupa punteado, forma real
            # rellena y calados en blanco encima.
            ax.add_patch(
                Rectangle((pc.x, pc.y), pc.ancho_x, pc.alto_y, facecolor="none",
                           edgecolor="#9E9E9E", linewidth=0.6, linestyle="--", zorder=3)
            )
            for contorno in formas.ubicar(pc.pieza.forma, pc.x, pc.y, pc.rotada):
                ax.add_patch(Polygon(
                    contorno["puntos"], closed=True,
                    facecolor="white" if contorno["hueco"] else color_relleno,
                    edgecolor=COLOR_BORDE_PIEZA, linewidth=0.8, zorder=4 if contorno["hueco"] else 3,
                ))
        else:
            ax.add_patch(
                Rectangle((pc.x, pc.y), pc.ancho_x, pc.alto_y, facecolor=color_relleno,
                           edgecolor=COLOR_BORDE_PIEZA, linewidth=1.0, zorder=3)
            )
        _dibujar_cantos(ax, pc, impresion)
        if impresion:
            referencias.append((pc, codigos_grupo[clave], conteo[clave]))
        else:
            _dibujar_etiqueta(ax, pc, placa, codigos_grupo[clave], conteo[clave])

    margen_vista = max(placa.largo, placa.ancho) * (0.008 if impresion else 0.03)
    ax.set_xlim(-margen_vista, placa.largo + margen_vista)
    ax.set_ylim(-margen_vista, placa.ancho + margen_vista)
    ax.set_aspect("equal")
    if impresion:
        _referencias_pdf(ax, referencias, operativo)
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)

    # "Cortes" (pasadas de sierra) no se muestra acá a propósito: es
    # terminología técnica de taller que no aporta en la vista que también
    # ve el cliente en el formulario público — el PDF interno ya lo tiene
    # en su tabla de métricas (resumen.py).
    ax.set_title(
        f"Placa {placa.indice}  ·  {placa.largo:g} x {placa.ancho:g} mm  ·  "
        f"{len(placa.piezas)} piezas  ·  "
        f"aprovechamiento {placa.aprovechamiento:.1f}%",
        fontsize=11, pad=8,
    )
