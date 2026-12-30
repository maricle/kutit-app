// Coordenadas en mm desde abajo a la izquierda, igual que en la tabla de sierra.
function pasosSierra(datos) {
  const lista = [];
  for (const [i, placa] of datos.placas.entries()) {
    const guia = datos.seccionadora?.[i];
    if (!guia?.pasos || guia.aviso) return [];
    const {kerf, margen} = guia;
    const base = {x:0, y:0, w:placa.largo - 2*margen, h:placa.ancho - 2*margen};
    const bloques = new Map([['Placa', base]]);
    for (const paso of guia.pasos) {
      const origen = bloques.get(paso.origen);
      if (!origen || !['H','V'].includes(paso.eje)) return [];
      bloques.delete(paso.origen);
      const vertical = paso.eje === 'V';
      const lado = vertical ? 'w' : 'h';
      const eje = vertical ? 'x' : 'y';
      const avance = paso.medida + kerf;
      const resto = origen[lado] - avance;
      if (!(resto >= -0.01 && paso.medida > 0)) return [];
      const a = {...origen, [lado]:paso.medida};
      const b = {...origen, [lado]:Math.max(0,resto), [eje]:origen[eje]+avance};
      bloques.set(paso.numero+'A', a);
      bloques.set(paso.numero+'B', b);
      lista.push({i, placa, guia, paso, base, origen, a, b, vertical});
    }
  }
  return lista;
}

function prepararGuiaSierra(boton, datos) {
  boton.hidden = true;
  if (datos.tipo_corte !== 'vertical' || datos.materiales_sin_medida?.length) return;
  const pasos = pasosSierra(datos);
  if (!pasos.length || pasos.length !== datos.cantidad_cortes) return;
  const orden = boton.dataset.orden;
  const clave = 'kutit.sierra.' + orden;
  const plano = JSON.stringify([datos.placas.map(p => [p.material,p.largo,p.ancho]), datos.seccionadora]);
  const dialogo = document.getElementById('guiaSierra');
  const campo = nombre => document.getElementById('guia'+nombre);
  const avanzar = campo('Avanzar');
  const mm = n => n.toLocaleString('es-AR',{maximumFractionDigits:3});
  const medida = bloque => mm(bloque.w)+' × '+mm(bloque.h)+' mm';
  let indice = 0;

  function dibujar({base, a, b, paso, vertical}) {
    const svg = dialogo.querySelector('svg');
    svg.setAttribute('viewBox', [0,0,base.w,base.h].join(' '));
    const rects = svg.querySelectorAll('rect');
    const etiquetas = campo('Salidas').children;
    [a,b].forEach((r,j) => {
      const rect = rects[j+1];
      rect.setAttribute('x',r.x);
      rect.setAttribute('y',base.h-r.y-r.h);
      rect.setAttribute('width',r.w);
      rect.setAttribute('height',r.h);
      const nombre = j ? paso.resto : paso.primera;
      const lado = vertical ? ['Izquierda','Derecha'] : ['Abajo','Arriba'];
      etiquetas[j].hidden = !r.w || !r.h;
      etiquetas[j].textContent = lado[j]+' · '+nombre+' · '+medida(r);
    });
    const linea = svg.querySelector('line');
    linea.setAttribute('x1',vertical ? a.x+a.w : a.x);
    linea.setAttribute('x2',a.x+a.w);
    linea.setAttribute('y1',base.h-a.y-a.h);
    linea.setAttribute('y2',base.h-a.y-(vertical ? 0 : a.h));
  }

  function mostrar() {
    const fin = indice === pasos.length;
    const actual = pasos[fin ? indice-1 : indice];
    const {i,placa,guia,paso,base,origen,vertical} = actual;
    const progreso = dialogo.querySelector('progress');
    progreso.max = pasos.length;
    progreso.value = indice;
    campo('Titulo').textContent = 'Pedido #'+orden+' · Placa '+(i+1)+' de '+datos.placas.length;
    campo('Material').textContent = (placa.material || '')+' · Placa útil '+medida(base);
    campo('Anterior').disabled = !indice;
    campo('Reiniciar').hidden = !indice;
    campo('Detalle').hidden = fin;
    dialogo.querySelector('article').scrollTop = 0;
    if (fin) {
      campo('Paso').textContent = 'Secuencia completa';
      campo('Medida').textContent = pasos.length+' cortes';
      campo('Direccion').textContent = 'El estado de la orden sigue sin cambios.';
      avanzar.textContent = 'Cerrar';
      return;
    }
    campo('Paso').textContent = 'Corte '+paso.numero+' de '+guia.pasos.length+' · '+paso.tipo+' · '+(indice+1)+'/'+pasos.length+' del pedido';
    campo('Medida').textContent = mm(paso.medida)+' mm';
    campo('Direccion').textContent = vertical ? 'Vertical · Medir desde la izquierda' : 'Horizontal · Medir desde abajo';
    campo('Origen').textContent = (paso.origen === 'Placa' ? 'Placa refilada' : 'Bloque '+paso.origen)+' · '+medida(origen);
    campo('Disco').textContent = 'Disco '+mm(guia.kerf)+' mm · Refilado '+mm(guia.margen)+' mm por borde · Recorrido '+mm(paso.recorrido)+' mm';
    dibujar(actual);
    const siguiente = pasos[indice+1];
    avanzar.textContent = !siguiente ? 'Finalizar guía' : siguiente.i !== i ? 'Siguiente placa · '+(siguiente.i+1) : 'Siguiente →';
  }

  function ir(posicion) {
    indice = posicion;
    try {
      localStorage.setItem(clave, JSON.stringify({plano,indice}));
      campo('Aviso').textContent = 'Avance guardado en este navegador.';
    } catch {
      campo('Aviso').textContent = 'No se pudo guardar el avance en este navegador.';
    }
    mostrar();
  }
  boton.hidden = false;
  boton.onclick = () => {
    if (!campoPlanoVigente()) return;
    try {
      const previo = JSON.parse(localStorage.getItem(clave));
      if (previo?.plano === plano && Number.isInteger(previo.indice) && previo.indice >= 0 && previo.indice <= pasos.length) {
        indice = previo.indice;
      }
    } catch { /* El visor también funciona sin almacenamiento local. */ }
    dialogo.showModal();
    mostrar();
  };
  function campoPlanoVigente() {
    return !boton.disabled && document.getElementById('planoDesactualizado').hidden;
  }
  campo('Salir').onclick = () => dialogo.close();
  campo('Reiniciar').onclick = () => {
    if (confirm('¿Volver al primer corte y borrar el avance de esta guía?')) ir(0);
  };
  campo('Anterior').onclick = () => { if (indice) ir(indice-1); };
  avanzar.onclick = evento => {
    if (evento.detail > 1) return;
    if (indice === pasos.length) dialogo.close();
    else ir(indice+1);
  };
}
