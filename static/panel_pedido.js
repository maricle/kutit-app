/* Lo que comparten "Nueva solicitud" y el detalle de un pedido: material y
 * tipo de corte, carga de piezas, mensajes y el diagrama en vivo
 * (templates/_cortes_y_diagrama.html). Cada página define `tablaLineas` (PanelLineas.crear)
 * y después llama a `iniciarPedido`.
 */

function escaparHtml(t){
  return String(t).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

// ---------------------------------------------------------------- mensajes
function mostrarAviso(idCaja, tipo, texto){
  const box = document.getElementById(idCaja);
  box.className = texto ? 'alert py-2 mb-2 ' + (tipo === 'ok' ? 'alert-success' : 'alert-danger') : 'd-none';
  box.textContent = texto || '';
}
function mostrarMensaje(tipo, texto){ mostrarAviso('msgBox', tipo, texto); }
function mostrarMensajePlano(tipo, texto){ mostrarAviso('planoMsg', tipo, texto); }

// `fetch` que devuelve el JSON o lanza un Error con un texto para mostrar.
async function pedirJson(url, opciones, errorPorDefecto){
  const res = await fetch(url, opciones);
  const data = await res.json().catch(() => ({}));
  if (!res.ok){
    throw new Error(typeof data.detail === 'string' ? data.detail
      : data.detail ? JSON.stringify(data.detail) : errorPorDefecto);
  }
  return data;
}

function conJson(metodo, datos){
  return {method: metodo, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(datos)};
}

// ---------------------------------------------------------------- carga de piezas
function agregarListadoPegado(){
  const area = document.getElementById('textoListado');
  const n = tablaLineas.pegarTexto(area.value);
  if (!n){
    mostrarMensaje('err', 'No se reconoció ninguna pieza. Cada línea tiene que tener al menos largo y ancho (ej. "2 laterales 700x550").');
    return;
  }
  area.value = '';
  mostrarMensaje('ok', `Se agregaron ${n} pieza(s) del listado. Revisalas.`);
}

async function cargarDesdeFoto(input){
  const archivo = input.files[0];
  if (!archivo) return;
  const btn = document.getElementById('btnCargarFoto');
  const texto = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Analizando foto...';
  mostrarMensaje('', '');
  const formData = new FormData();
  formData.append('imagen', archivo);
  try{
    const data = await analizarFoto('/dashboard/extraer-piezas', formData);
    if (!data) return;
    if (!data.piezas || !data.piezas.length) throw new Error('No se encontraron piezas reconocibles en la foto.');
    tablaLineas.agregarVarias(data.piezas, {reemplazarVacias: true});
    mostrarMensaje('ok', `Se agregaron ${data.piezas.length} pieza(s) desde la foto. Revisalas.`);
  }catch(err){
    mostrarMensaje('err', err.message || 'No se pudo extraer la info de la imagen.');
  }finally{
    btn.disabled = false;
    btn.textContent = texto;
    input.value = '';
  }
}

// ---------------------------------------------------------------- datos del corte
function datosDeCorte(){
  const select = document.getElementById('material');
  const opcion = select.options[select.selectedIndex];
  const conMaterial = document.getElementById('conMaterial').checked;
  // El material se manda aunque el cliente traiga su placa: dice qué placa
  // es y su medida. con_material solo decide si se cobra.
  const id = clave => opcion && opcion.dataset[clave] ? Number(opcion.dataset[clave]) : null;
  return {
    con_material: conMaterial,
    material: select.value || null,
    material_id: id('id'),
    material_manual_id: id('manualId'),
    tipo_corte: document.getElementById('tipoCorte').value || null,
    cortes: tablaLineas.recolectar().filter(c => c.alto > 0 && c.ancho > 0),
  };
}

// Qué falta para poder calcular ('' = está todo).
function faltaParaCalcular(datos){
  if (!datos.material) return 'Elegí el material.';
  if (!datos.tipo_corte) return 'Elegí el tipo de corte.';
  if (!datos.cortes.length) return 'Cargá al menos un corte.';
  return '';
}

// ---------------------------------------------------------------- diagrama en vivo
/* Conecta los cortes con el diagrama (templates/_cortes_y_diagrama.html).
 * Cada cambio en lo que define el diagrama (piezas, material, tipo de corte,
 * espesor de canto) pide, un momento después, una vista previa al servidor:
 * no guarda nada ni genera archivos. El plano guardado (de donde salen el
 * DXF, el PDF y las etiquetas, y el que ve el cliente) cambia solo con
 * `generarPlano`.
 *   nombreJpg       comienzo del nombre de los JPG que se descargan.
 *   datosPlano()    lo que define el diagrama (se manda tal cual a la vista previa).
 *   plano           solo en el detalle: null, o {placas, alDia} del plano guardado.
 *   planoGuardado() trae el plano guardado, con sus imágenes.
 *   generar(automatico)  genera y guarda el plano; devuelve el resumen.
 *   automatico      true = al abrir, generar el plano guardado si todavía no hay.
 *   bloqueada       true = no se puede editar: no hay vista previa.
 *   alCambiarEstado()    se llama al refrescar (para los botones de la página).
 * Devuelve {generarPlano, planoAlDia}. */
function iniciarPedido(opts){
  const el = id => document.getElementById(id);
  const foto = () => JSON.stringify(opts.datosPlano());
  const esDetalle = typeof opts.planoGuardado === 'function';
  const fotoInicial = foto();  // el plano guardado se dibuja con los datos al abrir
  const ESPERA_MS = 900;

  // Plano guardado.
  let hayGuardado = !!opts.plano;
  let fotoGuardado = opts.plano && opts.plano.alDia ? foto() : null;
  let cargandoGuardado = !!opts.plano;
  // Lo que se ve: null = nada todavía; si no, la foto de los datos dibujados.
  let fotoMostrada = null;
  let mostrandoGuardado = false;
  let calculando = false, generando = false;
  let numero = 0, controlador = null, temporizador = null;

  const planoAlDia = () => hayGuardado && fotoGuardado === foto();

  function refrescar(){
    const datos = opts.datosPlano();
    const actual = JSON.stringify(datos);
    el('materialLabel').textContent = datos.con_material ? 'Material' : 'Placa que trae el cliente';
    el('cortesCantidad').textContent = `(${datos.cortes.reduce((n, c) => n + c.cantidad, 0)})`;

    const ocupado = calculando || generando || cargandoGuardado;
    const alDia = planoAlDia();
    const estado = el('diagramasEstado');
    estado.className = '';
    if (ocupado){
      estado.textContent = cargandoGuardado ? 'Cargando el plano…' : 'Acomodando piezas…';
    } else if (fotoMostrada === null){
      estado.textContent = '';
    } else if (fotoMostrada !== actual){
      estado.textContent = 'Esperando que termines de cargar…';
    } else if (mostrandoGuardado || actual === fotoGuardado){
      estado.textContent = alDia ? 'Plano guardado' : 'Plano guardado (desactualizado)';
      if (!alDia) estado.className = 'aviso';
    } else {
      estado.textContent = esDetalle ? 'Vista previa, sin guardar' : 'Vista previa';
      estado.className = 'vista';
    }
    el('panelDiagramas').classList.toggle('calculando', calculando || generando);
    el('panelDiagramas').setAttribute('aria-busy', ocupado ? 'true' : 'false');

    el('planoDesactualizado').hidden = !hayGuardado || alDia || cargandoGuardado;
    const iniciar = el('iniciarCorte');
    // La guía de sierra y los archivos para la máquina usan el plano guardado:
    // solo se habilitan si está al día y es lo que se ve.
    if (iniciar) iniciar.disabled = !alDia || ocupado || fotoMostrada !== actual;
    document.querySelectorAll('.descarga-plano[href*="?"]').forEach(a => {
      const deshabilitado = !alDia || ocupado;
      a.classList.toggle('disabled', deshabilitado);
      a.setAttribute('aria-disabled', String(deshabilitado));
      a.tabIndex = deshabilitado ? -1 : 0;
    });
    const falta = faltaParaCalcular(datos);
    el('planoVacio').hidden = fotoMostrada !== null || (!ocupado && !!el('planoNoCalculable'));
    el('planoVacio').textContent = cargandoGuardado ? 'Cargando el plano…'
      : ocupado ? 'Acomodando piezas…'
      : falta ? `${falta} El diagrama aparece acá solo.`
      : 'Acomodando piezas…';
    if (opts.alCambiarEstado) opts.alCambiarEstado();
  }

  // ---- vista previa ----
  function programar(){
    refrescar();
    if (opts.bloqueada) return;
    clearTimeout(temporizador);
    temporizador = setTimeout(vistaPrevia, ESPERA_MS);
  }

  async function vistaPrevia(){
    const datos = opts.datosPlano();
    const actual = JSON.stringify(datos);
    if (actual === fotoMostrada || generando) return;  // ya se ve esto
    if (controlador) controlador.abort();
    controlador = null;
    if (faltaParaCalcular(datos)){
      numero++; calculando = false;
      fotoMostrada = null; mostrandoGuardado = false;
      el('planoPlacas').innerHTML = ''; el('planoResumen').innerHTML = '';
      mostrarMensajePlano('', '');
      refrescar();
      return;
    }
    const n = ++numero;
    controlador = new AbortController();
    calculando = true;
    refrescar();
    try{
      const data = await pedirJson('/dashboard/calcular-cortes',
        {...conJson('POST', datos), signal: controlador.signal}, 'No se pudo armar el diagrama');
      if (n !== numero) return;  // llegó tarde: ya hay un pedido más nuevo
      mostrarMensajePlano('', '');
      renderPlano(opts.nombreJpg, data);
      el('planoNoCalculable')?.remove();
      fotoMostrada = actual;
      mostrandoGuardado = false;
    }catch(err){
      if (n !== numero || (err && err.name === 'AbortError')) return;
      // Ej. una pieza más grande que la placa: se avisa en el diagrama y se
      // espera al próximo cambio para volver a probar.
      mostrarMensajePlano('err', err.message || 'No se pudo armar el diagrama.');
      fotoMostrada = actual;
      mostrandoGuardado = false;
      el('planoPlacas').innerHTML = '';
      el('planoResumen').innerHTML = '';
    }finally{
      if (n === numero){ calculando = false; refrescar(); }
    }
  }

  // ---- plano guardado (detalle) ----
  async function mostrarGuardado(){
    try{
      const data = await opts.planoGuardado();
      if (!cargandoGuardado) return;  // mientras tanto llegó algo más nuevo
      if (data.placas.length){
        renderPlano(opts.nombreJpg, data);
        fotoMostrada = fotoInicial;
        mostrandoGuardado = true;
      } else {
        mostrarMensajePlano('ok', 'Este plano es anterior a que se guardaran los gráficos. Los archivos se pueden descargar; el gráfico aparece al cambiar algo o al actualizar el plano.');
      }
    }catch(err){
      if (!cargandoGuardado) return;
      mostrarMensajePlano('err', 'No se pudo cargar el gráfico guardado. Recargá la página.');
    }
    cargandoGuardado = false;
    refrescar();
  }

  // Genera y guarda el plano con lo que está guardado del pedido. Lanza un
  // Error con un texto para mostrar si no se pudo.
  async function generarPlano(automatico){
    if (!opts.generar) return;
    const pedida = foto();
    clearTimeout(temporizador);
    if (controlador) controlador.abort();
    numero++; calculando = false;
    generando = true;
    refrescar();
    try{
      const data = await opts.generar(automatico);
      cargandoGuardado = false;
      hayGuardado = true;
      fotoGuardado = pedida;
      mostrarMensajePlano('', '');
      renderPlano(opts.nombreJpg, data);
      fotoMostrada = pedida;
      mostrandoGuardado = true;
      document.querySelectorAll('.descarga-plano').forEach(a => {
        a.classList.remove('disabled');
        a.removeAttribute('aria-disabled');
        a.removeAttribute('tabindex');
      });
      ['planoGuardadoInfo', 'planoNoCalculable'].forEach(id => el(id)?.remove());
      return data;
    }finally{
      generando = false;
      refrescar();
      if (foto() !== fotoMostrada) programar();  // hubo cambios mientras tanto
    }
  }

  document.addEventListener('input', programar);
  document.addEventListener('change', programar);
  // Agregar, quitar o importar piezas vuelve a dibujar la tabla.
  new MutationObserver(programar).observe(document.querySelector('#tablaLineas tbody'), {childList: true});

  refrescar();
  if (opts.plano) mostrarGuardado();
  // Recién creado desde Nueva solicitud: la dirección trae #diagramas. Ya no
  // hace falta (el diagrama está siempre a la vista).
  if (location.hash === '#diagramas') history.replaceState(null, '', location.pathname + location.search);
  if (opts.automatico){
    generarPlano(true).catch(err => mostrarMensajePlano('err', err.message || 'No se pudo calcular el plano.'));
  } else if (!opts.plano && !opts.bloqueada && !el('planoNoCalculable')){
    vistaPrevia();
  }

  return {generarPlano, planoAlDia};
}

// ---------------------------------------------------------------- diagrama
// `base`: comienzo del nombre de los JPG que se descargan.
function renderPlano(base, data){
  const iniciar = document.getElementById('iniciarCorte');
  if (iniciar) prepararGuiaSierra(iniciar, data);
  const mm = n => Number(n).toLocaleString('es-AR');
  const router = data.estimacion_router;
  const recorrido = data.tipo_corte === 'vertical'
    ? `<strong>${data.cantidad_cortes} cortes rectos</strong> · ${mm(data.metros_corte)} m de recorrido de sierra`
    : `<strong>${data.metros_recorrido ?? data.metros_corte} m</strong> de corte`;
  const corte = data.tipo_corte_nombre
    ? `<strong>${escaparHtml(data.tipo_corte_nombre)}</strong>: corte de ${mm(data.corte_mm)} mm, margen de ${mm(data.margen_mm)} mm<br>` : '';
  document.getElementById('planoResumen').innerHTML = `
    ${corte}<strong>${data.num_placas}</strong> placa(s) ·
    <strong>${data.total_piezas}</strong> piezas ·
    aprovechamiento <strong>${data.aprovechamiento}%</strong> ·
    ${recorrido} · ${data.metros_canto} m de canto
    ${data.tipo_corte === 'router' && data.piezas_cnc != null ? `<div>Rectas: ${data.piezas_rectas} piezas · ${data.cortes_rectos} cortes. CNC: ${data.piezas_cnc} piezas · ${mm(data.metros_cnc)} m por pasada.</div>` : ''}
    ${router ? `<div>Estimación CNC a $${mm(router.tarifa_hora)}/h · ${mm(router.recorrido_m)} m con pasadas · ${mm(router.minutos)} min · <strong>$${mm(router.importe)}</strong> (solo tiempo de corte)</div>` : ''}
    ${(data.grupos || []).length > 1 ? `<ul class="mb-0 pl-3">${data.grupos.map(g =>
      `<li><strong>${escaparHtml(g.material || 'Material')}</strong>: ${g.num_placas} placa(s), ${g.total_piezas} piezas, ${g.aprovechamiento}% aprovechamiento</li>`).join('')}</ul>` : ''}
    ${(data.materiales_sin_medida || []).length ? `<div class="alert alert-warning py-2 mt-1 mb-0">No se calcularon (sin medida de placa configurada): <strong>${data.materiales_sin_medida.map(escaparHtml).join(', ')}</strong>.</div>` : ''}
  `;

  const cont = document.getElementById('planoPlacas');
  cont.innerHTML = '';
  cont.classList.toggle('una-placa', data.placas.length === 1);
  data.placas.forEach((placa, i) => {
    const material = placa.material ? placa.material + ' · ' : '';
    const fig = document.createElement('figure');
    fig.className = 'placa-diagrama';
    const pie = document.createElement('figcaption');
    const numero = document.createElement('strong');
    numero.textContent = `Placa ${i + 1} de ${data.num_placas}`;
    pie.append(numero, ` · ${material}${placa.medida_sierra ?? `${placa.ancho} × ${placa.largo} mm`} · ${placa.piezas} piezas · ${placa.aprovechamiento}%`);
    const img = document.createElement('img');
    img.className = 'placa-ampliable';
    img.src = 'data:image/png;base64,' + placa.imagen_base64;
    img.title = 'Tocá para ampliar o descargar en JPG';
    img.alt = img.dataset.titulo = `${material}Placa ${i + 1} de ${data.num_placas} · ${placa.medida_sierra ?? `${placa.ancho} × ${placa.largo} mm`}`;
    img.dataset.archivo = `${base}-placa-${i + 1}${placa.material ? '-' + placa.material : ''}`;
    fig.append(pie, img);
    const guia = data.seccionadora?.[i];
    if (guia) {
      const bloque = document.createElement('details');
      bloque.className = 'text-left mt-2';
      const pasos = guia.pasos || [];
      const primarios = pasos.filter(p => p.tipo === 'Primario').length;
      const titulo = document.createElement('summary');
      const terciarios = pasos.filter(p => p.tipo === 'Terciario').length;
      titulo.textContent = guia.aviso || ('Seccionadora · ' + primarios + ' primarios · ' + (pasos.length - primarios - terciarios) + ' secundarios' + (terciarios ? ' · ' + terciarios + ' terciarios' : ''));
      bloque.append(titulo);
      if (pasos.length) {
        const ayuda = document.createElement('p');
        ayuda.textContent = 'Medidas en mm sobre el bloque indicado. V desde la izquierda, H desde abajo. Margen por borde ' + guia.margen + ' mm. Verificá el ancho del disco (' + guia.kerf + ' mm) antes de cortar.';
        const tabla = document.createElement('table');
        tabla.className = 'table table-sm table-responsive';
        const cabecera = tabla.createTHead().insertRow();
        for (const nombre of ['Nº','Tipo','Bloque','Eje','Medida','Recorrido','Primera','Resto']) {
          const th = document.createElement('th');
          th.textContent = nombre;
          cabecera.append(th);
        }
        const cuerpo = tabla.createTBody();
        for (const p of pasos) {
          const fila = cuerpo.insertRow();
          for (const valor of [p.numero,p.tipo,p.origen,p.eje,p.medida,p.recorrido,p.primera,p.resto]) fila.insertCell().textContent = valor;
        }
        bloque.append(ayuda, tabla);
      }
      fig.append(bloque);
    }
    cont.appendChild(fig);
  });
}
