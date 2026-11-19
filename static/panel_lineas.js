/* Tabla de piezas del panel interno (Nueva solicitud y Detalle).
 *
 * - Pegar un listado: con el cursor en cualquier celda, Ctrl+V de varias
 *   filas copiadas de Excel/Sheets las carga a partir de esa fila. También
 *   se puede pegar texto libre (ej. lo que manda el cliente por WhatsApp:
 *   "2 laterales 700x550") en el cuadro "Pegar listado".
 * - Material por pieza: "Principal" = el material elegido para la solicitud;
 *   cualquier otro (ej. el fondo de 5.5 mm) se guarda en la pieza.
 */
(function(){
  'use strict';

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
    };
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
          inp.style.width = ancho; inp.disabled = bloqueada; inp.dataset.campo = campo;
          inp.addEventListener('input', () => { p[campo] = parseInt(inp.value || '0', 10) || 0; });
          return inp;
        };
        const check = (campo) => {
          const inp = document.createElement('input');
          inp.type = 'checkbox'; inp.checked = !!p[campo]; inp.disabled = bloqueada;
          inp.addEventListener('change', () => { p[campo] = inp.checked; });
          return inp;
        };

        celda(texto('descripcion'));
        celda(numero('cantidad', '60px'));
        celda(numero('alto', '75px'));
        celda(numero('ancho', '75px'));
        CAMPOS_CANTO.forEach(k => celda(check(k), 'text-center'));
        celda(check('rotar'), 'text-center');
        celda(selectMaterial(p), 'col-material');

        const borrar = document.createElement('button');
        borrar.type = 'button'; borrar.className = 'btn btn-sm btn-link text-danger p-0';
        borrar.title = 'Quitar pieza'; borrar.innerHTML = '&times;'; borrar.style.fontSize = '18px';
        borrar.disabled = bloqueada;
        borrar.addEventListener('click', () => { lineas.splice(i, 1); render(); });
        celda(borrar, 'text-center align-middle');

        tbody.appendChild(tr);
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

    render();

    return {
      agregar(p){ lineas.push(nuevaLinea(p)); render(); },
      agregarVarias(lista){ lista.forEach(p => lineas.push(nuevaLinea(p))); render(); },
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

  window.PanelLineas = {crear, parsearListado};
})();
