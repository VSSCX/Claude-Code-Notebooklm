/* Cubicador VeV (venta en verde): pedidos de una o pocas unidades de muchos productos distintos.
   Cada producto va junto, en un bloque, y los bloques se acomodan unos al lado de otros para no gastar camión en huecos.
   Tiene su propia carga, aparte del cubicador libre. Parte de la interfaz de Trazabilidad Order Desk. */

UI.vev = {lineas: [], vista: 'rampla', doc: null, cargado: false, cargando: false, calculando: false, error: '', cam: 0, sucio: false,
          pegar: false, texto: '', q: '', qty: '1', lectura: null};
let _vevTimer = 0, _vevGen = 0;

const vevUnidades = () => UI.vev.lineas.reduce((a, l) => a + (+l.qty || 0), 0);

/* ---- Carga y cálculo ---- */
async function vevCargar(){
  const v = UI.vev; if (v.cargado || v.cargando) return;
  v.cargando = true;
  try {
    const d = await api('GET', '/cubicaje-vev');
    v.doc = d.camiones && d.camiones.length ? d : null;
    v.lineas = (d.lineas || []).map(l => ({sku: String(l.sku), qty: +l.qty || 0}));
    v.vista = d.vista === 'camion50' ? 'camion50' : 'rampla';
  } catch(e){ v.error = e.message; }
  v.cargado = true; v.cargando = false; render();
}
/* Cubica la carga. Con ajustes a mano en el 3D no se pisa sin avisar: queda pendiente hasta que el analista lo confirme. */
function vevPedirCalculo(forzar){
  const v = UI.vev;
  clearTimeout(_vevTimer);
  if (!v.lineas.some(l => l.qty > 0)){ v.doc = null; v.sucio = false; v.error = ''; return render(); }
  if (forzar !== true && v.doc && v.doc.ajustado){ v.sucio = true; return render(); }
  v.sucio = true;
  _vevTimer = setTimeout(vevCalcular, forzar === true ? 0 : 700);
  render();
}
async function vevCalcular(){
  const v = UI.vev, gen = ++_vevGen;
  v.calculando = true; render();
  try {
    const d = await api('POST', '/cubicaje-vev', {lineas: v.lineas.filter(l => l.qty > 0), vista: v.vista});
    if (gen === _vevGen){ v.doc = d; v.error = ''; v.sucio = false; v.cam = 0; }
  } catch(e){ if (gen === _vevGen) v.error = e.message; }
  if (gen === _vevGen) v.calculando = false;
  render();
}
async function vevImportar(archivo){
  const v = UI.vev; if (!archivo) return;
  const fd = new FormData(); fd.append('file', archivo);
  v.calculando = true; v.error = ''; render();
  try {
    const r = await fetch('/api/cubicaje-vev/importar?vista=' + v.vista, {method: 'POST', body: fd, headers: cab()});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'No se pudo leer el archivo.');
    ++_vevGen; v.doc = d; v.lineas = (d.lineas || []).map(l => ({sku: String(l.sku), qty: +l.qty || 0})); v.sucio = false; v.cam = 0; v.lectura = d.lectura || null;
    toast(`Cargados ${fmt(v.lineas.length)} productos · ${fmt(vevUnidades())} unidades`);
  } catch(e){ v.error = e.message === 'Failed to fetch' ? 'Sin conexión con el servidor. Revisa que run.bat siga abierto.' : e.message; }
  v.calculando = false; render();
}

/* ---- Editar la lista ---- */
function vevPegar(texto){
  const v = UI.vev, nuevas = new Map();
  for (const linea of String(texto || '').split(/\r?\n/)){
    const p = linea.split(/\t|;|,|\s{2,}/).map(x => x.trim()).filter(Boolean);
    if (!p.length) continue;
    const q = p.length > 1 ? parseFloat(String(p[1]).replace(',', '.')) : 1;
    if (!/^[A-Za-z0-9._-]+$/.test(p[0]) || (p.length > 1 && !(q >= 0))) continue;          // encabezados u otras líneas no son productos
    nuevas.set(p[0], (nuevas.get(p[0]) || 0) + (p.length > 1 ? q : 1));
  }
  if (!nuevas.size) return toast('No encontré productos en lo pegado. Cada línea lleva el SKU y las unidades.');
  v.lineas = [...nuevas].map(([sku, qty]) => ({sku, qty}));
  v.pegar = false; v.texto = '';
  toast(`${fmt(v.lineas.length)} productos · ${fmt(vevUnidades())} unidades`);
  vevPedirCalculo();
}
async function vevAgregar(){
  const v = UI.vev, t = v.q.trim(); if (!t) return;
  let sku = t;
  try {
    const r = await api('GET', '/medidas/sugerir?q=' + encodeURIComponent(t));
    const s = r.sugerencias || [], exacto = s.find(x => String(x.sku).toLowerCase() === t.toLowerCase());
    if (exacto) sku = exacto.sku;
    else if (s.length === 1) sku = s[0].sku;
    else if (s.length > 1) return toast(`Hay ${s.length} productos que se parecen a «${t}»: escribe el SKU completo.`);
    else return toast(`No encuentro «${t}» en la Base de Medidas.`);
  } catch(e){ return toast(e.message); }
  const qty = Math.max(parseFloat(String(v.qty).replace(',', '.')) || 1, 1), f = v.lineas.find(l => l.sku === sku);
  if (f) f.qty += qty; else v.lineas.push({sku, qty});
  v.q = ''; v.qty = '1';
  vevPedirCalculo(); setTimeout(() => { const i = document.querySelector('[data-vev-q]'); if (i) i.focus(); }, 0);
}

/* ---- Vista ---- */
function vistaVev(){
  const v = UI.vev;
  if (!v.cargado){ setTimeout(vevCargar, 0); return `<div class="vev"><div class="panel"><div class="panel-b stack"><span class="skel" style="width:40%"></span><span class="skel"></span><span class="skel" style="width:70%"></span></div></div></div>`; }
  const d = v.doc, det = (d && d.detalle_lineas) || {}, desc = new Set((d && d.desconocidos) || []);
  const vacia = !v.lineas.length;
  return `<div class="vev" data-k="vev">
    <div class="vev-cab"><div><h1>Cubicador VeV</h1>
      <p class="small muted">Venta en verde: muchos productos distintos con pocas unidades. Cada producto va junto, en un bloque, y los bloques se acomodan para ocupar el menor largo posible.</p></div></div>
    <div class="mesa">
      <section class="panel mesa-carga" aria-label="Carga">
        <div class="panel-h"><h2>Carga</h2><span class="small muted num">${fmt(vevUnidades())} un. · ${fmt(v.lineas.length)} productos</span><span class="spacer"></span>
          <label class="btn quiet sm" title="Excel con SKU y Unidades">${ICON.file} Subir Excel<input type="file" accept=".xlsx,.xls,.csv" data-vev-archivo hidden></label>
          <a class="btn quiet sm" href="/api/cubicaje-libre/plantilla" title="Plantilla de Excel">Plantilla</a>
          <button type="button" class="btn quiet sm" data-vev="pegar-abrir" aria-pressed="${v.pegar}">Pegar</button>
          <button type="button" class="btn quiet sm" data-vev="vaciar" ${vacia ? 'disabled' : ''}>Vaciar</button></div>
        <div class="panel-b">
          ${v.pegar ? `<div class="vev-pegar"><textarea data-vev-texto rows="6" placeholder="SKU\tUnidades&#10;240099562\t1&#10;900277020\t2" aria-label="Pega aquí SKU y unidades desde Excel">${esc(v.texto)}</textarea>
            <div class="row"><button type="button" class="btn primary sm" data-vev="pegar-aplicar">Usar esta lista</button><button type="button" class="btn quiet sm" data-vev="pegar-abrir">Cancelar</button>
            <span class="small muted">Reemplaza la carga. Una línea por producto: SKU y unidades.</span></div></div>` : ''}
          <div class="vev-agregar"><input type="search" data-vev-q value="${esc(v.q)}" placeholder="Agregar producto: SKU o descripción y Enter" autocomplete="off" aria-label="Agregar producto">
            <input type="number" min="1" data-vev-qty value="${esc(v.qty)}" aria-label="Unidades"><button type="button" class="btn sm" data-vev="agregar">${ICON.plus}</button></div>
          ${vacia ? `<div class="empty"><h3>Todavía no hay productos</h3><p>Sube el Excel con SKU y unidades, pégalo desde Excel o agrégalos uno a uno.</p></div>`
            : `<ul class="vev-lista">${v.lineas.map((l, i) => `<li class="${desc.has(l.sku) ? 'sin' : ''}" data-k="vl-${esc(l.sku)}"><span class="code">${esc(l.sku)}</span>
              <span class="nom" title="${esc((det[l.sku] || {}).descripcion || '')}">${desc.has(l.sku) ? '<span class="tag warn">sin medidas</span>' : det[l.sku] ? esc(String(det[l.sku].descripcion || '').replace(l.sku, '').trim()) : d && d.camiones ? '<span class="tag">kit</span>' : ''}</span>
              <input class="qty" type="number" min="0" value="${l.qty}" data-vev-cant="${i}" aria-label="Unidades de ${esc(l.sku)}">
              <button type="button" class="btn quiet sm icon" data-vev-quitar="${i}" aria-label="Quitar ${esc(l.sku)}" title="Quitar">${ICON.x}</button></li>`).join('')}</ul>`}
        </div>
      </section>
      <div class="mesa-vista">${vevResultado()}</div>
    </div></div>`;
}

function vevResultado(){
  const v = UI.vev, d = v.doc;
  const opciones = `<div class="row" style="gap:12px;align-items:center;margin-bottom:12px">
      <div class="seg" role="group" aria-label="Camión">${[['rampla', 'Rampla 53'], ['camion50', 'Camión 50']].map(([k, t]) =>
        `<button type="button" data-vev-vista="${k}" aria-pressed="${v.vista === k}">${t}</button>`).join('')}</div>
      <span class="spacer"></span>
      ${d && d.camiones && d.camiones.length ? `<button type="button" class="btn sm" data-vev="pdf-todos" title="Un PDF por camión, cada uno con sus dos vistas">${ICON.file} PDF por camión</button>
        <button type="button" class="btn sm" data-vev="pdf-actual" title="PDF del camión que estás viendo">PDF este camión</button>
        <a class="btn sm" href="/api/cubicaje-vev/excel" title="Resumen en Excel">Excel</a>` : ''}</div>`;
  if (v.error) return opciones + `<div class="aviso error" role="alert"><div class="aviso-cuerpo">${esc(v.error)}</div></div>`;
  if (!v.lineas.some(l => l.qty > 0)) return opciones + `<div class="panel empty"><h3>Arma la carga para cubicar</h3><p>El camión se arma solo cada vez que cambias la carga.</p></div>`;
  if (!d) return opciones + `<div class="panel"><div class="panel-b">${etqCargando ? etqCargando('Armando el camión…') : 'Armando el camión…'}</div></div>`;
  const cams = d.camiones || [], det = d.carga_por_camion || [];
  const ocupPorCam = {};
  for (const f of d.filas || []) ocupPorCam[f.camion] = f.ocup_acum;                      // la última fila de cada camión trae lo acumulado
  const kilos = det.reduce((a, c) => a + (+c.kilos || 0), 0), ocup = Math.max(0, ...Object.values(ocupPorCam));
  const msgs = (d.avisos || []).filter(a => !/^Ajustado a mano/.test(a));
  const total = vevUnidades();
  return opciones + `
    ${v.sucio && !v.calculando && d.ajustado ? `<div class="aviso warn" role="status"><div class="aviso-cuerpo">Cambiaste la carga después de ajustar el 3D. El camión sigue como lo dejaste hasta que vuelvas a la sugerencia.</div></div>` : ''}
    <div class="vev-resumen" aria-busy="${v.calculando}">
      <div><b class="num">${fmt(cams.length)}</b><span>${cams.length === 1 ? 'camión' : 'camiones'}</span></div>
      <div><b class="num">${fmt(d.unidades)}</b><span>unidades${(d.faltantes || []).length ? ` de ${fmt(total)}` : ''}</span></div>
      <div><b class="num">${fmt(v.lineas.length)}</b><span>productos</span></div>
      <div><b class="num">${pctCub(ocup)}</b><span>ocupación${cams.length > 1 ? ' máx.' : ''}</span></div>
      <div><b class="num">${fmt(kilos)}</b><span>kg</span></div>
      ${v.calculando ? '<i class="calc-bar"></i>' : ''}</div>
    ${cams.length > 1 ? `<div class="vev-cams" role="group" aria-label="Camiones">${cams.map((c, i) => `<button type="button" class="chip-cam" data-vev-cam="${i}" aria-pressed="${i === v.cam}">${esc(c.tipo)} n.º ${c.numero}</button>`).join('')}</div>` : ''}
    ${msgs.length ? `<ul class="msgs">${msgs.map(x => `<li><span class="tag warn">Aviso</span> ${esc(x)}</li>`).join('')}</ul>` : ''}
    ${typeof alertaFaltantes === 'function' ? alertaFaltantes(d.faltantes, '/api/cubicaje-vev/faltantes.xlsx', total) : ''}
    ${avisoAjustado(d, 'vevVolver', v.sucio ? 'Cambiaste la carga después de ajustar: el 3D sigue como lo dejaste hasta que vuelvas a la sugerencia.' : '')}
    <div class="visor-caja" aria-busy="${v.calculando}">
      <iframe data-k="visor-vev" data-visor="vev" src="${esc(d.visor_vivo || '')}#solo3d" title="Visor 3D del cubicador VeV"></iframe>
      ${herramientasVisor(d.visor_json)}
      ${v.calculando ? '<i class="calc-bar"></i><span class="calc-tag">Calculando…</span>' : ''}
    </div>
    ${vevOrden(d)}
    ${detalleCarga(d, v.cam, false)}`;
}

/* La indicación para quien carga: los bloques de producto en el orden en que se cargan, y dónde queda cada uno (del fondo a la puerta) */
const vevMetros = cm => (cm / 100).toFixed(1).replace('.', ',');
function vevOrden(d){
  const filas = d.orden_carga || [];
  if (!filas.length) return '';
  const camiones = d.camiones || [], por = new Map();
  for (const f of filas) (por.get(f.camion) || por.set(f.camion, []).get(f.camion)).push(f);
  return `<section class="vev-orden" aria-label="Orden de carga">
    <div class="carga-det-h"><h3>Orden de carga</h3><span class="small muted">Se carga en este orden: la A va al fondo (junto a la cabina) y la última letra queda junto a la puerta. Cada producto va junto; puede quedar al lado o encima de los que ya están, nunca debajo.</span></div>
    ${[...por].map(([cam, fs]) => { const c = camiones.find(x => x.numero === cam) || {};
      return `<div class="tabla-larga"><h4 class="vev-cam">${esc(c.tipo || 'Camión')} · n.º ${cam}</h4><div class="scroll"><table class="tbl vev-tbl"><thead><tr><th>Carga</th><th>SKU</th><th>Producto</th><th class="n">Unidades</th><th>Posición</th></tr></thead><tbody>
      ${fs.map(f => `<tr><td><i class="sw" style="background:${esc(f.color || '#888')};color:${typeof tintaSobre === 'function' ? tintaSobre(f.color || '#888888') : '#000'}">${esc(f.letra)}</i> <span class="num small muted">${f.orden}.º</span></td>
        <td class="code">${esc(f.sku)}</td><td>${esc(String(f.descripcion || '').replace(f.sku, '').trim())}</td><td class="n num">${fmt(f.unidades)}</td>
        <td class="num">${vevMetros(f.desde)} a ${vevMetros(f.hasta)} m del fondo</td></tr>`).join('')}</tbody></table></div></div>`; }).join('')}
  </section>`;
}

/* ---- Eventos ---- */
document.addEventListener('click', async ev => {
  if (UI.view !== 'vev') return;
  const t = ev.target.closest && ev.target.closest('[data-vev], [data-vev-vista], [data-vev-cam], [data-vev-quitar]'); if (!t) return;
  const v = UI.vev, a = t.dataset.vev;
  if (t.dataset.vevVista){
    if (v.vista === t.dataset.vevVista) return;
    if (v.doc && v.doc.ajustado){
      const r = await preguntar({titulo: 'Cambiar de camión', ok: 'Cubicar de nuevo', peligro: true,
        texto: 'Esta carga tiene ajustes hechos a mano en el 3D. Para verla en otro tipo de camión hay que armarla de nuevo y se pierden.'});
      if (!r) return;
    }
    v.vista = t.dataset.vevVista; vevPedirCalculo(true); return;
  }
  if (t.dataset.vevCam !== undefined){ v.cam = +t.dataset.vevCam; Visor.camion(v.cam); render(); return; }
  if (t.dataset.vevQuitar !== undefined){ v.lineas.splice(+t.dataset.vevQuitar, 1); vevPedirCalculo(); return; }
  if (a === 'agregar') vevAgregar();
  else if (a === 'pegar-abrir'){ v.pegar = !v.pegar; render(); if (v.pegar) setTimeout(() => { const x = document.querySelector('[data-vev-texto]'); if (x) x.focus(); }, 0); }
  else if (a === 'pegar-aplicar'){ const x = document.querySelector('[data-vev-texto]'); vevPegar(x ? x.value : v.texto); }
  else if (a === 'vaciar'){
    const previo = v.lineas; v.lineas = []; vevPedirCalculo();
    toast('Carga vaciada', {texto: 'Deshacer', fn: () => { v.lineas = previo; vevPedirCalculo(); }});
  }
  else if (a === 'pdf-todos'){
    const n = ((v.doc || {}).camiones || []).length;
    if (n > 1) toast(`Se descargarán ${n} PDF, uno por camión. Si el navegador pregunta, permite las descargas múltiples.`);
    Visor.pdf(false);
  }
  else if (a === 'pdf-actual') Visor.pdf(true);
});
document.addEventListener('input', ev => {
  const i = ev.target; if (UI.view !== 'vev' || !i.dataset) return;
  if (i.dataset.vevCant !== undefined){
    const l = UI.vev.lineas[+i.dataset.vevCant]; if (!l) return;
    l.qty = Math.max(0, parseFloat(i.value) || 0); clearTimeout(_vevTimer); _vevTimer = setTimeout(() => vevPedirCalculo(), 500);
  }
  else if (i.dataset.vevQ !== undefined) UI.vev.q = i.value;
  else if (i.dataset.vevQty !== undefined) UI.vev.qty = i.value;
  else if (i.dataset.vevTexto !== undefined) UI.vev.texto = i.value;
});
document.addEventListener('keydown', ev => {
  const i = ev.target; if (UI.view !== 'vev' || !i.dataset || ev.key !== 'Enter') return;
  if (i.dataset.vevQ !== undefined || i.dataset.vevQty !== undefined){ ev.preventDefault(); vevAgregar(); }
  else if (i.dataset.vevCant !== undefined){ ev.preventDefault(); const q = document.querySelector('[data-vev-q]'); if (q) q.focus(); }
});
document.addEventListener('change', ev => {
  const i = ev.target; if (UI.view !== 'vev' || !i.dataset) return;
  if (i.dataset.vevArchivo !== undefined){ vevImportar(i.files[0]); i.value = ''; }
});
