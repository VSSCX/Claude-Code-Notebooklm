/* Cubicador VeV (venta en verde): muchas entregas de pocas unidades de productos distintos.
   Se carga una plantilla (Código SAP, Cantidad y Zona): cada fila es una entrega y cada zona es un bloque que no se parte.
   El sistema averigua qué zonas pueden ir juntas en un mismo camión y arma los menos camiones posibles; cada camión es un equipo y
   después será un grupo en SAP. Sin columna de zona, la carga se acomoda como una sola (un bloque por producto).
   Tiene su propia carga, aparte del cubicador libre. Parte de la interfaz de Trazabilidad Order Desk. */

UI.vev = {lineas: [], vista: 'rampla', doc: null, cargado: false, cargando: false, calculando: false, error: '', cam: 0, sucio: false,
          pegar: false, texto: '', q: '', qty: '1', zona: '', ordenZonas: '', abiertas: {}, lectura: null};
let _vevTimer = 0, _vevGen = 0;
const VEV_AUTO_MAX = 150;          // hasta aquí el camión se rearma solo al cambiar la carga; con más entregas se pide con el botón «Cubicar»

/* Zonas (Z1, Z2, Z3, Z4, Z4P): «z1», «Z 1», «1» y «4p» se escriben igual que las trae el cliente */
const vevNormZona = v => { let t = String(v == null ? '' : v).replace(/\s+/g, '').toUpperCase(); if (/^\d+[A-Z]?$/.test(t)) t = 'Z' + t; return t; };
const COLOR_ZONA = {Z1: '#F2C94C', Z2: '#56A3D9', Z3: '#E8534E', Z4: '#27AE60', Z4P: '#9B59B6'};
const vevColorZona = z => COLOR_ZONA[z] || '#7F8C8D';
/* La clave de una línea en el detalle que devuelve el servidor: el mismo SKU en dos zonas son dos productos */
const vevClave = l => l.zona ? `${l.sku}@${l.zona}` : l.sku;
const vevUnidades = () => UI.vev.lineas.reduce((a, l) => a + (+l.qty || 0), 0);
const vevSiguienteFila = () => UI.vev.lineas.reduce((a, l) => Math.max(a, +l.fila || 0), 0) + 1;
const vevOrdenZonas = () => String(UI.vev.ordenZonas || '').split(/[\s,;]+/).map(vevNormZona).filter(Boolean);
/* Lo que se manda a cubicar: cada línea es una fila de la plantilla (una entrega), con su número para saber a qué equipo fue */
const vevLineasEnvio = () => UI.vev.lineas.filter(l => l.qty > 0).map(l => ({sku: l.sku, qty: l.qty, fila: l.fila, ...(l.zona ? {zona: l.zona} : {}), ...(l.origen ? {origen: l.origen} : {})}));
/* Las zonas de la carga, en el orden en que se cargan (la primera va al fondo, junto a la cabina). Por defecto, el del cliente: descarga Z1, Z2, Z4, Z4P
   y Z3 (la Z1 primero, por eso va en la cola, junto a las puertas), así que se carga al revés: Z3, Z4P, Z4, Z2, Z1. Lo que escribas en «orden» manda. */
const DESCARGA_ZONAS = ['Z1', 'Z2', 'Z4', 'Z4P', 'Z3'];
function vevZonasEnOrden(){
  const zs = [...new Set(UI.vev.lineas.map(l => l.zona || ''))];
  const natural = z => { const m = /^Z(\d+)(.*)$/.exec(z); return m ? [0, +m[1], m[2]] : [1, 0, z]; };
  const cmp = (a, b) => { const x = natural(a), y = natural(b); return x[0] - y[0] || x[1] - y[1] || x[2].localeCompare(y[2]); };
  const pedido = vevOrdenZonas().filter(z => zs.includes(z));
  const resto = zs.filter(z => z && !pedido.includes(z));
  return [...pedido, ...resto.filter(z => !DESCARGA_ZONAS.includes(z)).sort(cmp), ...[...DESCARGA_ZONAS].reverse().filter(z => resto.includes(z)), ...(zs.includes('') ? [''] : [])];
}
const vevHayZonas = () => UI.vev.lineas.some(l => l.zona);

/* ---- Carga y cálculo ---- */
async function vevCargar(){
  const v = UI.vev; if (v.cargado || v.cargando) return;
  v.cargando = true;
  try {
    const d = await api('GET', '/cubicaje-vev');
    v.doc = d.camiones && d.camiones.length ? d : null;
    v.lineas = (d.lineas || []).map((l, i) => ({sku: String(l.sku), qty: +l.qty || 0, fila: +l.fila || i + 1, ...(l.zona ? {zona: vevNormZona(l.zona)} : {}), ...(l.origen ? {origen: l.origen} : {})}));
    v.vista = d.vista === 'camion50' ? 'camion50' : 'rampla';
    v.ordenZonas = (d.orden_zonas || []).join(', ');
  } catch(e){ v.error = e.message; }
  v.cargado = true; v.cargando = false; render();
}
/* Cubica la carga. Con ajustes a mano en el 3D no se pisa sin avisar: queda pendiente hasta que el analista lo confirme. */
function vevPedirCalculo(forzar){
  const v = UI.vev;
  clearTimeout(_vevTimer);
  if (!v.lineas.some(l => l.qty > 0)){ v.doc = null; v.sucio = false; v.error = ''; return render(); }
  // Con ajustes a mano, o con una carga grande (armar los equipos tarda unos segundos), no se recalcula solo en cada cambio: queda pendiente
  if (forzar !== true && ((v.doc && v.doc.ajustado) || v.lineas.length > VEV_AUTO_MAX)){ v.sucio = true; return render(); }
  v.sucio = true;
  _vevTimer = setTimeout(vevCalcular, forzar === true ? 0 : 700);
  render();
}
async function vevCalcular(){
  const v = UI.vev, gen = ++_vevGen;
  v.calculando = true; render();
  try {
    const d = await api('POST', '/cubicaje-vev', {lineas: vevLineasEnvio(), vista: v.vista, orden_zonas: vevOrdenZonas()});
    if (gen === _vevGen){ v.doc = d; v.error = ''; v.sucio = false; v.cam = 0; }
  } catch(e){ if (gen === _vevGen) v.error = e.message; }
  if (gen === _vevGen) v.calculando = false;
  render();
}
/* Se sube la plantilla (o varias: sus filas se suman a la carga) y se cubica todo junto: no hay que numerar ni armar grupos */
async function vevImportar(archivos){
  const v = UI.vev, lista = [...(archivos || [])]; if (!lista.length) return;
  const previo = v.lineas, hayPrevio = previo.length > 0;
  v.lineas = [];                          // una plantilla nueva reemplaza la carga anterior (varias archivos juntos se suman entre sí)
  v.calculando = true; v.error = ''; render();
  let nuevas = 0;
  for (const archivo of lista){
    try {
      const fd = new FormData(); fd.append('file', archivo);
      const r = await fetch('/api/cubicaje-vev/leer', {method: 'POST', body: fd, headers: cab()});
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'No se pudo leer el archivo.');
      for (const l of d.lineas || []){
        v.lineas.push({sku: String(l.sku), qty: +l.qty || 0, fila: vevSiguienteFila(), ...(l.zona ? {zona: vevNormZona(l.zona)} : {}), origen: `${archivo.name}|${l.fila || ''}`});
        nuevas++;
      }
      v.lectura = d.lectura || null;
    } catch(e){
      const m = e.message === 'Failed to fetch' ? 'Sin conexión con el servidor. Revisa que run.bat siga abierto.' : e.message;
      v.error = lista.length > 1 ? `${archivo.name}: ${m}` : m;
    }
  }
  if (!nuevas) v.lineas = previo;         // si nada se pudo leer, la carga anterior sigue como estaba
  if (nuevas){
    const z = vevZonasEnOrden().filter(Boolean);
    if (hayPrevio) toast(`${fmt(nuevas)} entregas cargadas, en lugar de las ${fmt(previo.length)} que había`, {texto: 'Deshacer', fn: () => { v.lineas = previo; vevPedirCalculo(true); }});
    else toast(`${fmt(nuevas)} entregas cargadas${z.length ? ` · zonas ${z.join(', ')}` : ''}`);
    if (!z.length) toast('El archivo no trae la columna Zona: se cubica como una sola carga.');
  }
  v.calculando = false; vevPedirCalculo(!(v.doc && v.doc.ajustado));
}

/* ---- Editar la lista ---- */
function vevPegar(texto){
  const v = UI.vev; let n = 0;
  for (const linea of String(texto || '').split(/\r?\n/)){
    const p = linea.split(/\t|;|,|\s{2,}/).map(x => x.trim()).filter(Boolean);
    if (!p.length) continue;
    const q = p.length > 1 ? parseFloat(String(p[1]).replace(',', '.')) : 1;
    if (!/^[A-Za-z0-9._-]+$/.test(p[0]) || (p.length > 1 && !(q >= 0))) continue;          // encabezados u otras líneas no son productos
    const zona = p.length > 2 ? vevNormZona(p[2]) : '';                                      // tercera columna opcional: la zona
    v.lineas.push({sku: p[0], qty: p.length > 1 ? q : 1, fila: vevSiguienteFila(), ...(zona ? {zona} : {})}); n++;
  }
  if (!n) return toast('No encontré productos en lo pegado. Cada línea lleva el SKU, las unidades y, si hay, la zona.');
  v.pegar = false; v.texto = '';
  toast(`${fmt(n)} entregas agregadas`);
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
  const qty = Math.max(parseFloat(String(v.qty).replace(',', '.')) || 1, 1), zona = vevNormZona(v.zona);
  v.lineas.push({sku, qty, fila: vevSiguienteFila(), ...(zona ? {zona} : {})});
  if (zona) v.abiertas[zona] = true;
  v.q = ''; v.qty = '1';
  vevPedirCalculo(); setTimeout(() => { const i = document.querySelector('[data-vev-q]'); if (i) i.focus(); }, 0);
}

/* ---- Vista ---- */
/* En qué equipo quedó una zona según el último cálculo: «Equipo 2», «No cabe» o nada si todavía no se calculó */
function vevEstadoZona(z){
  const d = UI.vev.doc; if (!d || !z) return '';
  const no = (d.grupos_vev || []).find(g => g.cabe === false && g.zona === z);
  if (no) return `<span class="tag err" title="Una zona no se parte entre camiones: necesita ${no.camiones_necesarios}">No cabe en un camión</span>`;
  const e = (d.equipos || []).find(x => (x.zonas || []).includes(z));
  return e ? `<span class="tag">Equipo ${e.equipo}</span>` : '';
}
const vevZonaTag = (z, extra = '') => `<span class="zona-tag" style="--zc:${esc(vevColorZona(z))}" title="${z ? 'Zona ' + esc(z) : 'Sin zona'}">${esc(z || 'Sin zona')}${extra}</span>`;

function vevFilaLinea(l, det, desc){
  const dl = det[vevClave(l)] || {};
  return `<li class="${desc.has(l.sku) ? 'sin' : ''}" data-k="vl-${esc(l.fila)}"><span class="code">${esc(l.sku)}</span>
    <span class="nom" title="${esc(dl.descripcion || '')}">${desc.has(l.sku) ? '<span class="tag warn">sin medidas</span>' : dl.descripcion ? `${dl.kit ? '<span class="tag info" title="Kit: sus cajas van juntas">kit</span> ' : ''}${esc(String(dl.descripcion || '').replace(l.sku, '').trim())}` : ''}</span>
    <input class="qty" type="number" min="0" value="${l.qty}" data-vev-cant="${esc(l.fila)}" aria-label="Unidades de ${esc(l.sku)}">
    <button type="button" class="btn quiet sm icon" data-vev-quitar="${esc(l.fila)}" aria-label="Quitar ${esc(l.sku)}" title="Quitar">${ICON.x}</button></li>`;
}

function vistaVev(){
  const v = UI.vev;
  if (!v.cargado){ setTimeout(vevCargar, 0); return `<div class="vev"><div class="panel"><div class="panel-b stack"><span class="skel" style="width:40%"></span><span class="skel"></span><span class="skel" style="width:70%"></span></div></div></div>`; }
  const d = v.doc, det = (d && d.detalle_lineas) || {}, desc = new Set((d && d.desconocidos) || []);
  const vacia = !v.lineas.length, zonas = vevZonasEnOrden(), hay = vevHayZonas();
  return `<div class="vev" data-k="vev">
    <div class="vev-cab"><div><h1>Cubicador VeV</h1>
      <p class="small muted">Venta en verde: muchas entregas de pocas unidades. Sube la plantilla (Código SAP, Cantidad y Zona): cada zona es un bloque que no se parte y el sistema junta las zonas que caben en un mismo camión, con los menos camiones posibles. Cada camión es un equipo; después se crea un grupo con todas sus entregas.</p></div></div>
    <div class="mesa">
      <section class="panel mesa-carga" aria-label="Carga">
        <div class="panel-h"><h2>Carga</h2><span class="small muted num">${fmt(v.lineas.length)} ${v.lineas.length === 1 ? 'entrega' : 'entregas'} · ${fmt(vevUnidades())} un.${zonas.filter(Boolean).length ? ` · ${fmt(zonas.filter(Boolean).length)} zonas` : ''}</span><span class="spacer"></span>
          <label class="btn quiet sm" title="La plantilla de Excel con Código SAP, Cantidad y Zona. Cada fila es una entrega.">${ICON.file} Subir Excel<input type="file" accept=".xlsx,.xls,.csv" multiple data-vev-archivo hidden></label>
          <a class="btn quiet sm" href="/api/cubicaje-vev/plantilla" title="Plantilla de Excel: Código SAP, Cantidad y Zona (Z1, Z2... ZN)">Plantilla</a>
          <button type="button" class="btn quiet sm" data-vev="pegar-abrir" aria-pressed="${v.pegar}">Pegar</button>
          <button type="button" class="btn quiet sm" data-vev="vaciar" ${vacia ? 'disabled' : ''}>Vaciar</button></div>
        <div class="panel-b">
          ${hay ? `<label class="vev-ordenz"><span>Orden de carga de las zonas <small class="muted">(la primera va al fondo, junto a la cabina; el cliente descarga Z1, Z2, Z4, Z4P, Z3, por eso se carga al revés)</small></span>
            <input data-vev-ordenz value="${esc(v.ordenZonas)}" placeholder="${esc(zonas.filter(Boolean).join(', '))}" aria-label="Orden de carga de las zonas, separadas por coma"></label>` : ''}
          ${v.pegar ? `<div class="vev-pegar"><textarea data-vev-texto rows="6" placeholder="Código SAP\tCantidad\tZona&#10;240099562\t1\tZ1&#10;900277020\t2\tZ2" aria-label="Pega aquí Código SAP, cantidad y zona desde Excel">${esc(v.texto)}</textarea>
            <div class="row"><button type="button" class="btn primary sm" data-vev="pegar-aplicar">Agregar a la carga</button><button type="button" class="btn quiet sm" data-vev="pegar-abrir">Cancelar</button>
            <span class="small muted">Una entrega por línea: código, cantidad y, si hay, la zona.</span></div></div>` : ''}
          <div class="vev-agregar"><input type="search" data-vev-q value="${esc(v.q)}" placeholder="Agregar producto: SKU o descripción" autocomplete="off" aria-label="Agregar producto">
            <input type="number" min="1" data-vev-qty value="${esc(v.qty)}" aria-label="Unidades"><input class="vev-zona-in" data-vev-zona value="${esc(v.zona)}" placeholder="Zona" list="vev-zonas" maxlength="6" aria-label="Zona (opcional): Z1, Z2, Z3, Z4, Z4P">
            <datalist id="vev-zonas">${['Z1', 'Z2', 'Z3', 'Z4', 'Z4P'].map(z => `<option value="${z}">`).join('')}</datalist><button type="button" class="btn sm" data-vev="agregar">${ICON.plus}</button></div>
          ${vacia ? `<div class="empty"><h3>Todavía no hay carga</h3><p>Sube la plantilla de Excel (Código SAP, Cantidad y Zona), pega una lista desde Excel o agrega productos a mano.</p></div>`
            : `<div class="vev-grupos">${zonas.map(z => {
              const ls = v.lineas.filter(l => (l.zona || '') === z), un = ls.reduce((a, l) => a + (+l.qty || 0), 0), abierta = !!v.abiertas[z] || (!hay);
              return `<section class="vev-g" data-k="vz-${esc(z || 'sin')}" data-abierto="${abierta}">
                <div class="vev-g-h"><button type="button" class="btn quiet sm icon vev-g-abrir" data-vev-zabrir="${esc(z)}" aria-expanded="${abierta}" aria-label="${abierta ? 'Cerrar' : 'Abrir'} ${z ? 'la zona ' + esc(z) : 'las filas sin zona'}">${ICON.chevronAbajo}</button>
                  <div class="vev-z-t">${hay ? vevZonaTag(z) : '<b>Productos</b>'}<span class="small muted num">${fmt(ls.length)} entregas · ${fmt(un)} un.</span>${vevEstadoZona(z)}</div></div>
                ${abierta ? `<div class="vev-g-b"><ul class="vev-lista">${ls.map(l => vevFilaLinea(l, det, desc)).join('')}</ul></div>` : ''}
              </section>`; }).join('')}</div>`}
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
      ${v.sucio && !v.calculando && !(d && d.ajustado) && v.lineas.length > VEV_AUTO_MAX ? '<button type="button" class="btn primary sm" data-vev="calcular" title="Armar los camiones de nuevo con los cambios">Cubicar</button>' : ''}
      ${d && d.camiones && d.camiones.length ? `<button type="button" class="btn sm" data-vev="pdf-todos" title="Un PDF por camión, cada uno con sus dos vistas">${ICON.file} PDF por camión</button>
        <button type="button" class="btn sm" data-vev="pdf-actual" title="PDF del camión que estás viendo">PDF este camión</button>
        ${(d.equipos || []).length ? '<a class="btn sm" href="/api/cubicaje-vev/asignacion.xlsx" title="Qué entrega (fila de la plantilla) va en qué equipo y camión">Asignación Excel</a>' : ''}
        <a class="btn sm" href="/api/cubicaje-vev/excel" title="Resumen en Excel">Excel</a>` : ''}</div>`;
  if (v.error) return opciones + `<div class="aviso error" role="alert"><div class="aviso-cuerpo">${esc(v.error)}</div></div>`;
  if (!v.lineas.some(l => l.qty > 0)) return opciones + `<div class="panel empty"><h3>Arma la carga para cubicar</h3><p>El camión se arma solo cada vez que cambias la carga.</p></div>`;
  if (!d) return opciones + `<div class="panel"><div class="panel-b">${etqCargando ? etqCargando('Armando los camiones…') : 'Armando los camiones…'}</div></div>`;
  const cams = d.camiones || [], det = d.carga_por_camion || [];
  const ocupPorCam = {};
  for (const f of d.filas || []) ocupPorCam[f.camion] = f.ocup_acum;                      // la última fila de cada camión trae lo acumulado
  const kilos = det.reduce((a, c) => a + (+c.kilos || 0), 0), ocup = Math.max(0, ...Object.values(ocupPorCam));
  const msgs = (d.avisos || []).filter(a => !/^Ajustado a mano/.test(a));
  const total = vevUnidades(), equipos = d.equipos || [];
  return opciones + `
    ${v.sucio && !v.calculando && !d.ajustado && v.lineas.length > VEV_AUTO_MAX ? `<div class="aviso warn" role="status"><div class="aviso-cuerpo">Cambiaste la carga: los camiones siguen como estaban hasta que pulses «Cubicar». Con tantas entregas armarlos tarda unos segundos.</div></div>` : ''}
    ${v.sucio && !v.calculando && d.ajustado ? `<div class="aviso warn" role="status"><div class="aviso-cuerpo">Cambiaste la carga después de ajustar el 3D. El camión sigue como lo dejaste hasta que vuelvas a la sugerencia.</div></div>` : ''}
    <div class="vev-resumen" aria-busy="${v.calculando}">
      <div><b class="num">${fmt(equipos.length || cams.length)}</b><span>${(equipos.length || cams.length) === 1 ? 'equipo' : 'equipos'}${equipos.length && cams.length !== equipos.length ? ` · ${fmt(cams.length)} camiones` : ''}</span></div>
      <div><b class="num">${fmt(d.unidades)}</b><span>unidades${(d.faltantes || []).length || (d.sin_ubicar && Object.keys(d.sin_ubicar).length) ? ` de ${fmt(total)}` : ''}</span></div>
      <div><b class="num">${fmt(v.lineas.length)}</b><span>entregas</span></div>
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
    ${vevEquipos(d, ocupPorCam)}
    ${vevOrden(d)}
    ${detalleCarga(d, v.cam, false)}`;
}

/* Qué zonas van juntas en cada camión (equipo), y las zonas que no caben ni solas en uno (esas no se cargan: una zona no se parte) */
function vevEquipos(d, ocupPorCam){
  const eq = d.equipos || [], no = (d.grupos_vev || []).filter(g => g.cabe === false), camiones = d.camiones || [];
  if (!eq.length && !no.length) return '';
  const alerta = no.length ? `<div class="aviso error" role="alert"><div class="aviso-cuerpo"><b>${no.length === 1 ? 'Una zona no cabe' : `${no.length} zonas no caben`} en un camión y no se ${no.length === 1 ? 'carga' : 'cargan'}:</b>
    ${no.map(g => `${esc(g.grupo)} (${fmt(g.entregas)} entregas, ${fmt(g.unidades)} un., necesitaría ${g.camiones_necesarios} camiones)`).join(' · ')}.
    Una zona no se parte entre camiones: revisa la plantilla o elige otro tipo de camión.</div></div>` : '';
  return `<section class="vev-orden vev-asigna" aria-label="Equipos">
    <div class="carga-det-h"><h3>Equipos</h3><span class="small muted">Cada zona va entera en un solo camión; se juntan las zonas que caben juntas, con los menos camiones posibles. Cada equipo será un grupo.</span></div>
    ${alerta}
    ${d.ajustado && eq.length ? '<p class="small muted">Moviste cajas a mano en el 3D: los equipos y las entregas de cada uno siguen siendo los del cálculo.</p>' : ''}
    ${eq.length ? `<ol class="vev-asig">${eq.map(e => `<li><b>Equipo ${e.equipo}</b><span class="vev-asig-z">${(e.zonas || []).map(z => vevZonaTag(z)).join(' ')}<span class="small muted num">${fmt(e.entregas)} entregas · ${fmt(e.unidades)} un.</span></span>
      <span class="num small">${(e.camiones || []).map(c => `Camión ${c}${ocupPorCam[c] != null ? ` · ${pctCub(ocupPorCam[c])}` : ''}`).join(' y ')}</span></li>`).join('')}</ol>` : ''}
  </section>`;
}

/* La indicación para quien carga: los bloques de producto en el orden en que se cargan, y dónde queda cada uno (del fondo a la puerta) */
const vevMetros = cm => (cm / 100).toFixed(1).replace('.', ',');
function vevOrden(d){
  const filas = d.orden_carga || [];
  if (!filas.length) return '';
  const camiones = d.camiones || [], por = new Map();
  for (const f of filas) (por.get(f.camion) || por.set(f.camion, []).get(f.camion)).push(f);
  return `<section class="vev-orden" aria-label="Orden de carga">
    <div class="carga-det-h"><h3>Orden de carga</h3><span class="small muted">${filas.some(f => f.zona) ? 'Se carga zona por zona, cada una con su color; en cada zona las letras empiezan en la A, así que lo que dice a qué zona pertenece una caja es su color (y la zona escrita en ella). La zona que sigue aprovecha los huecos de la anterior, nunca va debajo de lo ya cargado.' : 'Se carga en este orden: la A va al fondo (junto a la cabina) y la última letra queda junto a la puerta. Cada producto va junto; puede quedar al lado o encima de los que ya están, nunca debajo.'}</span></div>
    ${[...por].map(([cam, fs]) => { const c = camiones.find(x => x.numero === cam) || {};
      const varios = new Set(fs.map(f => f.grupo)).size > 1, zonas = fs.some(f => f.zona);
      return `<div class="tabla-larga"><h4 class="vev-cam">${esc(c.tipo || 'Camión')} · n.º ${cam}</h4><div class="scroll"><table class="tbl vev-tbl"><thead><tr><th>Carga</th><th>SKU</th><th>Producto</th><th class="n">Unidades</th><th>Posición</th></tr></thead><tbody>
      ${fs.map((f, i) => `${varios && (i === 0 || fs[i - 1].grupo !== f.grupo) ? `<tr class="vev-gr"><th colspan="5">${esc(f.grupo)}</th></tr>` : ''}${zonas && (i === 0 || fs[i - 1].zona !== f.zona || fs[i - 1].grupo !== f.grupo) ? `<tr class="vev-gr vev-zr"><th colspan="5"><i class="zona-pt" style="background:${esc(f.color || '#888')}"></i>${f.zona ? `Zona ${esc(f.zona)}` : 'Sin zona'}</th></tr>` : ''}<tr><td><i class="sw" style="background:${esc(f.color || '#888')};color:${typeof tintaSobre === 'function' ? tintaSobre(f.color || '#888888') : '#000'}">${esc(f.letra)}</i> <span class="num small muted">${f.orden}.º</span></td>
        <td class="code">${esc(f.sku)}</td><td>${esc(String(f.descripcion || '').replace(f.sku, '').trim())}</td><td class="n num">${fmt(f.unidades)}</td>
        <td class="num">${vevMetros(f.desde)} a ${vevMetros(f.hasta)} m del fondo</td></tr>`).join('')}</tbody></table></div></div>`; }).join('')}
  </section>`;
}

/* ---- Eventos ---- */
document.addEventListener('click', async ev => {
  if (UI.view !== 'vev') return;
  const t = ev.target.closest && ev.target.closest('[data-vev], [data-vev-vista], [data-vev-cam], [data-vev-quitar], [data-vev-zabrir]'); if (!t) return;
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
  if (t.dataset.vevZabrir !== undefined){ const z = t.dataset.vevZabrir; v.abiertas[z] = !v.abiertas[z]; render(); return; }
  if (t.dataset.vevQuitar !== undefined){
    const i = v.lineas.findIndex(l => String(l.fila) === t.dataset.vevQuitar); if (i < 0) return;
    v.lineas.splice(i, 1); vevPedirCalculo(); return;
  }
  if (a === 'calcular') vevPedirCalculo(true);
  else if (a === 'agregar') vevAgregar();
  else if (a === 'pegar-abrir'){ v.pegar = !v.pegar; render(); if (v.pegar) setTimeout(() => { const x = document.querySelector('[data-vev-texto]'); if (x) x.focus(); }, 0); }
  else if (a === 'pegar-aplicar'){ const x = document.querySelector('[data-vev-texto]'); vevPegar(x ? x.value : v.texto); }
  else if (a === 'vaciar'){
    const previo = v.lineas; v.lineas = []; vevPedirCalculo();
    toast('Carga quitada', {texto: 'Deshacer', fn: () => { v.lineas = previo; vevPedirCalculo(); }});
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
    const l = UI.vev.lineas.find(x => String(x.fila) === i.dataset.vevCant); if (!l) return;
    l.qty = Math.max(0, parseFloat(i.value) || 0); clearTimeout(_vevTimer); _vevTimer = setTimeout(() => vevPedirCalculo(), 500);
  }
  else if (i.dataset.vevQ !== undefined) UI.vev.q = i.value;
  else if (i.dataset.vevZona !== undefined) UI.vev.zona = i.value;
  else if (i.dataset.vevQty !== undefined) UI.vev.qty = i.value;
  else if (i.dataset.vevTexto !== undefined) UI.vev.texto = i.value;
});
document.addEventListener('keydown', ev => {
  const i = ev.target; if (UI.view !== 'vev' || !i.dataset || ev.key !== 'Enter') return;
  if (i.dataset.vevQ !== undefined || i.dataset.vevQty !== undefined || i.dataset.vevZona !== undefined){ ev.preventDefault(); vevAgregar(); }
  else if (i.dataset.vevCant !== undefined){ ev.preventDefault(); const q = document.querySelector('[data-vev-q]'); if (q) q.focus(); }
});
document.addEventListener('change', ev => {
  const i = ev.target; if (UI.view !== 'vev' || !i.dataset) return;
  if (i.dataset.vevArchivo !== undefined){ vevImportar(i.files); i.value = ''; }
  else if (i.dataset.vevOrdenz !== undefined){ UI.vev.ordenZonas = i.value; vevPedirCalculo(true); }
});
