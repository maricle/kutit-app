"""Secuencia del despiece validada sobre los bloques físicos de una placa."""

from . import colores


def _reconstruir(piezas, largo, ancho, kerf):
    """Dividir por límites de piezas sin cruzar ninguna, aun si se fusionaron sobrantes."""
    pendientes = [(0, 0, largo, ancho, list(piezas))]
    divisiones = []
    while pendientes:
        x, y, w, h, grupo = pendientes.pop()
        if not grupo:
            continue
        if len(grupo) == 1 and all(abs(a - b) < 1e-5 for a, b in zip(grupo[0], (x, y, w, h))):
            continue
        opciones = []
        for eje, pos, origen, largo_bloque in (("V", 0, x, w), ("H", 1, y, h)):
            ordenadas = sorted(grupo, key=lambda p: p[pos])
            extremo = origen
            for i in range(len(grupo) + 1):
                siguiente = ordenadas[i][pos] if i < len(grupo) else origen + largo_bloque
                limite = extremo if i else siguiente
                if (
                    extremo <= siguiente + 1e-6
                    and limite - origen > kerf + 1e-6
                    and origen + largo_bloque - limite >= max(kerf - 1e-6, 1e-6)
                ):
                    opciones.append((min(i, len(grupo) - i), eje, limite - origen, i, ordenadas))
                if i < len(grupo):
                    extremo = max(extremo, siguiente + ordenadas[i][pos + 2])
        if not opciones:
            return []
        _, eje, d, i, ordenadas = max(opciones, key=lambda c: c[0])
        divisiones.append((x, y, w, h, eje, d))
        if eje == "V":
            pendientes.extend([(x + d, y, w - d, h, ordenadas[i:]), (x, y, d, h, ordenadas[:i])])
        else:
            pendientes.extend([(x, y + d, w, h - d, ordenadas[i:]), (x, y, w, d, ordenadas[:i])])
    return divisiones


def secuencia(placa, config, codigos):
    if config.tipo_corte.lower().startswith(("láser", "laser")):
        return {"aviso": "Plano láser. No se aplica la secuencia de seccionadora."}
    import formas

    if any(formas.requiere_cnc(pc.pieza.forma) for pc in placa.piezas):
        return {"aviso": "La placa contiene contornos DXF. Revisar las formas en CAM antes del corte."}

    # El optimizador reserva un kerf adicional en el borde de cada bloque.
    k = config.kerf
    largo, ancho = config.largo_util + k, config.ancho_util + k

    def clave(*valores):
        return tuple(round(v, 5) for v in valores)

    piezas = {}
    for pc in placa.piezas:
        p = pc.pieza
        ref = codigos[colores.clave_grupo(p.nombre_base, p.largo_final, p.ancho_final)]
        piezas[clave(pc.x - config.margen, pc.y - config.margen, pc.ancho_x + k, pc.alto_y + k)] = ref

    for divisiones in (placa.divisiones, None):
        if divisiones is None:
            divisiones = _reconstruir(piezas, largo, ancho, k)
        guia = _validar(divisiones, piezas, largo, ancho, k, clave)
        if guia is not None:
            if placa.repasos and divisiones is placa.divisiones:
                for paso in guia[-placa.repasos :]:
                    paso["tipo"] = "Terciario"
            return dict(pasos=guia, margen=config.margen, kerf=k)
    return {"aviso": "El plano no admite esta secuencia de guillotina. Revisar la distribución."}


def _validar(divisiones, piezas, largo, ancho, k, clave):
    bloques = {clave(0, 0, largo, ancho): "Placa"}
    pasos = []
    for i, (x, y, w, h, eje, d) in enumerate(divisiones, 1):
        origen = bloques.pop(clave(x, y, w, h), None)
        # Una zona libre fusionada por el optimizador puede atravesar un
        # corte anterior. Nunca indicar que se vuelva a unir material.
        if not origen or d <= k or (w if eje == "V" else h) - d < k - 1e-6:
            return None
        if eje == "V":
            partes = [clave(x, y, d, h), clave(x + d, y, w - d, h)]
            recorrido, total = h, ancho
        else:
            partes = [clave(x, y, w, d), clave(x, y + d, w, h - d)]
            recorrido, total = w, largo
        salidas = []
        for lado, parte in zip(("A", "B"), partes):
            nombre = f"{i}{lado}"
            bloques[parte] = nombre
            salidas.append(f"Pieza {piezas[parte]}" if parte in piezas else nombre)
        pasos.append(
            dict(
                numero=i,
                tipo="Primario" if abs(recorrido - total) < 1e-6 else "Secundario",
                origen=origen,
                eje=eje,
                medida=round(d - k, 3),
                recorrido=round(recorrido - k, 3),
                primera=salidas[0],
                resto=salidas[1],
            )
        )
    if not piezas.keys() <= bloques.keys():
        return None
    usados = {p["origen"] for p in pasos}
    for paso in pasos:
        for campo in ("primera", "resto"):
            valor = paso[campo]
            if valor not in usados and not valor.startswith("Pieza "):
                paso[campo] = "Sobrante"
    return pasos


def por_material(resultado):
    codigos = colores.codigos_grupo(resultado)
    return [secuencia(p, resultado.config, codigos) for p in resultado.placas]


def metricas(guias):
    if not guias or any("aviso" in g for g in guias):
        return None
    pasos = [p for g in guias for p in g["pasos"]]
    return {
        "cantidad_cortes": len(pasos),
        "metros_corte": round(sum(p["recorrido"] for p in pasos) / 1000, 2),
    }
