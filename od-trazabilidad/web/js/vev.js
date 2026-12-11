/* Cubicador VeV (venta en verde): pedidos de una o pocas unidades de muchos productos distintos.
   Cada producto va junto, en un bloque, y los bloques se acomodan unos al lado de otros para no gastar camión en huecos.
   Cada plantilla de SAP es un grupo: un bloque que va completo en un camión, sin mezclarse con otro grupo.
   Tiene su propia carga, aparte del cubicador libre. Parte de la interfaz de Trazabilidad Order Desk. */

UI.vev = {grupos: [], sel: 0, vista: 'rampla', doc: null, cargado: false, cargando: false, calculando: false, error: '', cam: 0, sucio: false,
          pegar: false, texto: '', q: '', qty: '1', zona: '', ordenZonas: '', lectura: null};
let _vevTimer = 0, _vevGen = 0;

/* Todas las líneas de todos los grupos, cada una con su grupo (lo que se manda a cubicar) */
const vevLineas = () => UI.vev.grupos.flatMap(g => g.lineas.map(l => ({sku: l.sku, qty: l.qty, grupo: g.nombre, ...(l.zona ? {zona: l.zona} : {})})));
/* Zonas (Z1, Z2, Z3, Z4, Z4P): «z1», «Z 1», «1» y «4p» se escriben igual que las trae el cliente */
const vevNormZona = v => { let t = String(v == null ? '' : v).replace(/\s+/g, '').toUpperCase(); if (/^\d+[A-Z]?$/.test(t)) t = 'Z' + t; return t; };
/* La clave de una línea: el mismo SKU en dos zonas son dos líneas, y así se llama en el detalle que devuelve el servidor */
const vevClave = l => l.zona ? `${l.sku}@${l.zona}` : l.sku;
const vevZonasUsadas = () => [...new Set(UI.vev.grupos.flatMap(g => g.lineas.map(l => l.zona).filter(Boolean)))];
const vevOrdenZonas = () => String(UI.vev.ordenZonas || '').split(/[\s,;]+/).map(vevNormZona).filter(Boolean);
const COLOR_ZONA = {Z1: '#F2C94C', Z2: '#56A3D9', Z3: '#E8534E', Z4: '#27AE60', Z4P: '#9B59B6'};
const vevUnidades = () => vevLineas().reduce((a, l) => a + (+l.qty || 0), 0);
const vevGrupoSel = () => { const v = UI.vev; return v.grupos[v.sel] || null; };
/* Un grupo nuevo: el nombre no se repite (el cálculo identifica a cada grupo por su nombre) */
function vevNombreLibre(base, ignorar){
  const usados = new Set(UI.vev.grupos.filter((g, i) => i !== ignorar).map(g => g.nombre.toLowerCase()));
  let n = String(base || '').trim() || 'Grupo', c = n, i = 2;
  while (usados.has(c.toLowerCase())) c = `${n} (${i++})`;
  return c;
}
/* El nombre de un grupo es «Grupo <número>»; si la plantilla no trae número, queda «Sin número» hasta que el analista lo escriba */
const SIN_NUMERO = 'Sin número';
const vevSinNumero = nombre => /^sin n[uú]mero/i.test(String(nombre || ''));
const vevNumero = nombre => vevSinNumero(nombre) ? '' : String(nombre || '').replace(/^grupo\s+/i, '');
const vevNombreDe = numero => { const n = String(numero || '').trim(); return n ? (/^grupo\s/i.test(n) ? n : `Grupo ${n}`) : SIN_NUMERO; };
/* El número que trae el nombre del archivo (Grupo_1417257.xlsx -> 1417257): la secuencia de dígitos más larga, de 4 o más */
function vevNumeroDeArchivo(archivo){
  const m = String(archivo || '').replace(/\.[^.]+$/, '').match(/\d{4,}/g);
  return m ? m.sort((a, b) => b.length - a.length)[0] : '';
}
function vevEnfocarNumero(gi){
  setTimeout(() => { const i = document.querySelector(`[data-vev-gnombre="${gi}"]`); if (i){ i.focus(); i.select(); } }, 60);
}
function vevAgrupar(lineas, nombrePorDefecto){
  const orden = [], por = new Map();
  for (const l of lineas){
    const n = String(l.grupo || '').trim() || nombrePorDefecto;
    if (!por.has(n)){ por.set(n, []); orden.push(n); }
    por.get(n).push({sku: String(l.sku), qty: +l.qty || 0, ...(l.zona ? {zona: vevNormZona(l.zona)} : {})});
  }
  return orden.map(n => ({nombre: n, lineas: por.get(n)}));
}

/* ---- Carga y cálculo ---- */
async function vevCargar(){
  const v = UI.vev; if (v.cargado || v.cargando) return;
  v.cargando = true;
  try {
    const d = await api('GET', '/cubicaje-vev');
    v.doc = d.camiones && d.camiones.length ? d : null;
    v.grupos = vevAgrupar(d.lineas || [], 'Grupo 1'); v.sel = 0;
    v.vista = d.vista === 'camion50' ? 'camion50' : 'rampla';
    v.ordenZonas = (d.orden_zonas || []).join(', ');
  } catch(e){ v.error = e.message; }
  v.cargado = true; v.cargando = false; render();
}
/* Cubica la carga. Con ajustes a mano en el 3D no se pisa sin avisar: queda pendiente hasta que el analista lo confirme. */
function vevPedirCalculo(forzar){
  const v = UI.vev;
  clearTimeout(_vevTimer);
  if (!vevLineas().some(l => l.qty > 0)){ v.doc = null; v.sucio = false; v.error = ''; return render(); }
  if (forzar !== true && v.doc && v.doc.ajustado){ v.sucio = true; return render(); }
  v.sucio = true;
  _vevTimer = setTimeout(vevCalcular, forzar === true ? 0 : 700);
  render();
}
async function vevCalcular(){
  const v = UI.vev, gen = ++_vevGen;
  v.calculando = true; render();
  try {
    const d = await api('POST', '/cubicaje-vev', {lineas: vevLineas().filter(l => l.qty > 0), vista: v.vista, orden_zonas: vevOrdenZonas()});
    if (gen === _vevGen){ v.doc = d; v.error = ''; v.sucio = false; v.cam = 0; }
  } catch(e){ if (gen === _vevGen) v.error = e.message; }
  if (gen === _vevGen) v.calculando = false;
  render();
}
/* Cada plantilla (Excel) es un grupo. Se pueden subir varias a la vez; cada una se lee y se suma como un grupo nuevo. */
async function vevImportar(archivos){
  const v = UI.vev, lista = [...(archivos || [])]; if (!lista.length) return;
  v.calculando = true; v.error = ''; render();
  let nuevos = 0;
  for (const archivo of lista){
    try {
      const fd = new FormData(); fd.append('file', archivo);
      const r = await fetch('/api/cubicaje-vev/leer', {method: 'POST', body: fd, headers: cab()});
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'No se pudo leer el archivo.');
      v.grupos.push({nombre: vevNombreLibre(vevNombreDe(vevNumeroDeArchivo(archivo.name))), lineas: (d.lineas || []).map(l => ({sku: String(l.sku), qty: +l.qty || 0, ...(l.zona ? {zona: vevNormZona(l.zona)} : {})}))});
      v.sel = v.grupos.length - 1; v.lectura = d.lectura || null; nuevos++;
    } catch(e){
      const m = e.message === 'Failed to fetch' ? 'Sin conexión con el servidor. Revisa que run.bat siga abierto.' : e.message;
      v.error = lista.length > 1 ? `${archivo.name}: ${m}` : m;
    }
  }
  if (nuevos){
    const sin = v.grupos.filter(g => vevSinNumero(g.nombre)).length;
    toast(nuevos === 1 ? `${vevSinNumero(v.grupos[v.sel].nombre) ? 'Grupo sin número' : `Grupo «${v.grupos[v.sel].nombre}»`} cargado · ${fmt(v.grupos[v.sel].lineas.length)} productos`
      : `${nuevos} grupos cargados`);
    if (sin) toast(`${sin === 1 ? 'Un grupo no trae' : `${sin} grupos no traen`} su número en el nombre del archivo: escríbelo en «N.º de grupo».`);
  }
  v.calculando = false; vevPedirCalculo();
  if (nuevos && vevSinNumero(v.grupos[v.sel].nombre)) vevEnfocarNumero(v.sel);
}

/* ---- Editar la lista ---- */
function vevPegar(texto){
  const v = UI.vev, nuevas = new Map();
  for (const linea of String(texto || '').split(/\r?\n/)){
    const p = linea.split(/\t|;|,|\s{2,}/).map(x => x.trim()).filter(Boolean);
    if (!p.length) continue;
    const q = p.length > 1 ? parseFloat(String(p[1]).replace(',', '.')) : 1;
    if (!/^[A-Za-z0-9._-]+$/.test(p[0]) || (p.length > 1 && !(q >= 0))) continue;          // encabezados u otras líneas no son productos
    const zona = p.length > 2 ? vevNormZona(p[2]) : '', k = zona ? `${p[0]}@${zona}` : p[0];      // tercera columna opcional: la zona
    const ya = nuevas.get(k) || {sku: p[0], qty: 0, zona};
    ya.qty += p.length > 1 ? q : 1; nuevas.set(k, ya);
  }
  if (!nuevas.size) return toast('No encontré productos en lo pegado. Cada línea lleva el SKU, las unidades y, si hay, la zona.');
  v.grupos.push({nombre: vevNombreLibre(SIN_NUMERO), lineas: [...nuevas.values()].map(l => ({sku: l.sku, qty: l.qty, ...(l.zona ? {zona: l.zona} : {})}))});
  v.sel = v.grupos.length - 1; v.pegar = false; v.texto = '';
  toast(`Grupo agregado con ${fmt(v.grupos[v.sel].lineas.length)} productos: escribe su número en «N.º de grupo».`);
  vevPedirCalculo(); vevEnfocarNumero(v.sel);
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
  if (!v.grupos.length){ v.grupos.push({nombre: SIN_NUMERO, lineas: []}); v.sel = 0; }
  const g = vevGrupoSel() || v.grupos[(v.sel = 0)];
  const qty = Math.max(parseFloat(String(v.qty).replace(',', '.')) || 1, 1), zona = vevNormZona(v.zona), f = g.lineas.find(l => l.sku === sku && (l.zona || '') === zona);
  if (f) f.qty += qty; else g.lineas.push({sku, qty, ...(zona ? {zona} : {})});
  v.q = ''; v.qty = '1';
  vevPedirCalculo(); setTimeout(() => { const i = document.querySelector('[data-vev-q]'); if (i) i.focus(); }, 0);
}

/* ---- Vista ---- */
/* Dónde quedó un grupo según el último cálculo: «Camión 2», «No cabe» o nada si todavía no se calculó */
function vevEstadoGrupo(nombre){
  const d = UI.vev.doc; if (!d) return '';
  const no = (d.grupos_vev || []).find(g => g.grupo === nombre && !g.cabe);
  if (no) return `<span class="tag err" title="Un grupo no se parte entre camiones: necesita ${no.camiones_necesarios}">No cabe en un camión</span>`;
  const cams = [...new Set((d.grupos_carga || []).filter(g => g.grupo === nombre).map(g => g.camion))];
  return cams.length ? `<span class="tag">Camión ${cams.join(' y ')}</span>` : '';
}

/* Las zonas de un grupo, cada una con su color y sus unidades */
function vevResumenZonas(g){
  const por = new Map();
  for (const l of g.lineas) if (l.zona) por.set(l.zona, (por.get(l.zona) || 0) + (+l.qty || 0));
  return [...por].map(([z, u]) => `<span class="zona-tag" style="--zc:${esc(COLOR_ZONA[z] || '#7F8C8D')}" title="Zona ${esc(z)}: ${fmt(u)} unidades">${esc(z)} <b class="num">${fmt(u)}</b></span>`).join('');
}

function vistaVev(){
  const v = UI.vev;
  if (!v.cargado){ setTimeout(vevCargar, 0); return `<div class="vev"><div class="panel"><div class="panel-b stack"><span class="skel" style="width:40%"></span><span class="skel"></span><span class="skel" style="width:70%"></span></div></div></div>`; }
  const d = v.doc, det = (d && d.detalle_lineas) || {}, desc = new Set((d && d.desconocidos) || []);
  const vacia = !v.grupos.length, nProd = v.grupos.reduce((a, g) => a + g.lineas.length, 0);
  return `<div class="vev" data-k="vev">
    <div class="vev-cab"><div><h1>Cubicador VeV</h1>
      <p class="small muted">Venta en verde: muchos productos distintos con pocas unidades. Cada plantilla de SAP es un grupo: va completo en un camión y no se mezcla con otro grupo. Dentro de un grupo, cada producto va junto en un bloque.</p></div></div>
    <div class="mesa">
      <section class="panel mesa-carga" aria-label="Grupos de carga">
        <div class="panel-h"><h2>Grupos</h2><span class="small muted num">${fmt(v.grupos.length)} ${v.grupos.length === 1 ? 'grupo' : 'grupos'} · ${fmt(nProd)} productos · ${fmt(vevUnidades())} un.</span><span class="spacer"></span>
          <label class="btn quiet sm" title="Una o varias plantillas de Excel con Código SAP, Cantidad y Zona: cada una es un grupo">${ICON.file} Subir Excel<input type="file" accept=".xlsx,.xls,.csv" multiple data-vev-archivo hidden></label>
          <a class="btn quiet sm" href="/api/cubicaje-vev/plantilla" title="Plantilla de Excel: Código SAP, Cantidad y Zona (Z1, Z2... ZN)">Plantilla</a>
          <button type="button" class="btn quiet sm" data-vev="pegar-abrir" aria-pressed="${v.pegar}">Pegar</button>
          <button type="button" class="btn quiet sm" data-vev="vaciar" ${vacia ? 'disabled' : ''}>Vaciar</button></div>
        <div class="panel-b">
          ${vevZonasUsadas().length ? `<label class="vev-ordenz"><span>Orden de carga de las zonas <small class="muted">(la primera va al fondo, junto a la cabina)</small></span>
            <input data-vev-ordenz value="${esc(v.ordenZonas)}" placeholder="${esc(vevZonasUsadas().sort().join(', '))}" aria-label="Orden de carga de las zonas, separadas por coma"></label>` : ''}
          ${v.pegar ? `<div class="vev-pegar"><textarea data-vev-texto rows="6" placeholder="SKU\tUnidades\tZona (opcional)&#10;240099562\t1\tZ1&#10;900277020\t2\tZ2" aria-label="Pega aquí SKU, unidades y, si hay, la zona desde Excel">${esc(v.texto)}</textarea>
            <div class="row"><button type="button" class="btn primary sm" data-vev="pegar-aplicar">Agregar como grupo</button><button type="button" class="btn quiet sm" data-vev="pegar-abrir">Cancelar</button>
            <span class="small muted">Se suma como un grupo nuevo. Una línea por producto: SKU y unidades.</span></div></div>` : ''}
          ${vacia ? `<div class="empty"><h3>Todavía no hay grupos</h3><p>Sube una o varias plantillas de Excel (cada una es un grupo), pega una lista desde Excel o agrega productos a mano.</p></div>`
            : `<div class="vev-grupos">${v.grupos.map((g, gi) => {
              const abierto = gi === v.sel, un = g.lineas.reduce((a, l) => a + (+l.qty || 0), 0);
              return `<section class="vev-g" data-k="vg-${gi}" data-abierto="${abierto}">
                <div class="vev-g-h"><button type="button" class="btn quiet sm icon vev-g-abrir" data-vev-gsel="${gi}" aria-expanded="${abierto}" aria-label="${abierto ? 'Cerrar' : 'Abrir'} ${esc(g.nombre)}">${ICON.chevronAbajo}</button>
                  <label class="vev-g-num${vevSinNumero(g.nombre) ? ' falta' : ''}"><span>Grupo n.º</span>
                    <input class="vev-g-nombre" value="${esc(vevNumero(g.nombre))}" data-vev-gnombre="${gi}" placeholder="escribe el número" aria-label="Número del grupo" maxlength="40" inputmode="text"></label>
                  <button type="button" class="btn quiet sm icon" data-vev-gquitar="${gi}" aria-label="Quitar el grupo ${esc(g.nombre)}" title="Quitar este grupo">${ICON.x}</button>
                  <div class="vev-g-meta"><span class="small muted num">${fmt(g.lineas.length)} prod. · ${fmt(un)} un.</span>${vevResumenZonas(g)}${vevSinNumero(g.nombre) ? '<span class="tag warn">Falta el número de grupo</span>' : ''}${vevEstadoGrupo(g.nombre)}</div></div>
                ${abierto ? `<div class="vev-g-b">
                  <div class="vev-agregar"><input type="search" data-vev-q value="${esc(v.q)}" placeholder="Agregar producto: SKU o descripción" autocomplete="off" aria-label="Agregar producto">
                    <input type="number" min="1" data-vev-qty value="${esc(v.qty)}" aria-label="Unidades"><input class="vev-zona-in" data-vev-zona value="${esc(v.zona)}" placeholder="Zona" list="vev-zonas" maxlength="6" aria-label="Zona (opcional): Z1, Z2, Z3, Z4, Z4P">
                    <datalist id="vev-zonas">${['Z1', 'Z2', 'Z3', 'Z4', 'Z4P'].map(z => `<option value="${z}">`).join('')}</datalist><button type="button" class="btn sm" data-vev="agregar">${ICON.plus}</button></div>
                  ${g.lineas.length ? `<ul class="vev-lista">${g.lineas.map((l, i) => { const dl = det[vevClave(l)] || {}; return `<li class="${desc.has(l.sku) ? 'sin' : ''}" data-k="vl-${gi}-${esc(vevClave(l))}"><span class="code">${esc(l.sku)}${l.zona ? ` <span class="zona-tag" style="--zc:${esc(dl.color || COLOR_ZONA[l.zona] || '#7F8C8D')}" title="Zona ${esc(l.zona)}">${esc(l.zona)}</span>` : ''}</span>
                    <span class="nom" title="${esc(dl.descripcion || '')}">${desc.has(l.sku) ? '<span class="tag warn">sin medidas</span>' : dl.descripcion ? `${dl.kit ? '<span class="tag info" title="Kit: sus cajas van juntas">kit</span> ' : ''}${esc(String(dl.descripcion || '').replace(l.sku, '').trim())}` : d && d.camiones ? '<span class="tag">kit</span>' : ''}</span>
                    <input class="qty" type="number" min="0" value="${l.qty}" data-vev-cant="${i}" aria-label="Unidades de ${esc(l.sku)}">
                    <button type="button" class="btn quiet sm icon" data-vev-quitar="${i}" aria-label="Quitar ${esc(l.sku)}" title="Quitar">${ICON.x}</button></li>`; }).join('')}</ul>`
                    : `<p class="small muted">Este grupo está vacío: agrega productos o quítalo.</p>`}</div>` : ''}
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
      ${d && d.camiones && d.camiones.length ? `<button type="button" class="btn sm" data-vev="pdf-todos" title="Un PDF por camión, cada uno con sus dos vistas">${ICON.file} PDF por camión</button>
        <button type="button" class="btn sm" data-vev="pdf-actual" title="PDF del camión que estás viendo">PDF este camión</button>
        <a class="btn sm" href="/api/cubicaje-vev/excel" title="Resumen en Excel">Excel</a>` : ''}</div>`;
  if (v.error) return opciones + `<div class="aviso error" role="alert"><div class="aviso-cuerpo">${esc(v.error)}</div></div>`;
  if (!vevLineas().some(l => l.qty > 0)) return opciones + `<div class="panel empty"><h3>Arma la carga para cubicar</h3><p>El camión se arma solo cada vez que cambias la carga.</p></div>`;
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
      <div><b class="num">${fmt(v.grupos.reduce((a, g) => a + g.lineas.length, 0))}</b><span>productos</span></div>${v.grupos.length > 1 ? `<div><b class="num">${fmt(v.grupos.length)}</b><span>grupos</span></div>` : ''}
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
    ${vevGrupos(d)}
    ${vevOrden(d)}
    ${detalleCarga(d, v.cam, false)}`;
}

/* Qué grupo va en qué camión, y los grupos que no caben entero en uno (esos no se cargan) */
function vevGrupos(d){
  if (UI.vev.grupos.length < 2) return '';
  const no = (d.grupos_vev || []).filter(g => !g.cabe), filas = d.grupos_carga || [], camiones = d.camiones || [];
  const por = new Map();
  for (const f of filas) (por.get(f.camion) || por.set(f.camion, []).get(f.camion)).push(f);
  const alerta = no.length ? `<div class="aviso error" role="alert"><div class="aviso-cuerpo"><b>${no.length === 1 ? 'Un grupo no cabe' : `${no.length} grupos no caben`} en un camión y no se ${no.length === 1 ? 'carga' : 'cargan'}:</b>
    ${no.map(g => `${esc(g.grupo)} (${fmt(g.unidades)} un., necesita ${g.camiones_necesarios} camiones)`).join(' · ')}.
    Un grupo no se parte entre camiones: sepáralo en dos plantillas o cámbialo de camión.</div></div>` : '';
  return `<section class="vev-orden vev-asigna" aria-label="Grupos por camión">
    <div class="carga-det-h"><h3>Grupos por camión</h3><span class="small muted">Cada grupo va completo en un camión, en su propio tramo y sin mezclar productos con otro grupo. Del fondo (junto a la cabina) hacia la puerta.</span></div>
    ${alerta}
    ${[...por].map(([cam, fs]) => { const c = camiones.find(x => x.numero === cam) || {};
      return `<div class="vev-asig-cam"><h4 class="vev-cam">${esc(c.tipo || 'Camión')} · n.º ${cam}</h4><ol class="vev-asig">
        ${fs.map(f => `<li><b>${esc(f.grupo)}</b><span class="small muted num">${fmt(f.productos)} prod. · ${fmt(f.unidades)} un.</span><span class="num">${vevMetros(f.desde)} a ${vevMetros(f.hasta)} m del fondo</span></li>`).join('')}</ol></div>`; }).join('')}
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
  const t = ev.target.closest && ev.target.closest('[data-vev], [data-vev-vista], [data-vev-cam], [data-vev-quitar], [data-vev-gsel], [data-vev-gquitar]'); if (!t) return;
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
  if (t.dataset.vevGsel !== undefined){ const i = +t.dataset.vevGsel; v.sel = v.sel === i ? -1 : i; v.q = ''; render(); return; }
  if (t.dataset.vevGquitar !== undefined){
    const i = +t.dataset.vevGquitar, g = v.grupos[i]; if (!g) return;
    v.grupos.splice(i, 1); v.sel = Math.min(v.sel >= i && v.sel > 0 ? v.sel - 1 : v.sel, v.grupos.length - 1); vevPedirCalculo();
    toast(`Grupo «${g.nombre}» quitado`, {texto: 'Deshacer', fn: () => { v.grupos.splice(i, 0, g); v.sel = i; vevPedirCalculo(); }});
    return;
  }
  if (t.dataset.vevQuitar !== undefined){ const g = vevGrupoSel(); if (g){ g.lineas.splice(+t.dataset.vevQuitar, 1); vevPedirCalculo(); } return; }
  if (a === 'agregar') vevAgregar();
  else if (a === 'pegar-abrir'){ v.pegar = !v.pegar; render(); if (v.pegar) setTimeout(() => { const x = document.querySelector('[data-vev-texto]'); if (x) x.focus(); }, 0); }
  else if (a === 'pegar-aplicar'){ const x = document.querySelector('[data-vev-texto]'); vevPegar(x ? x.value : v.texto); }
  else if (a === 'vaciar'){
    const previo = v.grupos, sel = v.sel; v.grupos = []; v.sel = 0; vevPedirCalculo();
    toast('Grupos quitados', {texto: 'Deshacer', fn: () => { v.grupos = previo; v.sel = sel; vevPedirCalculo(); }});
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
    const g = vevGrupoSel(), l = g && g.lineas[+i.dataset.vevCant]; if (!l) return;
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
  else if (i.dataset.vevGnombre !== undefined){
    const gi = +i.dataset.vevGnombre, g = UI.vev.grupos[gi]; if (!g) return;
    const pedido = vevNombreDe(i.value), n = vevNombreLibre(pedido, gi);
    if (n !== pedido) toast(`Ya hay un «${pedido}»: este quedó como «${n}».`);
    if (n !== g.nombre){ g.nombre = n; vevPedirCalculo(); } else render();
  }
});
