/* Lo que comparten "Nueva solicitud" y el detalle de un pedido: material y
 * tipo de corte, carga de piezas, mensajes y las solapas Cortes y Diagramas
 * (templates/_solapas.html). Cada página define `tablaLineas` (PanelLineas.crear)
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
    const data = await pedirJson('/dashboard/extraer-piezas', {method: 'POST', body: formData}, 'No se pudo leer la imagen');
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
  const id = clave => conMaterial && opcion && opcion.dataset[clave] ? Number(opcion.dataset[clave]) : null;
  return {
    con_material: conMaterial,
    material: conMaterial ? (select.value || null) : null,
    material_id: id('id'),
    material_manual_id: id('manualId'),
    tipo_corte: document.getElementById('tipoCorte').value || null,
    cortes: tablaLineas.recolectar().filter(c => c.alto > 0 && c.ancho > 0),
  };
}

// Qué falta para poder calcular ('' = está todo).
function faltaParaCalcular(datos){
  if (!datos.con_material) return 'El cliente trae su placa: sin su medida no se puede calcular.';
  if (!datos.material) return 'Elegí el material.';
  if (!datos.tipo_corte) return 'Elegí el tipo de corte.';
  if (!datos.cortes.length) return 'Cargá al menos un corte.';
  return '';
}

// ---------------------------------------------------------------- solapas y cálculo
/* Conecta el formulario con las solapas Cortes y Diagramas.
 *   nombreJpg       comienzo del nombre de los JPG que se descargan.
 *   plano           null, o {placas, alDia} del plano ya guardado.
 *   planoGuardado() trae el plano guardado (solo se usa si hay `plano`).
 *   datosPlano()    lo que determina el diagrama: si cambia, queda viejo.
 *   textoCalcular(hayPlano)  texto del botón Calcular.
 *   calcular(automatico)     hace el cálculo y devuelve el resultado, o lanza
 *                   un Error. Devuelve null si la página se va a recargar.
 *   automatico      true = calcular al abrir, sin cambiar de solapa.
 *   esperarCalculo  true = Diagramas se habilita con el primer cálculo.
 * Devuelve {irA}. */
function iniciarPedido(opts){
  const el = id => document.getElementById(id);
  const foto = () => JSON.stringify(opts.datosPlano());

  let placas = opts.plano ? opts.plano.placas : null;  // null = no hay plano
  let fotoPlano = opts.plano && opts.plano.alDia ? foto() : null;  // datos del plano que se ve
  let ocupado = false;
  let cargando = !!opts.plano;

  function irA(solapa){
    $(el(solapa === 'diagramas' ? 'solapaDiagramas' : 'solapaCortes')).tab('show');
  }

  // La barra de abajo ofrece el paso que corresponde a la solapa.
  function alCambiarSolapa(){
    const enDiagramas = el('solapaDiagramas').classList.contains('active');
    el('btnCalcular').hidden = el('calcularAyuda').hidden = enDiagramas;
    el('btnVolver').hidden = !enDiagramas;
    const crear = el('btnCrear');
    if (crear){
      crear.classList.toggle('btn-primary', enDiagramas);
      crear.classList.toggle('btn-outline-primary', !enDiagramas);
    }
  }

  function refrescar(){
    const datos = datosDeCorte();
    el('materialField').hidden = !datos.con_material;
    tablaLineas.mostrarMaterial(datos.con_material);

    const hayPlano = placas !== null;
    const viejo = hayPlano && foto() !== fotoPlano;
    const falta = ocupado ? '' : faltaParaCalcular(datos);
    el('btnCalcular').textContent = ocupado ? 'Calculando...' : opts.textoCalcular(hayPlano) + ' →';
    el('btnCalcular').disabled = ocupado || !!falta;
    el('calcularAyuda').textContent = falta;

    el('cortesCantidad').textContent = `(${datos.cortes.reduce((n, c) => n + c.cantidad, 0)})`;
    el('diagramasEstado').textContent = ocupado ? '(calculando…)'
      : viejo ? '⚠ Desactualizado'
      : hayPlano ? `(${placas} ${placas === 1 ? 'placa' : 'placas'})` : '';
    el('solapaDiagramas').classList.toggle('desactualizada', viejo && !ocupado);
    el('solapaDiagramas').disabled = !!opts.esperarCalculo && !hayPlano;

    el('planoDesactualizado').hidden = !viejo;
    el('planoVacio').hidden = (hayPlano && !cargando) || (!ocupado && !!el('planoNoCalculable'));
    el('planoVacio').textContent = cargando ? 'Cargando el diagrama…'
      : ocupado ? 'Calculando el diagrama…'
      : 'Todavía no hay diagrama. Volvé a Cortes y tocá "Calcular cortes".';
  }

  async function calcular(automatico){
    if (ocupado) return;
    const pedida = foto();
    ocupado = true;
    refrescar();
    mostrarMensaje('', '');

    let data;
    try{
      data = await opts.calcular(automatico);
    }catch(err){
      ocupado = false;
      refrescar();
      mostrarMensaje('err', err.message || 'No se pudieron calcular los cortes.');
      return;
    }
    if (!data) return;  // la página se está recargando

    ocupado = cargando = false;
    placas = data.num_placas;
    fotoPlano = pedida;
    mostrarMensajePlano('', '');
    renderPlano(opts.nombreJpg, data);
    document.querySelectorAll('.descarga-plano').forEach(a => {
      a.classList.remove('disabled');
      a.removeAttribute('aria-disabled');
      a.removeAttribute('tabindex');
    });
    ['planoGuardadoInfo', 'planoNoCalculable'].forEach(id => el(id)?.remove());
    refrescar();

    if (foto() !== pedida){
      mostrarMensaje('ok', 'El cálculo terminó, pero hiciste cambios mientras tanto. Volvé a calcular para incluirlos.');
    } else if (!automatico){
      irA('diagramas');
    }
  }

  // Muestra las placas del último cálculo sin tener que recalcular.
  async function mostrarGuardado(){
    try{
      const data = await opts.planoGuardado();
      if (!cargando) return;  // mientras tanto se recalculó: manda lo nuevo
      if (data.placas.length) renderPlano(opts.nombreJpg, data);
      else mostrarMensajePlano('ok', 'Este plano es anterior a que se guardaran los gráficos. Los archivos se pueden descargar; para ver el gráfico hay que volver a calcularlo.');
    }catch(err){
      if (!cargando) return;
      mostrarMensajePlano('err', 'No se pudo cargar el gráfico guardado. Recargá la página.');
    }
    cargando = false;
    refrescar();
  }

  // Agrupa los cambios seguidos (ej. al escribir) en un solo refresco.
  let pendiente = null;
  const programar = () => {
    clearTimeout(pendiente);
    pendiente = setTimeout(refrescar, 120);
  };
  document.addEventListener('input', programar);
  document.addEventListener('change', programar);
  // Agregar, quitar o importar piezas vuelve a dibujar la tabla.
  new MutationObserver(programar).observe(document.querySelector('#tablaLineas tbody'), {childList: true});

  el('btnCalcular').addEventListener('click', () => calcular(false));
  el('btnVolver').addEventListener('click', () => irA('cortes'));
  $('#solapas button').on('shown.bs.tab', () => {
    alCambiarSolapa();
    el('solapas').scrollIntoView({block: 'nearest'});
  });

  alCambiarSolapa();
  refrescar();
  if (opts.plano) mostrarGuardado();

  // Recién creado desde Nueva solicitud: se abre en Diagramas. Se quita de la
  // URL para que al recargar decida el servidor.
  if (location.hash === '#diagramas'){
    history.replaceState(null, '', location.pathname + location.search);
    if (opts.plano || opts.automatico) irA('diagramas');
  }
  if (opts.automatico) calcular(true);

  return {irA};
}

// ---------------------------------------------------------------- diagrama
// `base`: comienzo del nombre de los JPG que se descargan.
function renderPlano(base, data){
  const mm = n => Number(n).toLocaleString('es-AR');
  const corte = data.tipo_corte_nombre
    ? `<strong>${escaparHtml(data.tipo_corte_nombre)}</strong>: corte de ${mm(data.corte_mm)} mm, margen de ${mm(data.margen_mm)} mm<br>` : '';
  document.getElementById('planoResumen').innerHTML = `
    ${corte}<strong>${data.num_placas}</strong> placa(s) ·
    <strong>${data.total_piezas}</strong> piezas ·
    aprovechamiento <strong>${data.aprovechamiento}%</strong> ·
    <strong>${data.metros_recorrido ?? data.metros_corte} m</strong> de corte · ${data.metros_canto} m de canto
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
    pie.append(numero, ` · ${material}${placa.ancho} × ${placa.largo} mm · ${placa.piezas} piezas · ${placa.aprovechamiento}%`);
    const img = document.createElement('img');
    img.className = 'placa-ampliable';
    img.src = 'data:image/png;base64,' + placa.imagen_base64;
    img.title = 'Tocá para ampliar o descargar en JPG';
    img.alt = img.dataset.titulo = `${material}Placa ${i + 1} de ${data.num_placas} · ${placa.ancho} × ${placa.largo} mm`;
    img.dataset.archivo = `${base}-placa-${i + 1}${placa.material ? '-' + placa.material : ''}`;
    fig.append(pie, img);
    cont.appendChild(fig);
  });
}
