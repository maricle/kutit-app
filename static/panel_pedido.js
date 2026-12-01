/* Lo que comparten "Nueva solicitud" y el detalle de un pedido: material y
 * tipo de corte (templates/_barra_corte.html), carga de piezas, mensajes y
 * diagrama de cortes. Cada página define `tablaLineas` (PanelLineas.crear)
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

/* `alCambiar(datos)` se llama al inicio y cada vez que cambia algo del
 * formulario o de la tabla. Devuelve el texto del botón Calcular, o
 * {texto, ocupado: true} mientras se está calculando.
 * Devuelve la función para refrescar el botón a mano. */
function iniciarPedido({alCambiar, alCalcular}){
  const btn = document.getElementById('btnCalcular');
  const ayuda = document.getElementById('calcularAyuda');
  const conMaterial = document.getElementById('conMaterial');

  function refrescar(){
    document.getElementById('materialField').hidden = !conMaterial.checked;
    tablaLineas.mostrarMaterial(conMaterial.checked);
    const datos = datosDeCorte();
    const estado = alCambiar(datos);
    const ocupado = !!estado.ocupado;
    const falta = ocupado ? '' : faltaParaCalcular(datos);
    btn.textContent = ocupado ? estado.texto : estado;
    btn.disabled = ocupado || !!falta;
    ayuda.textContent = falta;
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

  btn.addEventListener('click', alCalcular);
  refrescar();
  return refrescar;
}

// ---------------------------------------------------------------- diagrama
let placaVisible = 0;

function mostrarPlaca(i){
  const placas = document.querySelectorAll('#planoPlacas .placa-diagrama');
  if (!placas.length) return;
  placaVisible = Math.max(0, Math.min(i, placas.length - 1));
  placas.forEach((el, j) => { el.hidden = j !== placaVisible; });
  document.getElementById('planoNav').hidden = placas.length < 2;
  document.getElementById('placaActual').textContent = `Placa ${placaVisible + 1} de ${placas.length}`;
  document.getElementById('placaAnterior').disabled = placaVisible === 0;
  document.getElementById('placaSiguiente').disabled = placaVisible === placas.length - 1;
}

// `base`: comienzo del nombre de los JPG que se descargan.
function renderPlano(base, data){
  const mm = n => Number(n).toLocaleString('es-AR');
  const corte = data.tipo_corte_nombre
    ? `<strong>${escaparHtml(data.tipo_corte_nombre)}</strong>: corte de ${mm(data.corte_mm)} mm, margen de ${mm(data.margen_mm)} mm<br>` : '';
  document.getElementById('planoResumen').innerHTML = `
    <p class="mb-1 mt-2">${corte}<strong>${data.num_placas}</strong> placa(s) ·
    <strong>${data.total_piezas}</strong> piezas ·
    aprovechamiento <strong>${data.aprovechamiento}%</strong> ·
    <strong>${data.metros_recorrido ?? data.metros_corte} m</strong> de corte · ${data.metros_canto} m de canto</p>
    ${(data.grupos || []).length > 1 ? `<ul class="mb-1 pl-3">${data.grupos.map(g =>
      `<li><strong>${escaparHtml(g.material || 'Material')}</strong>: ${g.num_placas} placa(s), ${g.total_piezas} piezas, ${g.aprovechamiento}% aprovechamiento</li>`).join('')}</ul>` : ''}
    ${(data.materiales_sin_medida || []).length ? `<div class="alert alert-warning py-2 mb-1">No se calcularon (sin medida de placa configurada): <strong>${data.materiales_sin_medida.map(escaparHtml).join(', ')}</strong>.</div>` : ''}
    <p class="text-muted mb-0">Tocá el diagrama para ampliarlo o descargarlo en JPG.</p>
  `;

  const cont = document.getElementById('planoPlacas');
  cont.innerHTML = '';
  data.placas.forEach((placa, i) => {
    const material = placa.material ? placa.material + ' · ' : '';
    const titulo = `${material}Placa ${i + 1} de ${data.num_placas} · ${placa.ancho} × ${placa.largo} mm`;
    const div = document.createElement('div');
    div.className = 'placa-diagrama';
    const pie = document.createElement('div');
    pie.className = 'text-muted mb-1';
    pie.textContent = `${material}${placa.ancho} × ${placa.largo} mm · ${placa.piezas} piezas · ${placa.aprovechamiento}% aprovechamiento`;
    const img = document.createElement('img');
    img.className = 'placa-ampliable';
    img.src = 'data:image/png;base64,' + placa.imagen_base64;
    img.alt = titulo;
    img.dataset.titulo = titulo;
    img.dataset.archivo = `${base}-placa-${i + 1}${placa.material ? '-' + placa.material : ''}`;
    div.append(pie, img);
    cont.appendChild(div);
  });
  mostrarPlaca(0);
}

document.getElementById('placaAnterior').addEventListener('click', () => mostrarPlaca(placaVisible - 1));
document.getElementById('placaSiguiente').addEventListener('click', () => mostrarPlaca(placaVisible + 1));
