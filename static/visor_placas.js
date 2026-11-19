/* Visor de las vistas previas de placas (formulario público y panel).
 *
 * Cualquier <img class="placa-ampliable"> se abre a pantalla completa al
 * hacerle clic, con:
 *   - zoom: botones +/−, rueda del mouse, pellizco en el celular, doble clic;
 *   - arrastrar para moverse cuando está ampliada;
 *   - flechas ‹ › (o teclado ← →) para pasar entre las placas de la página;
 *   - "Descargar JPG": convierte la imagen a JPG (fondo blanco) y la baja.
 * Atributos opcionales en el <img>: data-titulo (texto arriba) y
 * data-archivo (nombre del .jpg, sin extensión).
 * Autocontenido (inyecta su propio CSS), sin dependencias.
 */
(function(){
  'use strict';

  const CSS = `
  .vp-overlay{position:fixed;inset:0;z-index:2000;background:rgba(17,17,17,.92);display:none;flex-direction:column;}
  .vp-overlay.abierto{display:flex;}
  .vp-barra{display:flex;align-items:center;gap:8px;padding:10px 12px;color:#fff;font-family:Montserrat,"Open Sans",sans-serif;flex-wrap:wrap;}
  .vp-titulo{flex:1;min-width:120px;font-size:14px;font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
  .vp-btn{border:1px solid rgba(255,255,255,.35);background:rgba(255,255,255,.08);color:#fff;border-radius:6px;
    min-width:40px;height:40px;padding:0 12px;font-size:16px;font-weight:700;cursor:pointer;font-family:inherit;}
  .vp-btn:hover{background:rgba(255,255,255,.2);}
  .vp-btn:disabled{opacity:.35;cursor:default;}
  .vp-btn.vp-descargar{background:#FBCB00;border-color:#FBCB00;color:#111;font-size:14px;}
  .vp-btn.vp-descargar:hover{background:#e6bd00;}
  .vp-zoom{min-width:52px;text-align:center;font-size:13px;color:#ddd;}
  .vp-lienzo{flex:1;position:relative;overflow:hidden;touch-action:none;cursor:grab;}
  .vp-lienzo.arrastrando{cursor:grabbing;}
  .vp-lienzo img{position:absolute;left:0;top:0;transform-origin:0 0;max-width:none;user-select:none;-webkit-user-drag:none;background:#fff;}
  .vp-nav{position:absolute;top:50%;transform:translateY(-50%);z-index:2;}
  .vp-nav.prev{left:10px;} .vp-nav.next{right:10px;}
  .vp-ayuda{color:#aaa;font-size:12px;text-align:center;padding:6px 10px 10px;font-family:"Open Sans",sans-serif;}
  `;

  let overlay, lienzo, img, tituloEl, zoomEl, btnPrev, btnNext;
  let lista = [], indice = 0;
  let escala = 1, escalaMin = 1, tx = 0, ty = 0;
  const punteros = new Map();
  let pinchInicial = null, arrastreInicial = null;

  function construir(){
    const style = document.createElement('style');
    style.textContent = CSS;
    document.head.appendChild(style);

    overlay = document.createElement('div');
    overlay.className = 'vp-overlay';
    overlay.innerHTML = `
      <div class="vp-barra">
        <div class="vp-titulo"></div>
        <button type="button" class="vp-btn" data-accion="menos" title="Alejar">−</button>
        <span class="vp-zoom">100%</span>
        <button type="button" class="vp-btn" data-accion="mas" title="Acercar">+</button>
        <button type="button" class="vp-btn" data-accion="ajustar" title="Ver completa">⤢</button>
        <button type="button" class="vp-btn vp-descargar" data-accion="descargar">⬇ Descargar JPG</button>
        <button type="button" class="vp-btn" data-accion="cerrar" title="Cerrar">✕</button>
      </div>
      <div class="vp-lienzo">
        <button type="button" class="vp-btn vp-nav prev" data-accion="prev" title="Placa anterior">‹</button>
        <img alt="">
        <button type="button" class="vp-btn vp-nav next" data-accion="next" title="Placa siguiente">›</button>
      </div>
      <div class="vp-ayuda">Rueda del mouse o pellizcá para hacer zoom · arrastrá para moverte · doble clic para acercar</div>`;
    document.body.appendChild(overlay);

    lienzo = overlay.querySelector('.vp-lienzo');
    img = lienzo.querySelector('img');
    tituloEl = overlay.querySelector('.vp-titulo');
    zoomEl = overlay.querySelector('.vp-zoom');
    btnPrev = overlay.querySelector('[data-accion="prev"]');
    btnNext = overlay.querySelector('[data-accion="next"]');

    overlay.addEventListener('click', (e) => {
      const accion = e.target.closest('[data-accion]')?.dataset.accion;
      if (accion === 'cerrar') cerrar();
      else if (accion === 'mas') zoomCentro(1.4);
      else if (accion === 'menos') zoomCentro(1 / 1.4);
      else if (accion === 'ajustar') ajustar();
      else if (accion === 'descargar') descargarJpg();
      else if (accion === 'prev') mostrar(indice - 1);
      else if (accion === 'next') mostrar(indice + 1);
    });

    lienzo.addEventListener('wheel', (e) => {
      e.preventDefault();
      zoomEn(e.deltaY < 0 ? 1.15 : 1 / 1.15, e.clientX, e.clientY);
    }, {passive: false});

    lienzo.addEventListener('dblclick', (e) => {
      if (e.target.closest('.vp-nav')) return;
      zoomEn(2, e.clientX, e.clientY);
    });

    lienzo.addEventListener('pointerdown', (e) => {
      if (e.target.closest('.vp-nav')) return;
      lienzo.setPointerCapture(e.pointerId);
      punteros.set(e.pointerId, {x: e.clientX, y: e.clientY});
      iniciarGesto();
    });
    lienzo.addEventListener('pointermove', (e) => {
      if (!punteros.has(e.pointerId)) return;
      punteros.set(e.pointerId, {x: e.clientX, y: e.clientY});
      const pts = Array.from(punteros.values());
      if (pts.length >= 2 && pinchInicial){
        const d = distancia(pts[0], pts[1]);
        const c = centro(pts[0], pts[1]);
        const nueva = limitar(pinchInicial.escala * d / pinchInicial.distancia);
        // Mantiene fijo el punto de la imagen que estaba bajo el centro del pellizco.
        const r = lienzo.getBoundingClientRect();
        tx = c.x - r.left - pinchInicial.px * nueva;
        ty = c.y - r.top - pinchInicial.py * nueva;
        escala = nueva;
        aplicar();
      } else if (pts.length === 1 && arrastreInicial){
        tx = arrastreInicial.tx + (pts[0].x - arrastreInicial.x);
        ty = arrastreInicial.ty + (pts[0].y - arrastreInicial.y);
        aplicar();
      }
    });
    const soltar = (e) => {
      punteros.delete(e.pointerId);
      iniciarGesto();
    };
    lienzo.addEventListener('pointerup', soltar);
    lienzo.addEventListener('pointercancel', soltar);

    document.addEventListener('keydown', (e) => {
      if (!overlay.classList.contains('abierto')) return;
      if (e.key === 'Escape') cerrar();
      else if (e.key === 'ArrowLeft') mostrar(indice - 1);
      else if (e.key === 'ArrowRight') mostrar(indice + 1);
      else if (e.key === '+' || e.key === '=') zoomCentro(1.4);
      else if (e.key === '-') zoomCentro(1 / 1.4);
    });
    window.addEventListener('resize', () => { if (overlay.classList.contains('abierto')) ajustar(); });
  }

  function iniciarGesto(){
    const pts = Array.from(punteros.values());
    lienzo.classList.toggle('arrastrando', pts.length > 0);
    pinchInicial = arrastreInicial = null;
    if (pts.length >= 2){
      const c = centro(pts[0], pts[1]);
      const r = lienzo.getBoundingClientRect();
      pinchInicial = {
        distancia: distancia(pts[0], pts[1]) || 1, escala,
        px: (c.x - r.left - tx) / escala, py: (c.y - r.top - ty) / escala,
      };
    } else if (pts.length === 1){
      arrastreInicial = {x: pts[0].x, y: pts[0].y, tx, ty};
    }
  }

  const distancia = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
  const centro = (a, b) => ({x: (a.x + b.x) / 2, y: (a.y + b.y) / 2});
  const limitar = (s) => Math.min(Math.max(s, escalaMin), escalaMin * 8);

  function aplicar(){
    const r = lienzo.getBoundingClientRect();
    const w = img.naturalWidth * escala, h = img.naturalHeight * escala;
    // Si la imagen entra en la pantalla, centrada; si no, sin dejar bordes vacíos.
    tx = w <= r.width ? (r.width - w) / 2 : Math.min(0, Math.max(r.width - w, tx));
    ty = h <= r.height ? (r.height - h) / 2 : Math.min(0, Math.max(r.height - h, ty));
    img.style.transform = `translate(${tx}px, ${ty}px) scale(${escala})`;
    zoomEl.textContent = Math.round(escala / escalaMin * 100) + '%';
  }

  function zoomEn(factor, cx, cy){
    const r = lienzo.getBoundingClientRect();
    const nueva = limitar(escala * factor);
    const px = (cx - r.left - tx) / escala, py = (cy - r.top - ty) / escala;
    escala = nueva;
    tx = cx - r.left - px * escala;
    ty = cy - r.top - py * escala;
    aplicar();
  }

  function zoomCentro(factor){
    const r = lienzo.getBoundingClientRect();
    zoomEn(factor, r.left + r.width / 2, r.top + r.height / 2);
  }

  function ajustar(){
    if (!img.naturalWidth) return;
    const r = lienzo.getBoundingClientRect();
    escalaMin = Math.min(r.width / img.naturalWidth, r.height / img.naturalHeight);
    escala = escalaMin;
    aplicar();
  }

  function mostrar(i){
    if (i < 0 || i >= lista.length) return;
    indice = i;
    const origen = lista[i];
    tituloEl.textContent = origen.dataset.titulo || origen.alt || `Placa ${i + 1}`;
    btnPrev.hidden = btnNext.hidden = lista.length < 2;
    btnPrev.disabled = i === 0;
    btnNext.disabled = i === lista.length - 1;
    img.onload = ajustar;
    img.src = origen.src;
    if (img.complete) ajustar();
  }

  function abrir(origen){
    if (!overlay) construir();
    lista = Array.from(document.querySelectorAll('img.placa-ampliable'));
    overlay.classList.add('abierto');
    document.body.style.overflow = 'hidden';
    mostrar(Math.max(0, lista.indexOf(origen)));
  }

  function cerrar(){
    overlay.classList.remove('abierto');
    document.body.style.overflow = '';
    punteros.clear();
  }

  function nombreArchivo(origen, i){
    const base = origen.dataset.archivo || origen.dataset.titulo || `placa-${i + 1}`;
    return base.normalize('NFD').replace(/[̀-ͯ]/g, '')
      .replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').toLowerCase() + '.jpg';
  }

  function descargarJpg(){
    const origen = lista[indice];
    const fuente = new Image();
    fuente.onload = () => {
      const canvas = document.createElement('canvas');
      canvas.width = fuente.naturalWidth;
      canvas.height = fuente.naturalHeight;
      const ctx = canvas.getContext('2d');
      ctx.fillStyle = '#ffffff'; // JPG no tiene transparencia
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(fuente, 0, 0);
      canvas.toBlob((blob) => {
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url; a.download = nombreArchivo(origen, indice);
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 2000);
      }, 'image/jpeg', 0.92);
    };
    fuente.src = origen.src;
  }

  document.addEventListener('click', (e) => {
    const origen = e.target.closest && e.target.closest('img.placa-ampliable');
    if (origen) abrir(origen);
  });

  window.VisorPlacas = {abrir, descargarJpg: (origen) => { lista = [origen]; indice = 0; descargarJpg(); }};
})();
