/* Pedido DTC / Fulfillment (PARIS MKP): cada planilla que se sube es un pedido, con su fecha, su referencia y su cubicaje.
   La planilla trae solo SKU y cantidad (se leen por el nombre de la columna); lote, almacenes, centro e interlocutor son fijos de PARIS MKP.
   Cada pedido se cubica al subirlo y, en SAP, crea el pedido de traslado (ME21N), su entrega (VL10B), el interlocutor (VL02N) y el grupo (VL06).
   Siempre se parte con un ENSAYO: recorre las pantallas de SAP y sale sin grabar.
   Parte de la interfaz de Trazabilidad Order Desk. */

const FF_ETAPAS = [['pedido', 'Pedido de traslado (ME21N)'], ['entrega', 'Entrega (VL10B)'], ['interlocutor', 'Interlocutor (VL02N)'], ['grupo', 'Grupo (VL06)']];
const FF_FIJOS = [['Cliente', 'PARIS MKP'], ['Lote', 'LOTE1'], ['Almacén procedencia', 'EC01'], ['Almacén destino', 'MKPA'], ['Centro', 'CE02'], ['Interlocutor', 'AG · PTC02']];
const FF_SIGUIENTE = {'': 'pedido', pedido: 'entrega', entrega: 'interlocutor', interlocutor: 'grupo'};      // la etapa que sigue a la última que terminó bien
UI.ff = {pedidos: [], abierto: null, seq: 0, leyendo: false, error: '', hist: {lista: [], cargado: false, cargando: false, q: '', error: ''}};

const ffPedido = id => UI.ff.pedidos.find(p => p.id === id);
const ffUnidades = p => p.pedido.lineas.reduce((a, l) => a + (+l.qty || 0), 0);
/* El cubicaje de un pedido en una línea, para el historial: «1 Rampla 53 · 61,0 %» */
function ffCubTexto(p){
  const c = p.cub; if (!c || !(c.camiones || []).length) return '';
  const tipos = {}; c.camiones.forEach(x => { tipos[x.tipo] = (tipos[x.tipo] || 0) + 1; });
  const ocup = Math.max(0, ...(c.filas || []).map(f => f.ocup_acum || 0));
  return `${Object.entries(tipos).map(([t, n]) => `${n} ${t}`).join(' + ')} · ${pctCub(ocup)}`;
}
const ffEnCurso = () => !!(UI.job && UI.job.estado === 'en_curso');
/* Lo que falta para crear en SAP: la fecha y la referencia (las ingresa quien carga el pedido), y los números de lo que ya existe al retomar */
function ffFalta(p){
  if (p.terminado) return 'Pedido completo: ya está creado en SAP';          // otro clic crearía todo de nuevo
  if (p.errores.length) return 'Corrige la planilla';
  if (p.desde === 'pedido' && !p.fecha) return 'Falta la fecha del pedido';
  if (['pedido', 'grupo'].includes(p.desde) && !p.referencia.trim()) return 'Falta la referencia';
  if (p.desde === 'entrega' && !p.pedidoSap) return 'Falta el N° del pedido de traslado';
  if (['interlocutor', 'grupo'].includes(p.desde) && !p.entrega) return 'Falta el N° de la entrega';
  return '';
}
const ffPuede = p => !ffFalta(p) && !ffEnCurso() && !p.sapCorriendo;

function ffResumenCub(p){
  if (p.cubCalc) return `<span class="small muted"><i class="job-spin" aria-hidden="true"></i> Cubicando…</span>`;
  if (p.cubError) return `<span class="tag err">No se pudo cubicar</span> <span class="small">${esc(p.cubError)}</span>`;
  const c = p.cub; if (!c) return '';
  const cams = c.camiones || [], ocup = {};
  (c.filas || []).forEach(f => { ocup[f.camion] = Math.max(ocup[f.camion] || 0, f.ocup_acum || 0); });
  const tipos = {}; cams.forEach(x => { tipos[x.tipo] = (tipos[x.tipo] || 0) + 1; });
  const sin = [...new Set([...(c.desconocidos || []), ...(c.sin_medidas || [])])];
  return `<div class="row tight">
      <span class="tag ok">${Object.entries(tipos).map(([t, n]) => `<b>${n}</b> ${esc(t)}`).join(' + ')}</span>
      ${cams.map(x => `<span class="tag" title="${esc(x.tipo)}">${esc(x.tipo)} ${fmt(x.numero)}: <b class="num">${pctCub(ocup[x.numero] || 0)}</b></span>`).join('')}
      <button type="button" class="btn quiet sm" data-ff="ver3d" aria-pressed="${UI.ff.abierto === p.id}">${UI.ff.abierto === p.id ? 'Ocultar 3D' : 'Ver en 3D'}</button>
      <button type="button" class="btn sm" data-ff="pdf" title="Un PDF por camión, listo para operaciones">${ICON.file} Descargar PDF</button></div>
    ${sin.length ? `<p class="small" style="margin:6px 0 0"><span class="tag warn">Sin medidas</span> ${sin.map(esc).join(', ')}: no entran al cubicaje (agrégalos a la Base de Medidas).</p>` : ''}`;
}

/* Aviso sobre el 3D cuando hay ajustes a mano, con la salida: volver a lo que sugiere el motor (el contenedor siempre existe: no mueve al visor) */
function ffAvisoAjustado(p){
  const a = p.cub && p.cub.ajustado, slot = h => `<div data-k="aviso-aj-ff-${esc(p.id)}">${h}</div>`;
  if (!a) return slot('');
  return slot(`<div class="aviso info" role="status"><div class="aviso-cuerpo"><b>Ajustado a mano en el 3D.</b>
    <span class="small">${fmt(a.cajas_ahora)} cajas ahora${a.cajas_antes !== a.cajas_ahora ? ` (el motor había sugerido ${fmt(a.cajas_antes)})` : ''}. Lo que lleva cada camión, el PDF y el reparto salen de lo que dejaste en el 3D.</span></div>
    <button type="button" class="btn sm" data-ff="volver" title="Descarta tus ajustes y deja lo que sugiere el motor">Volver a la sugerencia</button></div>`);
}

/* Qué lleva cada camión (productos y unidades), tal como lo cubicó el motor */
function ffCargaPorCamion(p){
  const cams = (p.cub && p.cub.carga_por_camion) || [], ocup = {};
  ((p.cub && p.cub.filas) || []).forEach(f => { ocup[f.camion] = Math.max(ocup[f.camion] || 0, f.ocup_acum || 0); });
  const det = (p.cub && p.cub.detalle_lineas) || {};
  return cams.map(c => `<div class="ff-cam" data-k="ffc-${esc(p.id)}-${esc(c.camion)}"><p class="small" style="margin:8px 0 4px"><b>${esc(c.tipo)} ${fmt(c.camion)}</b> · ocupación <b class="num">${pctCub(ocup[c.camion] || 0)}</b> · ${fmt(c.unidades)} un.${c.kilos ? ` · ${fmt(c.kilos)} kg` : ''}</p>
    <div class="tabla-larga"><table class="tbl"><thead><tr><th>SKU</th><th>Descripción</th><th class="n">Unidades</th></tr></thead><tbody>${(c.lineas || []).map(l =>
      `<tr><td class="code">${esc(l.sku)}</td><td>${esc(String((det[l.sku] || {}).descripcion || l.descripcion || '').replace(l.sku, '').trim())}</td><td class="n">${fmt(l.unidades)}</td></tr>`).join('')}</tbody></table></div></div>`).join('');
}

/* Dos secciones que se abren y se cierran, como botones: el cubicaje (resumen y 3D) y los productos con sus cantidades */
function ffSecciones(p){
  const c = p.cub, total = ffUnidades(p);
  const resumenCub = p.cubCalc ? 'cubicando…' : p.cubError ? 'sin cubicaje' : ffCubTexto(p);
  const desc = (c && c.detalle_lineas) || {};
  return `<div class="ff-secs">
    <details class="ff-sec" data-k="ffsec-cub-${esc(p.id)}" open><summary><b>Cubicaje</b><span class="small muted">${esc(resumenCub)}</span></summary>
      <div class="ff-sec-c"><div class="ff-cub" aria-live="polite">${ffResumenCub(p)}</div>${ffAvisoAjustado(p)}${ffVisor(p)}
        ${p.cub && p.cub.visor_vivo && UI.ff.abierto === p.id ? '<p class="small muted" style="margin:0">Doble clic en una caja para elegirla: se puede mover, girar (R) y acostar (T / V). Lo que cambies se guarda solo.</p>' : ''}</div></details>
    <details class="ff-sec" data-k="ffsec-prod-${esc(p.id)}"><summary><b>Productos y cantidades</b><span class="small muted">${fmt(p.pedido.lineas.length)} productos · ${fmt(total)} unidades</span></summary>
      <div class="ff-sec-c"><div class="tabla-larga"><table class="tbl"><thead><tr><th>SKU</th><th>Descripción</th><th class="n">Cantidad</th><th>Lote</th><th>Almacén procedencia</th><th>Almacén destino</th></tr></thead>
        <tbody>${p.pedido.lineas.map((l, i) => `<tr data-k="ffl-${esc(p.id)}-${i}"><td class="code">${esc(l.sku)}</td><td>${esc(String((desc[l.sku] || {}).descripcion || '').replace(l.sku, '').trim())}</td><td class="n">${fmt(l.qty)}</td><td>${esc(l.lote)}</td><td>${esc(l.almacen_origen)}</td><td>${esc(l.almacen_destino)}</td></tr>`).join('')}</tbody></table></div>
        ${c && (c.carga_por_camion || []).length > 1 ? `<p class="small muted" style="margin:10px 0 0">Cómo quedó repartido en los camiones:</p>${ffCargaPorCamion(p)}` : ''}</div></details></div>`;
}

function ffVisor(p){
  if (UI.ff.abierto !== p.id || !p.cub || !p.cub.visor_vivo) return '';
  const cams = (p.cub.camiones || []);
  return `<div class="ff-3d" data-k="ff3d-${esc(p.id)}">
    ${cams.length > 1 ? `<div class="row tight">${cams.map((x, i) => `<button type="button" class="btn sm ${(p.cam || 0) === i ? 'primary' : 'quiet'}" data-ff="cam" data-i="${i}">${esc(x.tipo)} ${fmt(x.numero)}</button>`).join('')}</div>` : ''}
    <div class="visor-caja"><iframe data-k="visor-ff-${esc(p.id)}" data-visor="ff:${esc(p.id)}" src="${esc(p.cub.visor_vivo)}#solo3d" title="Visor 3D del pedido ${esc(p.archivo)}"></iframe>
      ${herramientasVisor(p.cub.visor_json)}</div></div>`;
}

function ffTarjeta(p, n){
  const resultado = p.resultado ? `<div class="ff-res"><div class="row tight"><span class="tag ${p.resultado.ensayo ? 'info' : 'ok'}">${p.resultado.ensayo ? 'Ensayo (no se grabó nada)' : 'Hecho en SAP'}</span>
      ${[['Pedido de traslado', p.resultado.pedido_sap], ['Entrega', p.resultado.entrega], ['Grupo', p.resultado.grupo]].filter(x => x[1]).map(x => `<span class="tag ok"><b>${x[0]}</b> ${esc(x[1])}</span>`).join('')}</div>
      <p class="small" style="margin:6px 0 0">${esc(p.resultado.mensaje || '')}</p>
      ${(p.resultado.incidencias || []).length ? `<details open><summary class="small">SAP avisó de esto</summary><ul class="small">${p.resultado.incidencias.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>` : ''}
      ${(p.resultado.pasos || []).length ? `<details><summary class="small muted">Ver pasos</summary><ul class="small">${p.resultado.pasos.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>` : ''}</div>` : '';
  const falta = ffFalta(p);
  return `<section class="panel ff-ped" data-k="ffp-${esc(p.id)}" data-ff-id="${esc(p.id)}" aria-label="Pedido ${n}">
    <div class="panel-h"><h2>Pedido ${n}</h2><span class="small muted">${esc(p.archivo)} · ${fmt(p.pedido.lineas.length)} productos · ${fmt(ffUnidades(p))} unidades</span><span class="spacer"></span>
      <button type="button" class="btn quiet sm" data-ff="quitar" ${p.sapCorriendo ? 'disabled' : ''}>Quitar</button></div>
    <div class="panel-b stack">
      <div class="fgrid">
        <label class="f">Fecha del pedido<input type="date" data-ff-fecha value="${esc(p.fecha)}"></label>
        <label class="f">Referencia (texto del grupo)<input type="text" data-ff-ref value="${esc(p.referencia)}" placeholder="PFULL MKP00004633 23.12 14:30" autocomplete="off" maxlength="60"></label>
        <label class="f">Vehículo del cubicaje<select data-ff-veh><option value="rampla" ${p.vehiculo === 'rampla' ? 'selected' : ''}>Rampla 53</option><option value="camion50" ${p.vehiculo === 'camion50' ? 'selected' : ''}>Camión 50</option></select></label>
      </div>
      ${p.errores.length ? `<div><span class="tag err">Corrige la planilla</span><ul class="small" style="margin:6px 0 0">${p.errores.map(e => `<li>${esc(e)}</li>`).join('')}</ul></div>` : ''}
      ${p.avisos.length ? `<div><span class="tag warn">Ojo</span> <span class="small">${p.avisos.map(esc).join(' · ')}</span></div>` : ''}
      ${ffSecciones(p)}
      <div class="ff-sap">${p.historialId ? `<p class="small muted" style="margin:0 0 8px">Este pedido ya tiene registro en el historial: lo que falte se completa en el mismo registro.</p>` : ''}<div class="fgrid">
        <label class="f">Crear en SAP desde<select data-ff-desde>${FF_ETAPAS.map(([k, t]) => `<option value="${k}" ${p.desde === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
        ${p.desde === 'entrega' ? `<label class="f">N° del pedido de traslado<input data-ff-po value="${esc(p.pedidoSap)}" placeholder="6000288360" autocomplete="off"></label>` : ''}
        ${['interlocutor', 'grupo'].includes(p.desde) ? `<label class="f">N° de la entrega<input data-ff-entrega value="${esc(p.entrega)}" placeholder="8705817265" autocomplete="off"></label>` : ''}</div>
        <div class="row"><button type="button" class="btn primary" data-ff="ensayo" ${ffPuede(p) ? '' : 'disabled'}>Ensayo (no graba)</button>
          <button type="button" class="btn" data-ff="crear" ${ffPuede(p) ? '' : 'disabled'}>Crear en SAP</button>
          <span class="small muted" data-ff-falta>${esc(falta)}</span></div></div>
      ${p.error ? `<div><span class="tag err">No se pudo</span> ${esc(p.error)}</div>` : ''}${resultado}
    </div></section>`;
}

const ffFechaHora = iso => { const d = new Date(iso + 'Z'); return isNaN(d) ? iso : d.toLocaleString('es-CL', {day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit'}); };
const FF_ESTADO = {completo: ['ok', 'Completo'], parcial: ['warn', 'Parcial'], en_curso: ['info', 'En curso']};
function ffHistorialHtml(){
  const h = UI.ff.hist, q = h.q.trim().toLowerCase();
  const filas = h.lista.filter(x => !q || [x.referencia, x.archivo, x.pedido_sap, x.entrega, x.grupo, x.usuario].some(v => String(v || '').toLowerCase().includes(q)));
  const fila = x => {
    const [tag, txt] = FF_ESTADO[x.estado] || ['', x.estado], pendiente = x.estado === 'parcial';
    return `<tr data-k="ffh-${x.id}"><td class="small">${esc(ffFechaHora(x.creado))}<br><span class="muted">${esc(x.usuario || '')}</span></td>
      <td>${esc(x.referencia || '—')}<br><span class="small muted">${esc(x.archivo)}${x.fecha ? ' · pedido del ' + esc(x.fecha) : ''}</span></td>
      <td class="small">${fmt(x.productos)} prod. · ${fmt(x.unidades)} un.${x.cubicaje ? `<br><span class="muted">${esc(x.cubicaje)}</span>` : ''}</td>
      <td class="code">${esc(x.pedido_sap) || '—'}</td><td class="code">${esc(x.entrega) || '—'}</td><td class="code">${esc(x.grupo) || '—'}</td>
      <td><span class="tag ${tag}">${txt}</span>${pendiente && x.mensaje ? `<br><span class="small muted">${esc(x.mensaje)}</span>` : ''}</td>
      <td class="ff-acc">${pendiente ? `<button type="button" class="btn sm" data-ffh="retomar" data-id="${x.id}" title="Sigue desde la etapa que falló, sin crear de nuevo lo que ya existe">Retomar</button>
        <button type="button" class="btn quiet sm" data-ffh="quitar" data-id="${x.id}" title="Sácalo del historial (por ejemplo, si lo borraste en SAP)">Quitar</button>`
        : `<button type="button" class="btn quiet sm" data-ffh="retomar" data-id="${x.id}" title="Abre el pedido con su cubicaje, sus productos y el PDF">Abrir</button>`}</td></tr>`;
  };
  return `<section class="panel" aria-label="Historial" data-k="ff-historial"><div class="panel-h"><h2>Historial</h2>
      <span class="small muted num">${fmt(h.lista.length)} ${h.lista.length === 1 ? 'registro' : 'registros'}</span><span class="spacer"></span>
      <input type="search" class="ff-filtro" data-ffh-q value="${esc(h.q)}" placeholder="Buscar referencia, pedido, entrega, grupo…" aria-label="Buscar en el historial">
      <button type="button" class="btn quiet sm" data-ffh="recargar">Actualizar</button></div>
    ${h.error ? `<div class="panel-b"><span class="tag err">No se pudo</span> ${esc(h.error)}</div>` : ''}
    ${h.cargando && !h.cargado ? `<div class="panel-b"><span class="skel" style="width:60%"></span></div>`
      : !filas.length ? `<div class="panel-b small muted">${h.lista.length ? 'Nada coincide con la búsqueda.' : 'Aún no se ha creado ningún pedido en SAP desde aquí.'}</div>`
      : `<div class="tabla-larga"><table class="tbl"><thead><tr><th>Creado</th><th>Referencia</th><th>Carga</th><th>Pedido SAP</th><th>Entrega</th><th>Grupo</th><th>Estado</th><th></th></tr></thead>
        <tbody>${filas.map(fila).join('')}</tbody></table></div>`}</section>`;
}
async function ffHistorial(){
  const h = UI.ff.hist; if (h.cargando) return;
  h.cargando = true; h.error = '';
  try { h.lista = await api('GET', '/fulfillment/historial?limite=150'); h.cargado = true; }
  catch(e){ h.error = e.message; h.cargado = true; }
  h.cargando = false; render();
}
/* Un pedido a medias vuelve a la pantalla con su fecha, su referencia y sus números, listo para seguir desde la etapa que falló */
async function ffRetomar(id){
  let d; try { d = await api('GET', '/fulfillment/historial/' + id); } catch(e){ return toast(e.message); }
  const f = UI.ff;
  if (f.pedidos.some(x => x.historialId === d.id)){ toast('Ese pedido ya está en pantalla'); return; }
  const iso = /^(\d{2})\.(\d{2})\.(\d{4})$/.exec(d.fecha || '');
  const p = {id: 'p' + Date.now().toString(36) + (++f.seq), archivo: d.archivo || 'historial', pedido: d.pedido, errores: [], avisos: [],
    fecha: iso ? `${iso[3]}-${iso[2]}-${iso[1]}` : '', referencia: d.referencia || '', vehiculo: d.vehiculo === 'camion50' ? 'camion50' : 'rampla', cub: null, cubCalc: false,
    cubError: '', cam: 0, desde: FF_SIGUIENTE[d.etapa] || 'grupo', pedidoSap: d.pedido_sap, entrega: d.entrega, resultado: null, error: '', sapCorriendo: false, historialId: d.id,
    terminado: d.estado === 'completo'};                       // un pedido completo se abre para ver su cubicaje y bajar el PDF; no se vuelve a crear
  f.pedidos.push(p); render();
  ffCubicar(p);
  toast(p.terminado ? 'Pedido abierto con su cubicaje' : 'Pedido retomado: sigue desde la etapa que faltaba');
}
function vistaFulfillment(){
  const f = UI.ff;
  if (!f.hist.cargado && !f.hist.cargando) setTimeout(ffHistorial, 0);
  return `<div class="vev ff" data-k="fulfillment">
    <div class="vev-cab"><div><h1>Pedido DTC</h1>
      <p class="small muted">Sube una planilla por pedido (SKU y cantidad). Cada pedido lleva su fecha, su referencia y su cubicaje; en SAP crea el pedido de traslado, su entrega, el interlocutor y el grupo de transporte.</p></div></div>
    <section class="panel"><div class="panel-b stack">
      <div class="row">
        <label class="btn primary" title="Una planilla Excel por pedido; puedes elegir varias a la vez">${ICON.file} ${f.leyendo ? 'Leyendo…' : 'Subir pedidos'}<input type="file" accept=".xlsx,.xlsm,.xls,.csv" multiple data-ff-archivo hidden></label>
        <a class="btn quiet" href="/api/fulfillment/plantilla">Descargar planilla</a></div>
      <dl class="ff-datos">${FF_FIJOS.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl></div></section>
    ${f.error ? `<div class="panel"><div class="panel-b"><span class="tag err">No se pudo</span> ${esc(f.error)}</div></div>` : ''}
    ${f.pedidos.map((p, i) => ffTarjeta(p, i + 1)).join('')}
    ${f.pedidos.length ? '' : `<div class="panel empty"><h3>Aún no hay pedidos</h3><p>Sube la planilla de un pedido para cubicarlo y crearlo en SAP.</p></div>`}
    ${ffHistorialHtml()}</div>`;
}

async function ffLeer(archivos){
  const f = UI.ff, lista = [...(archivos || [])]; if (!lista.length) return;
  f.leyendo = true; f.error = ''; render();
  for (const archivo of lista){
    try {
      const fd = new FormData(); fd.append('file', archivo);
      const r = await fetch('/api/fulfillment/leer', {method: 'POST', body: fd, headers: cab()});
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'No se pudo leer el archivo.');
      const p = {id: 'p' + Date.now().toString(36) + (++f.seq), archivo: archivo.name, pedido: d.pedido, errores: d.errores || [], avisos: d.avisos || [],
        fecha: '', referencia: '', vehiculo: 'rampla', cub: null, cubCalc: false, cubError: '', cam: 0, desde: 'pedido', pedidoSap: d.pedido_sap || '', entrega: d.entrega || '',
        resultado: null, error: '', sapCorriendo: false};
      f.pedidos.push(p);
      if (!p.errores.length && p.pedido.lineas.length) ffCubicar(p);
    } catch(e){ f.error = `${archivo.name}: ${e.message === 'Failed to fetch' ? 'Sin conexión con el servidor. Revisa que run.bat siga abierto.' : e.message}`; }
  }
  f.leyendo = false; render();
  toast(`${fmt(f.pedidos.length)} ${f.pedidos.length === 1 ? 'pedido cargado' : 'pedidos cargados'}`);
}

let _ffGen = 0;
async function ffCubicar(p){
  const gen = p.gen = ++_ffGen;
  p.cubCalc = true; p.cubError = ''; render();
  try {
    const d = await api('POST', '/fulfillment/cubicaje', {id: p.id, vista: p.vehiculo, lineas: p.pedido.lineas.map(l => ({sku: l.sku, qty: l.qty}))});
    if (p.gen === gen && ffPedido(p.id)){ p.cub = d; p.cam = 0; if (!UI.ff.abierto) UI.ff.abierto = p.id; }
  } catch(e){ if (p.gen === gen) p.cubError = e.message; }
  if (p.gen === gen) p.cubCalc = false;
  render();
}

/* El PDF lo arma el visor 3D (un archivo por camión). Si el 3D de este pedido no está abierto, se abre, se espera a que cargue y se pide el PDF. */
async function ffPdf(p){
  if (!p.cub || !(p.cub.camiones || []).length){ toast('Este pedido todavía no tiene cubicaje'); return; }
  const nom = 'DTC ' + (p.referencia.trim() || p.archivo.replace(/\.[^.]+$/, ''));        // el PDF dice a qué pedido corresponde
  try { const j = JSON.parse(p.cub.visor_json); if (j.pedido !== nom){ j.pedido = nom; p.cub.visor_json = JSON.stringify(j); } } catch(e){ /* sin datos del visor: se exporta como viene */ }
  UI.ff.abierto = p.id;
  const sec = document.querySelector(`[data-k="ffsec-cub-${CSS.escape(p.id)}"]`); if (sec) sec.open = true;
  render();
  for (let i = 0; i < 100; i++){                                       // hasta 10 s a que el 3D cargue y reciba los datos
    const f = Visor.frames().find(x => x.dataset.visor === 'ff:' + p.id);
    if (f && Visor.listos.has(f) && Visor.enviado.get(f) === p.cub.visor_json){
      const n = p.cub.camiones.length;
      toast(n > 1 ? `Se descargarán ${n} PDF, uno por camión. Si el navegador pregunta, permite las descargas múltiples.` : 'Generando el PDF…');
      Visor.mandar({tipo: 'od-visor-pdf', soloActual: false}, f);
      return;
    }
    await new Promise(r => setTimeout(r, 100));
  }
  toast('El 3D no terminó de cargar: inténtalo de nuevo en un momento.');
}

async function ffEjecutar(p, ensayo){
  if (!ffPuede(p)) return;
  if (!ensayo){
    const r = await preguntar({titulo: 'Crear en SAP', ok: 'Crear en SAP', peligro: true,
      texto: `Esto <b>graba en SAP</b> (${p.desde === 'pedido' ? `un pedido de traslado con ${p.pedido.lineas.length} líneas, su entrega y su grupo` : 'las etapas desde «' + FF_ETAPAS.find(x => x[0] === p.desde)[1] + '»'}) y no se puede deshacer. ¿Hiciste antes el ensayo?`});
    if (!r) return toast('Cancelado');
  }
  p.error = ''; p.resultado = null; p.sapCorriendo = true;
  const pedido = {...p.pedido, fecha: p.fecha, descripcion: p.referencia.trim()};
  try {
    UI.job = await api('POST', '/sap/fulfillment', {pedido, ensayo, desde: p.desde, pedido_sap: p.pedidoSap, entrega: p.entrega,
      archivo: p.archivo, vehiculo: p.vehiculo, cubicaje: ffCubTexto(p), historial_id: p.historialId || ''});
    if (UI.job.historial_id) p.historialId = UI.job.historial_id;
    render();
  }
  catch(e){ p.error = e.message; p.sapCorriendo = false; render(); return; }
  await seguirJob();
  p.sapCorriendo = false;
  if (UI.job && UI.job.estado === 'ok'){
    p.resultado = UI.job.datos || {ensayo, mensaje: 'Listo.'};
    if (!ensayo){
      if (p.resultado.pedido_sap) p.pedidoSap = p.resultado.pedido_sap;
      if (p.resultado.entrega) p.entrega = p.resultado.entrega;
      p.terminado = p.resultado.etapa === 'grupo';
    }
    Avisos.agregar('ok', ensayo ? 'Ensayo de pedido DTC terminado' : 'Pedido DTC creado en SAP', p.resultado.mensaje || '');
  } else if (UI.job){
    p.error = UI.job.error || 'SAP no terminó el proceso.';
    Avisos.agregar('error', 'Pedido DTC: se detuvo', p.error);
    if (!ensayo && p.historialId){                           // lo que alcanzó a crear quedó guardado: la tarjeta sigue desde ahí
      try {
        const d = await api('GET', '/fulfillment/historial/' + p.historialId);
        p.pedidoSap = d.pedido_sap || p.pedidoSap; p.entrega = d.entrega || p.entrega; p.desde = FF_SIGUIENTE[d.etapa] || p.desde;
      } catch(e){ p.historialId = ''; }                      // sin registro (no se creó nada): se parte de cero
    }
  }
  if (!ensayo) ffHistorial();
  render();
}

function ffQuitar(p){
  UI.ff.pedidos = UI.ff.pedidos.filter(x => x.id !== p.id);
  if (UI.ff.abierto === p.id) UI.ff.abierto = (UI.ff.pedidos.find(x => x.cub) || {}).id || null;
  api('DELETE', '/fulfillment/cubicaje/' + encodeURIComponent(p.id)).catch(() => {});      // el cubicaje guardado ya no hace falta
  render();
}

document.addEventListener('click', ev => {
  if (UI.view !== 'fulfillment') return;
  const t = ev.target.closest && ev.target.closest('[data-ff]'); if (!t) return;
  const card = t.closest('[data-ff-id]'), p = card && ffPedido(card.dataset.ffId); if (!p) return;
  const a = t.dataset.ff;
  if (a === 'ensayo') ffEjecutar(p, true);
  else if (a === 'crear') ffEjecutar(p, false);
  else if (a === 'quitar') ffQuitar(p);
  else if (a === 'pdf') ffPdf(p);
  else if (a === 'volver'){ Visor.esperarGuardado('ff:' + p.id).then(() => ffCubicar(p)); }
  else if (a === 'ver3d'){ UI.ff.abierto = UI.ff.abierto === p.id ? null : p.id; render(); }
  else if (a === 'cam'){ p.cam = +t.dataset.i; Visor.camion(p.cam, Visor.frames().find(x => x.dataset.visor === 'ff:' + p.id)); render(); }
});
document.addEventListener('change', ev => {
  const i = ev.target; if (UI.view !== 'fulfillment' || !i.dataset) return;
  if (i.dataset.ffArchivo !== undefined){ ffLeer(i.files); i.value = ''; return; }
  const card = i.closest('[data-ff-id]'), p = card && ffPedido(card.dataset.ffId); if (!p) return;
  if (i.dataset.ffDesde !== undefined){ p.desde = i.value; render(); }
  else if (i.dataset.ffVeh !== undefined){
    if (p.cub && p.cub.ajustado){
      preguntar({titulo: 'Cambiar de camión', ok: 'Cubicar de nuevo', peligro: true,
        texto: 'Este pedido tiene ajustes hechos a mano en el 3D. Para verlo en otro tipo de camión hay que armarlo de nuevo y se pierden.'}).then(r => {
        if (r){ p.vehiculo = i.value; if (!p.errores.length) ffCubicar(p); } else render();        // sin confirmar, el selector vuelve a lo que estaba
      });
      return;
    }
    p.vehiculo = i.value; if (!p.errores.length) ffCubicar(p);
  }
});
document.addEventListener('input', ev => {
  const i = ev.target; if (UI.view !== 'fulfillment' || !i.dataset) return;
  const card = i.closest('[data-ff-id]'), p = card && ffPedido(card.dataset.ffId); if (!p) return;
  if (i.dataset.ffFecha !== undefined) p.fecha = i.value;
  else if (i.dataset.ffRef !== undefined) p.referencia = i.value;
  else if (i.dataset.ffPo !== undefined) p.pedidoSap = i.value.trim();
  else if (i.dataset.ffEntrega !== undefined) p.entrega = i.value.trim();
  else return;
  const ok = ffPuede(p);                                      // sin redibujar: solo los botones y el aviso de lo que falta de ESTE pedido
  card.querySelectorAll('[data-ff="ensayo"], [data-ff="crear"]').forEach(b => { b.disabled = !ok; });
  const falta = card.querySelector('[data-ff-falta]'); if (falta) falta.textContent = ffFalta(p);
});

document.addEventListener('click', async ev => {
  if (UI.view !== 'fulfillment') return;
  const b = ev.target.closest && ev.target.closest('[data-ffh]'); if (!b) return;
  const a = b.dataset.ffh;
  if (a === 'recargar') ffHistorial();
  else if (a === 'retomar') ffRetomar(+b.dataset.id);
  else if (a === 'quitar'){
    const r = await preguntar({titulo: 'Quitar del historial', ok: 'Quitar', peligro: true,
      texto: 'Esto solo lo saca de esta lista; <b>no borra nada en SAP</b>. Úsalo si ya lo borraste en SAP o no lo vas a retomar.'});
    if (!r) return;
    try { await api('DELETE', '/fulfillment/historial/' + b.dataset.id); UI.ff.pedidos.forEach(p => { if (String(p.historialId) === b.dataset.id) p.historialId = ''; }); ffHistorial(); }
    catch(e){ toast(e.message); }
  }
});
document.addEventListener('input', ev => {
  const i = ev.target; if (UI.view !== 'fulfillment' || !i.dataset || i.dataset.ffhQ === undefined) return;
  UI.ff.hist.q = i.value; render();
});
