/* Tabla de piezas del panel interno (Nueva solicitud y Detalle).
 *
 * - Pegar un listado: con el cursor en cualquier celda, Ctrl+V de varias
 *   filas copiadas de Excel/Sheets las carga a partir de esa fila. También
 *   se puede pegar texto libre (ej. lo que manda el cliente por WhatsApp:
 *   "2 laterales 700x550") en el cuadro "Pegar listado".
 * - Si no hay lugar para todas las columnas, los cantos, la rotación y el
 *   material van en una segunda fila que se abre con el botón de cada pieza.
 * - Material por pieza: "Principal" = el material elegido para la solicitud;
 *   cualquier otro (ej. el fondo de 5.5 mm) se guarda en la pieza.
 */
(function(){
  'use strict';

  // Ancho (px) que necesita la tabla con todas las columnas a la vista.
  const ANCHO_COMPLETA = 770;
  const CAMPOS_CANTO = ['canto_1', 'canto_2', 'canto_3', 'canto_4'];

  function nuevaLinea(p){
    p = p || {};
    return {
      descripcion: p.descripcion || '',
      cantidad: Number(p.cantidad) || 1,
      alto: Number(p.alto) || 0,
      ancho: Number(p.ancho) || 0,
      canto_1: !!p.canto_1, canto_2: !!p.canto_2, canto_3: !!p.canto_3, canto_4: !!p.canto_4,
      rotar: p.rotar === undefined ? true : !!p.rotar,
      material: p.material || null,
      material_id: p.material_id || null,
      material_manual_id: p.material_manual_id || null,
      // Contorno real si la pieza no es rectangular (DXF). alto/ancho son
      // entonces el rectángulo que ocupa y no se editan a mano.
      forma: p.forma || null,
    };
  }

  // ------------------------------------------------------------ formas
  const SVG_NS = 'http://www.w3.org/2000/svg';

  function metrosForma(f){
    return (Number(f.metros_exterior) || 0) + (Number(f.metros_calados) || 0);
  }

  function miniaturaForma(forma, alto, ancho){
    const W = 56, H = 34;
    const esc = Math.min(W / (alto || 1), H / (ancho || 1));
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('width', W); svg.setAttribute('height', H);
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    const path = document.createElementNS(SVG_NS, 'path');
    // Y del DXF va hacia arriba; en SVG hacia abajo.
    path.setAttribute('d', forma.contornos.map(c =>
      'M' + c.puntos.map(([x, y]) => `${(x * esc).toFixed(1)},${(H - y * esc).toFixed(1)}`).join('L') + 'Z').join(''));
    path.setAttribute('fill', '#cfe8fc'); path.setAttribute('fill-rule', 'evenodd');
    path.setAttribute('stroke', '#333'); path.setAttribute('stroke-width', '0.7');
    svg.appendChild(path);
    return svg;
  }

  async function importarDxf(input, tabla, mostrarMensaje){
    const archivo = input.files[0];
    if (!archivo) return;
    const btn = document.getElementById('btnImportarDxf');
    btn.disabled = true; btn.textContent = 'Leyendo DXF...';
    mostrarMensaje('', '');
    const formData = new FormData();
    formData.append('archivo', archivo);
    try{
      const res = await fetch('/dashboard/importar-dxf', {method: 'POST', body: formData});
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || 'No se pudo leer el DXF');
      tabla.agregarVarias(data.piezas, {reemplazarVacias: true});
      let texto = `Se importaron ${data.total_piezas} pieza(s) en ${data.piezas.length} línea(s) desde ${archivo.name}: ` +
        `${data.metros_total} m de recorrido de la router. Revisá las descripciones y guardá.`;
      if ((data.advertencias || []).length) texto += ' ⚠ ' + data.advertencias.join(' ⚠ ');
      mostrarMensaje('ok', texto);
    }catch(err){
      mostrarMensaje('err', err.message || 'No se pudo leer el DXF.');
    }finally{
      btn.disabled = false; btn.textContent = 'Importar DXF';
      input.value = '';
    }
  }

  // ------------------------------------------------------------ parseo
  // Números como los escribe la gente: "1830", "1.830" (miles), "5,5".
  function parseNumero(txt){
    if (txt == null) return NaN;
    let t = String(txt).trim().replace(/\s|mm$/gi, '');
    if (!t) return NaN;
    if (/^\d{1,3}(\.\d{3})+$/.test(t)) t = t.replace(/\./g, '');
    t = t.replace(',', '.');
    return /^-?\d+(\.\d+)?$/.test(t) ? Number(t) : NaN;
  }

  function parseBool(txt){
    const t = String(txt || '').trim().toLowerCase();
    return ['1', 'x', 'si', 'sí', 's', 'true', 'verdadero', '✓', '✔', 'v'].includes(t);
  }

  // Fila separada en celdas (Excel/Sheets: tabs; CSV con ';').
  // Columnas: Descripción, Cant., Largo, Ancho[, L1, L2, A1, A2]. Si la
  // primera celda es un número, se asume que no hay descripción.
  function lineaDesdeCeldas(celdas){
    celdas = celdas.map(c => c.trim());
    if (celdas.length && !isNaN(parseNumero(celdas[0])) && celdas.length <= 3) celdas.unshift('');
    const [descripcion, cant, largo, ancho, ...cantos] = celdas;
    const alto = parseNumero(largo), anch = parseNumero(ancho);
    if (!(alto > 0) || !(anch > 0)) return null; // encabezado o fila vacía
    const p = nuevaLinea({
      descripcion,
      cantidad: Math.max(1, Math.round(parseNumero(cant)) || 1),
      alto: Math.round(alto), ancho: Math.round(anch),
    });
    CAMPOS_CANTO.forEach((k, i) => { if (cantos[i] !== undefined) p[k] = parseBool(cantos[i]); });
    return p;
  }

  // Texto libre: "2 laterales 700x550", "Estante 800 x 500 x3", "Fondo 700 800".
  function lineaDesdeTexto(linea){
    let resto = linea.trim();
    if (!resto) return null;
    let alto, ancho, cantidad = null;

    const dims = resto.match(/(\d[\d.,]*)\s*(?:mm)?\s*[x×X*]\s*(\d[\d.,]*)/);
    if (dims){
      alto = parseNumero(dims[1]); ancho = parseNumero(dims[2]);
      resto = (resto.slice(0, dims.index) + ' ' + resto.slice(dims.index + dims[0].length));
      const cant = resto.match(/(?:^|\s)(?:x\s*)?(\d+)\s*(?:u|un|uni|unid|unidades|pzas?|piezas?)?(?=\s|$)/i);
      if (cant){ cantidad = Number(cant[1]); resto = resto.replace(cant[0], ' '); }
    } else {
      const nums = resto.match(/\d[\d.,]*/g) || [];
      if (nums.length < 2) return null;
      const valores = nums.map(parseNumero);
      if (valores.length >= 3){
        // "2 700 550" o "700 550 2": la cantidad es el número chico de una punta.
        const [a, b, c] = valores.slice(-3);
        if (c < a && c < 100 && Number.isInteger(c)) [alto, ancho, cantidad] = [a, b, c];
        else [cantidad, alto, ancho] = [a, b, c];
      }
      else { [alto, ancho] = valores; }
      nums.forEach(n => { resto = resto.replace(n, ' '); });
    }
    if (!(alto > 0) || !(ancho > 0)) return null;
    const descripcion = resto.replace(/\s+/g, ' ').replace(/^[\s\-:–·,]+|[\s\-:–·,]+$/g, '').replace(/^de\s+/i, '');
    return nuevaLinea({descripcion, cantidad: cantidad || 1, alto: Math.round(alto), ancho: Math.round(ancho)});
  }

  function parsearListado(texto){
    const filas = String(texto || '').replace(/\r/g, '').split('\n').filter(f => f.trim() !== '');
    const piezas = [];
    filas.forEach(f => {
      let p = null;
      if (f.includes('\t')) p = lineaDesdeCeldas(f.split('\t'));
      else if (f.includes(';')) p = lineaDesdeCeldas(f.split(';'));
      else p = lineaDesdeTexto(f);
      if (p) piezas.push(p);
    });
    return piezas;
  }

  // ------------------------------------------------------------ materiales
  function claveMaterial(m){
    if (!m) return '';
    if (m.material_id || m.id) return 'o:' + (m.material_id || m.id);
    if (m.material_manual_id || m.manual_id) return 'm:' + (m.material_manual_id || m.manual_id);
    if (m.material || m.nombre) return 'n:' + (m.material || m.nombre);
    return '';
  }

  // ------------------------------------------------------------ tabla
  function crear(opts){
    const tbody = opts.tbody;
    const tabla = tbody.closest('table');
    const opciones = opts.opciones || [];
    const bloqueada = !!opts.bloqueada;
    let compacta = false;
    const abiertas = new WeakSet();  // piezas con sus opciones desplegadas
    const lineas = (opts.lineas || []).map(nuevaLinea);
    const porClave = {};
    opciones.forEach(o => { porClave[claveMaterial(o)] = o; });

    function selectMaterial(p){
      const sel = document.createElement('select');
      sel.className = 'form-control form-control-sm l-material';
      sel.disabled = bloqueada;
      const principal = document.createElement('option');
      principal.value = ''; principal.textContent = 'Principal';
      sel.appendChild(principal);
      const grupos = {};
      opciones.forEach(o => {
        const g = o.grupo || '';
        if (!grupos[g]){
          grupos[g] = document.createElement('optgroup');
          grupos[g].label = g;
          sel.appendChild(grupos[g]);
        }
        const opt = document.createElement('option');
        opt.value = claveMaterial(o); opt.textContent = o.nombre;
        grupos[g].appendChild(opt);
      });
      const actual = claveMaterial(p);
      if (actual && !porClave[actual]){
        // Material que ya no está en la lista (deshabilitado/borrado): se conserva.
        const opt = document.createElement('option');
        opt.value = actual; opt.textContent = (p.material || 'Material') + ' (no disponible)';
        sel.appendChild(opt);
      }
      sel.value = actual;
      sel.addEventListener('change', () => {
        const o = porClave[sel.value];
        if (!sel.value){ p.material = p.material_id = p.material_manual_id = null; }
        else if (o){ p.material = o.nombre; p.material_id = o.id || null; p.material_manual_id = o.manual_id || null; }
      });
      return sel;
    }

    // Modo compacto: botón con el resumen de las opciones de la pieza y la
    // fila que despliega. `check` y `selectMaterial` son los mismos
    // controles que en la tabla completa.
    function opcionesCompactas(p, i, check){
      const NOMBRES = {canto_1: 'L1', canto_2: 'L2', canto_3: 'A1', canto_4: 'A2'};
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn btn-outline-secondary btn-sm l-opciones-btn';

      const fila = document.createElement('tr');
      fila.className = 'l-opciones';
      fila.dataset.indice = i;
      const td = document.createElement('td');
      td.colSpan = 6;
      const caja = document.createElement('div');
      caja.className = 'l-opciones-caja';
      const conEtiqueta = (texto, control, clase) => {
        const label = document.createElement('label');
        if (clase) label.className = clase;
        const span = document.createElement('span');
        span.textContent = texto;
        label.append(control, span);
        caja.appendChild(label);
      };
      if (p.forma){
        const aviso = document.createElement('span');
        aviso.className = 'text-muted';
        aviso.textContent = 'Las piezas con forma no llevan canto.';
        caja.appendChild(aviso);
      } else {
        CAMPOS_CANTO.forEach(k => conEtiqueta('Canto ' + NOMBRES[k], check(k)));
      }
      conEtiqueta('Se puede rotar', check('rotar'));
      conEtiqueta('Material', selectMaterial(p), 'col-material l-opciones-material');
      td.appendChild(caja);
      fila.appendChild(td);

      const actualizar = () => {
        const abierta = abiertas.has(p);
        fila.hidden = !abierta;
        btn.setAttribute('aria-expanded', String(abierta));
        btn.textContent = '';
        const cantos = CAMPOS_CANTO.filter(k => p[k]).map(k => NOMBRES[k]).join(' ');
        const partes = [cantos || 'Sin canto'];
        if (!p.rotar) partes.push('no rotar');
        btn.append(partes.join(' · '));
        if (p.material){
          const mat = document.createElement('span');
          mat.className = 'col-material';
          mat.textContent = ' · ' + p.material;
          btn.appendChild(mat);
        }
        btn.append(abierta ? ' ▴' : ' ▾');
      };
      btn.addEventListener('click', () => {
        if (abiertas.has(p)) abiertas.delete(p); else abiertas.add(p);
        actualizar();
      });
      // Los controles ya actualizaron la pieza: solo falta el resumen.
      caja.addEventListener('change', actualizar);
      actualizar();
      return {btn, fila};
    }

    function render(){
      tbody.innerHTML = '';
      lineas.forEach((p, i) => {
        const tr = document.createElement('tr');
        tr.setAttribute('data-linea', '');
        tr.dataset.indice = i;

        const celda = (el, clase) => { const td = document.createElement('td'); if (clase) td.className = clase; td.appendChild(el); tr.appendChild(td); };
        const texto = (campo) => {
          const inp = document.createElement('input');
          inp.type = 'text'; inp.className = 'form-control form-control-sm'; inp.value = p[campo] || '';
          inp.disabled = bloqueada; inp.dataset.campo = campo;
          inp.addEventListener('input', () => { p[campo] = inp.value; });
          return inp;
        };
        const numero = (campo, ancho) => {
          const inp = document.createElement('input');
          inp.type = 'number'; inp.className = 'form-control form-control-sm'; inp.value = p[campo];
          inp.style.width = ancho; inp.disabled = bloqueada || (!!p.forma && (campo === 'alto' || campo === 'ancho'));
          inp.dataset.campo = campo;
          inp.addEventListener('input', () => { p[campo] = parseInt(inp.value || '0', 10) || 0; });
          return inp;
        };
        const check = (campo) => {
          const inp = document.createElement('input');
          inp.type = 'checkbox'; inp.checked = !!p[campo];
          inp.disabled = bloqueada || (!!p.forma && CAMPOS_CANTO.includes(campo));
          inp.addEventListener('change', () => { p[campo] = inp.checked; });
          return inp;
        };

        const desc = texto('descripcion');
        if (p.forma){
          const td = document.createElement('td');
          td.appendChild(desc);
          const info = document.createElement('div');
          info.className = 'forma-info';
          info.title = `${p.forma.archivo || 'DXF'} — contorno ${p.forma.metros_exterior} m` +
            (p.forma.calados ? `, ${p.forma.calados} calado(s) ${p.forma.metros_calados} m` : '');
          info.appendChild(miniaturaForma(p.forma, p.alto, p.ancho));
          const txt = document.createElement('span');
          txt.textContent = `${metrosForma(p.forma).toFixed(2)} m c/u` + (p.forma.calados ? ` · ${p.forma.calados} calado(s)` : '');
          info.appendChild(txt);
          if (!bloqueada){
            const quitar = document.createElement('button');
            quitar.type = 'button'; quitar.className = 'btn btn-link btn-sm forma-quitar';
            quitar.textContent = 'quitar forma';
            quitar.title = 'Tratarla como un rectángulo de ' + p.alto + ' x ' + p.ancho;
            quitar.addEventListener('click', () => { p.forma = null; render(); });
            info.appendChild(quitar);
          }
          td.appendChild(info);
          tr.appendChild(td);
        } else {
          celda(desc);
        }
        celda(numero('cantidad', '60px'));
        celda(numero('alto', '75px'));
        celda(numero('ancho', '75px'));
        let filaOpciones = null;
        if (compacta){
          const opciones = opcionesCompactas(p, i, check);
          celda(opciones.btn);
          filaOpciones = opciones.fila;
        } else {
          CAMPOS_CANTO.forEach(k => celda(check(k), 'text-center'));
          celda(check('rotar'), 'text-center');
          celda(selectMaterial(p), 'col-material');
        }

        const borrar = document.createElement('button');
        borrar.type = 'button'; borrar.className = 'btn btn-sm btn-link text-danger p-0';
        borrar.title = 'Quitar pieza'; borrar.innerHTML = '&times;'; borrar.style.fontSize = '18px';
        borrar.disabled = bloqueada;
        borrar.addEventListener('click', () => { lineas.splice(i, 1); render(); });
        celda(borrar, 'text-center align-middle');

        tbody.appendChild(tr);
        if (filaOpciones) tbody.appendChild(filaOpciones);
      });
    }

    // Pegado de varias filas (Excel/Sheets) desde una celda de la tabla:
    // reemplaza desde la fila donde está el cursor hacia abajo.
    tbody.addEventListener('paste', (e) => {
      if (bloqueada) return;
      const texto = (e.clipboardData || window.clipboardData).getData('text');
      if (!texto || (!texto.includes('\t') && !texto.trim().includes('\n'))) return;
      const piezas = parsearListado(texto);
      if (!piezas.length) return;
      e.preventDefault();
      const fila = e.target.closest('tr');
      const desde = fila ? Number(fila.dataset.indice) : lineas.length;
      piezas.forEach((p, j) => {
        const previa = lineas[desde + j];
        // Conserva el material elegido en la fila que se pisa.
        if (previa) lineas[desde + j] = {...p, material: previa.material, material_id: previa.material_id, material_manual_id: previa.material_manual_id};
        else lineas.push(p);
      });
      render();
      if (opts.onPegado) opts.onPegado(piezas.length);
    });

    // Modo compacto según el ancho disponible (no el de la pantalla: depende
    // también de la barra lateral). Con ancho 0 la solapa está oculta y no se
    // sabe. El segundo límite evita que alterne sin parar cuando el cambio
    // hace aparecer o desaparecer la barra de desplazamiento.
    const caja = tabla.parentElement;
    function ajustarModo(){
      const ancho = caja.clientWidth;
      const nueva = ancho ? ancho < (compacta ? ANCHO_COMPLETA + 40 : ANCHO_COMPLETA) : compacta;
      if (nueva === compacta) return false;
      compacta = nueva;
      tabla.classList.toggle('compacta', compacta);
      return true;
    }
    ajustarModo();
    render();
    new ResizeObserver(() => { if (ajustarModo()) render(); }).observe(caja);

    return {
      agregar(p){ lineas.push(nuevaLinea(p)); render(); },
      agregarVarias(lista, opciones){
        if (opciones && opciones.reemplazarVacias && lineas.every(l => !l.descripcion && !l.alto && !l.ancho)) lineas.length = 0;
        lista.forEach(p => lineas.push(nuevaLinea(p))); render();
      },
      pegarTexto(texto){
        const piezas = parsearListado(texto);
        // Si la tabla sólo tiene filas vacías, se reemplazan.
        const vacias = lineas.every(l => !l.descripcion && !l.alto && !l.ancho);
        if (vacias) lineas.length = 0;
        piezas.forEach(p => lineas.push(p));
        render();
        return piezas.length;
      },
      recolectar(){ return lineas.map(l => ({...l})); },
      mostrarMaterial(visible){ if (tabla) tabla.classList.toggle('sin-material', !visible); },
    };
  }

  window.PanelLineas = {crear, parsearListado, importarDxf};
})();
