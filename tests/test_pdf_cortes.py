import unittest
from unittest.mock import patch

from optimizador.servicio import calcular_resultado, generar_pdf


class ImpresionA4(unittest.TestCase):
    def test_una_hoja_por_placa_sin_datos_de_taller_en_el_cliente(self):
        piezas = [dict(descripcion="Frente", alto=800, ancho=450, cantidad=3),
                  dict(descripcion="Base", alto=750, ancho=425, cantidad=1)]
        plano = calcular_resultado(piezas, 1000, 1000, 4, 10, "agregar", .45, 0, False,
                                   titulo_trabajo="Cocina departamento 3B", vertical=True)
        self.assertEqual(len(plano.placas), 2)
        for cliente in (True, False):
            paginas = []
            detalle = []

            def revisar(fig):
                if fig.get_figheight() > fig.get_figwidth():
                    self.assertEqual(paginas, [1, 2])
                    detalle.extend(t.get_text() for t in fig.texts)
                    return
                placa = plano.placas[len(paginas)]
                paginas.append(placa.indice)
                self.assertEqual([round(v*25.4) for v in fig.get_size_inches()], [297, 210])
                encabezado = [t.get_text() for t in fig.texts]
                self.assertTrue(any("Cocina departamento 3B" in t for t in encabezado))
                self.assertFalse(any("Piezas a cortar" in t for t in encabezado))
                etiquetas = [t.get_text() for t in fig.axes[0].texts]
                numeros = [int(t.get_text()) for t in fig.axes[0].texts
                           if t.get_text().isdigit() and not hasattr(t, "xy")]
                if not cliente:
                    cotas = [t.get_text() for t in fig.axes[0].texts if hasattr(t, "xy")]
                    self.assertEqual(len(cotas), placa.cortes * 2)
                    self.assertIn(str(int(placa.divisiones[0][-1] - 4 + 10)), cotas)
                self.assertEqual(numeros, [] if cliente else list(range(1, placa.cortes+1)))
                if cliente:
                    self.assertEqual(len(etiquetas), len(placa.piezas))
                    for pc, etiqueta in zip(placa.piezas, etiquetas):
                        self.assertIn(f"{pc.pieza.largo_final:g}x{pc.pieza.ancho_final:g}", etiqueta)

            with patch("matplotlib.backends.backend_pdf.PdfPages.savefig", side_effect=revisar):
                generar_pdf([("MDF", plano)], para_cliente=cliente)
            self.assertEqual(paginas, [1, 2])
            self.assertEqual("Frente" in detalle, not cliente)

    def test_referencias_en_tiras_angostas(self):
        piezas = [dict(descripcion=f"Pieza {i:02}", alto=300+i, ancho=12 if i < 4 else 125+i,
                       cantidad=1) for i in range(30)]
        plano = calcular_resultado(piezas, 1830, 2600, 4, 10, "agregar", .45, 0, False)
        referencias = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ") + ["AA", "AB", "AC", "AD"]
        tabla, dibujo = [], []

        def revisar(fig):
            tabla.extend(t.get_text() for t in fig.texts if t.get_text() in referencias)
            for t in fig.axes[0].texts:
                if t.get_text() in referencias:
                    self.assertGreaterEqual(t.get_fontsize(), 10)
                    dibujo.append(t.get_text())

        with patch("matplotlib.backends.backend_pdf.PdfPages.savefig", side_effect=revisar):
            generar_pdf([("MDF", plano)])
        self.assertCountEqual(tabla, referencias)
        self.assertCountEqual(dibujo, referencias)
