"""Diagramas de taller derivados de los mismos pasos validados que la tabla."""

from matplotlib.patches import Rectangle


def _mm(n):
    return f"{n:.3f}".rstrip("0").rstrip(".").replace(".", ",")


def etapas(guia, cfg):
    """Seguir los bloques A/B y reunir las pasadas consecutivas sobre una tira."""
    bloques = {"Placa": (cfg.largo_util, cfg.ancho_util)}
    grupos = []
    anterior = None
    for p in guia.get("pasos", []):
        eje = p["eje"]
        w, h = bloques.pop(p["origen"])
        largo, fondo = (w, h) if eje == "V" else (h, w)
        medida = p["medida"]
        resto = max(0, round(largo - medida - cfg.kerf, 3))
        if anterior != (p["origen"], eje, p["tipo"]):
            grupos.append(
                dict(tipo=p["tipo"], origen=p["origen"], eje=eje, largo=largo, fondo=fondo, tramos=[])
            )
        grupos[-1]["tramos"].append((p["primera"], medida, p["numero"]))
        for lado, valor in (("A", medida), ("B", resto)):
            bloques[f"{p['numero']}{lado}"] = (valor, fondo) if eje == "V" else (fondo, valor)
        anterior = (f"{p['numero']}B", eje, p["tipo"])
        grupos[-1]["final"] = (p["resto"], resto, None)
    for grupo in grupos:
        if grupo["final"][1] > 0:
            grupo["tramos"].append(grupo["final"])
    return grupos


def _dibujo(ax, grupo, tramos, alto):
    """Las cotas son netas. Reservar sitio para identificar sobrantes angostos."""
    apilado = grupo["eje"] == "H"
    limite = alto if apilado else 760
    minimo = 23 if apilado else 80
    suma = sum(t[1] for t in tramos)
    largos = [max(minimo, limite * t[1] / suma) for t in tramos]
    exceso = sum(largos) - limite
    flexible = sum(v - minimo for v in largos)
    pos = 0
    for i, (nombre, medida, paso) in enumerate(tramos):
        largo = largos[i] - (largos[i] - minimo) * exceso / flexible if flexible else largos[i]
        color = "white" if nombre == "Sobrante" else ("#edf6fb" if i % 2 == 0 else "#f7f4e9")
        x, y, w, h = (0, pos, 760, largo) if apilado else (pos, 0, largo, alto)
        ax.add_patch(Rectangle((x, y), w, h, facecolor=color, edgecolor="none"))
        if nombre != "Sobrante" and not nombre.startswith("Pieza"):
            nombre = ("Tira " if grupo["tipo"] == "Primario" else "Bloque ") + nombre
        etiqueta = f"{nombre}     {_mm(medida)} mm" if apilado else f"{nombre}\n{_mm(medida)} mm"
        ax.text(
            x + w / 2,
            y + h / 2,
            etiqueta,
            ha="center",
            va="center",
            fontsize=11,
            fontweight="bold",
            color="#515861" if nombre == "Sobrante" else "#152e40",
            linespacing=1.45,
        )
        pos += largo
        if paso is not None:
            xs, ys = ([0, 760], [pos, pos]) if apilado else ([pos, pos], [0, alto])
            ax.plot(xs, ys, color="#943c12", lw=1.6, ls=(0, (5, 3)), zorder=4)
            ax.text(
                -18 if apilado else pos,
                pos if apilado else alto + 14,
                str(paso),
                fontsize=11,
                ha="center",
                va="center",
                color="#803208",
                fontweight="bold",
                bbox=dict(boxstyle="round,pad=.2", fc="#fff4e4", ec="#be7041", lw=0.7),
            )
    ax.add_patch(Rectangle((0, 0), 760, alto, fill=False, ec="#405361", lw=0.85))
    ax.set(xlim=(-36, 798), ylim=(-4, alto + (11 if apilado else 31)))
    ax.axis("off")


def _paginas(grupos, disco):
    """Agrupar gráficos de la misma placa según el alto disponible en puntos A4."""
    filas = []
    alto_util = 401
    disponible = alto_util
    for g in grupos:
        n = len(g["tramos"])
        capacidad = (n + 8) // 9
        por_fila = (n + capacidad - 1) // capacidad
        for i in range(0, n, por_fila):
            parte = g["tramos"][i : i + por_fila]
            origen = g["origen"] if not i else f"{g['tramos'][i - 1][2]}B"
            largo = g["largo"] - sum(t[1] + disco for t in g["tramos"][:i])
            ultima = i + por_fila >= n
            alto = 23 * len(parte) if g["eje"] == "H" else 40
            # Título, números de paso, separación y aviso de continuación.
            espacio = alto + (32 if g["eje"] == "H" else 53) + (0 if ultima else 16)
            if espacio > disponible:
                yield filas
                filas = []
                disponible = alto_util
            filas.append((g, parte, origen, largo, ultima, alto, espacio))
            disponible -= espacio
    if filas:
        yield filas


def hojas(pdf, placa, cfg, guia, encabezado):
    import matplotlib.pyplot as plt

    for filas in _paginas(etapas(guia, cfg), cfg.kerf):
        fig = plt.figure(figsize=(297 / 25.4, 210 / 25.4))
        try:
            encabezado(fig)
            fig.text(0.05, 0.813, f"Placa {placa.indice}   /   Secuencia de corte", fontsize=15, fontweight="bold")
            fig.text(
                0.95,
                0.814,
                f"Disco {_mm(cfg.kerf)} mm   ·   Refilado {_mm(cfg.margen)} mm por borde",
                fontsize=11,
                ha="right",
            )
            y = 0.761
            for g, parte, origen, largo, ultima, alto, espacio in filas:
                tipo = g["tipo"]
                eje = g["eje"]
                sentido = (
                    "Vertical · medir desde la izquierda"
                    if eje == "V"
                    else "Horizontal · medir desde abajo"
                )
                medidas = (largo, g["fondo"]) if eje == "V" else (g["fondo"], largo)
                nombre = (
                    "Tira " + origen
                    if tipo == "Secundario" and origen == g["origen"]
                    else "Bloque " + origen
                )
                if origen == "Placa":
                    nombre = "Placa útil"
                fig.text(
                    0.05,
                    y,
                    f"{tipo}   ·   {nombre}   ·   {_mm(medidas[0])} × {_mm(medidas[1])} mm",
                    fontsize=11,
                    fontweight="bold",
                )
                fig.text(0.95, y, sentido, fontsize=11, ha="right")
                margen = 15 if eje == "H" else 35
                ax = fig.add_axes((0.01, y - (alto + margen + 4) / 595, 0.98, (alto + margen) / 595))
                _dibujo(ax, g, parte, alto)
                if not ultima:
                    fig.text(
                        0.95,
                        y - (alto + margen + 15) / 595,
                        f"Continúa en el bloque {parte[-1][2]}B →",
                        ha="right",
                        fontsize=10,
                    )
                y -= espacio / 595
            fig.text(
                0.05,
                0.064,
                "- - -   Corte numerado según la tabla de sierra. Cada medida parte del borde del bloque restante.",
                fontsize=11,
                color="#803208",
                fontweight="bold",
            )
            nota = "Esquema sin escala. Las medidas son netas. Los sobrantes quedan en blanco."
            fig.text(0.05, 0.032, nota, fontsize=11)
            pdf.savefig(fig)
        finally:
            plt.close(fig)
