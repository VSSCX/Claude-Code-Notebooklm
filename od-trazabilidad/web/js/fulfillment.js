/* Pedidos Fulfillment: sube la plantilla (se lee por encabezado, sin celdas fijas) y crea en SAP el pedido de traslado (ME21N),
   su entrega (VL10B), el interlocutor de la entrega (VL02N) y el grupo de transporte (VL06).
   Siempre se parte con un ENSAYO: recorre las pantallas de SAP y sale sin grabar.
   Parte de la interfaz de Trazabilidad Order Desk. */

const FF_ETAPAS = [['pedido', 'Pedido de traslado (ME21N)'], ['entrega', 'Entrega (VL10B)'], ['interlocutor', 'Interlocutor (VL02N)'], ['grupo', 'Grupo (VL06)']];
UI.ff = {pedido: null, errores: [], avisos: [], lectura: null, archivo: '', leyendo: false, desde: 'pedido', pedidoSap: '', entrega: '', resultado: null, error: ''};

const ffCampos = [['tipo_pedido', 'Tipo pedido'], ['centro_suministrador', 'Centro suministrador'], ['org_compras', 'Org. compras'], ['grupo_compras', 'Grupo compras'],
  ['sociedad', 'Sociedad'], ['interlocutor_funcion', 'Función interlocutor'], ['interlocutor_codigo', 'Interlocutor'], ['descripcion', 'Descripción del grupo'],
  ['almacen_grupo', 'Almacén del grupo']];

function ffPuedeCrear(){
  const f = UI.ff;
  return !!f.pedido && !f.leyendo && !(UI.job && UI.job.estado === 'en_curso') && (f.desde !== 'pedido' || !f.errores.length)
    && (f.desde !== 'entrega' || f.pedidoSap) && (!['interlocutor', 'grupo'].includes(f.desde) || f.entrega);
}

function vistaFulfillment(){
  const f = UI.ff, p = f.pedido;
  const resultado = f.resultado ? `<section class="panel" aria-label="Resultado"><div class="panel-h"><h2>Resultado</h2><span class="spacer"></span>
      <span class="tag ${f.resultado.ensayo ? 'info' : 'ok'}">${f.resultado.ensayo ? 'Ensayo (no se grabó nada)' : 'Hecho en SAP'}</span></div>
    <div class="panel-b stack">
      <p style="margin:0">${esc(f.resultado.mensaje || '')}</p>
      <div class="row tight">${[['Pedido de traslado', f.resultado.pedido_sap], ['Entrega', f.resultado.entrega], ['Grupo', f.resultado.grupo]].filter(x => x[1]).map(x =>
        `<span class="tag ok"><b>${x[0]}</b> ${esc(x[1])}</span>`).join('') || '<span class="muted small">Sin números nuevos.</span>'}</div>
      ${(f.resultado.incidencias || []).length ? `<details open><summary class="small">SAP avisó de esto</summary><ul class="small">${f.resultado.incidencias.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>` : ''}
      ${(f.resultado.pasos || []).length ? `<details><summary class="small muted">Ver pasos</summary><ul class="small">${f.resultado.pasos.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>` : ''}
    </div></section>` : '';
  const error = f.error ? `<div class="panel"><div class="panel-b"><span class="tag err">No se pudo</span> ${esc(f.error)}</div></div>` : '';
  const datos = p ? `<section class="panel" aria-label="Datos del pedido"><div class="panel-h"><h2>Datos del pedido</h2><span class="spacer"></span><span class="small muted">${esc(f.archivo)}</span></div>
      <div class="panel-b"><dl class="ff-datos">${ffCampos.map(([k, t]) => `<div><dt>${t}</dt><dd>${esc(p[k] || '—')}</dd></div>`).join('')}</dl></div></section>
    <section class="panel" aria-label="Líneas"><div class="panel-h"><h2>Líneas</h2><span class="small muted num">${fmt(p.lineas.length)} productos · ${fmt(p.lineas.reduce((a, l) => a + (+l.qty || 0), 0))} unidades</span></div>
      <div class="tabla-larga"><table class="tbl"><thead><tr><th>SKU</th><th class="n">Cantidad</th><th>Lote</th><th>Fecha</th><th>Almacén origen</th><th>Centro</th><th>Almacén destino</th></tr></thead>
        <tbody>${p.lineas.map((l, i) => `<tr data-k="ffl-${i}"><td class="code">${esc(l.sku)}</td><td class="n">${fmt(l.qty)}</td><td>${esc(l.lote)}</td><td>${esc(l.fecha)}</td><td>${esc(l.almacen_origen)}</td><td>${esc(l.centro)}</td><td>${esc(l.almacen_destino)}</td></tr>`).join('')}</tbody></table></div></section>` : '';
  const avisos = (f.errores.length ? `<div class="panel"><div class="panel-b stack"><b><span class="tag err">Corrige la plantilla</span></b><ul class="small" style="margin:0">${f.errores.map(e => `<li>${esc(e)}</li>`).join('')}</ul></div></div>` : '')
    + (f.avisos.length ? `<div class="panel"><div class="panel-b"><span class="tag warn">Ojo</span> <span class="small">${f.avisos.map(esc).join(' · ')}</span></div></div>` : '');
  const accion = p ? `<section class="panel" aria-label="Crear en SAP"><div class="panel-h"><h2>Crear en SAP</h2></div><div class="panel-b stack">
      <div class="fgrid">
        <label class="f">Empezar en<select data-ff-desde style="min-width:280px">${FF_ETAPAS.map(([k, t]) => `<option value="${k}" ${f.desde === k ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
        ${f.desde === 'entrega' ? `<label class="f">N° del pedido de traslado<input data-ff-po value="${esc(f.pedidoSap)}" placeholder="6000288360" autocomplete="off"></label>` : ''}
        ${['interlocutor', 'grupo'].includes(f.desde) ? `<label class="f">N° de la entrega<input data-ff-entrega value="${esc(f.entrega)}" placeholder="8705817265" autocomplete="off"></label>` : ''}
      </div>
      <p class="small muted" style="margin:0">${f.desde === 'pedido' ? 'Hace las cuatro etapas. Si algo falla a la mitad, el aviso trae los números ya creados para retomar desde la etapa que falló sin duplicar nada.'
        : 'Retoma con lo que ya existe en SAP: no vuelve a crear las etapas anteriores.'} Mientras corre, no uses el mouse ni el teclado sobre SAP.</p>
      <div class="row"><button type="button" class="btn primary" data-ff="ensayo" ${ffPuedeCrear() ? '' : 'disabled'}>Ensayo (no graba)</button>
        <button type="button" class="btn" data-ff="crear" ${ffPuedeCrear() ? '' : 'disabled'}>Crear en SAP</button></div>
    </div></section>` : '';
  return `<div class="vev ff" data-k="fulfillment">
    <div class="vev-cab"><div><h1>Pedidos Fulfillment</h1>
      <p class="small muted">Sube la plantilla con los productos: crea el pedido de traslado, su entrega, deja el interlocutor y arma el grupo de transporte. Cada dato se busca por el nombre de su columna, así que se puede reordenar o agregar columnas sin que se caiga.</p></div></div>
    <section class="panel"><div class="panel-b row">
      <label class="btn primary" title="Excel con los datos del pedido y la tabla de productos">${ICON.file} ${f.leyendo ? 'Leyendo…' : (p ? 'Subir otra plantilla' : 'Subir plantilla')}<input type="file" accept=".xlsx,.xlsm,.xls,.csv" data-ff-archivo hidden></label>
      <a class="btn quiet" href="/api/fulfillment/plantilla">Descargar plantilla</a></div></section>
    ${avisos}${datos}${accion}${error}${resultado}</div>`;
}

async function ffLeer(archivo){
  if (!archivo) return;
  const f = UI.ff; f.leyendo = true; f.error = ''; f.resultado = null; render();
  try {
    const fd = new FormData(); fd.append('file', archivo);
    const r = await fetch('/api/fulfillment/leer', {method: 'POST', body: fd, headers: cab()});
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : 'No se pudo leer el archivo.');
    f.pedido = d.pedido; f.errores = d.errores || []; f.avisos = d.avisos || []; f.lectura = d.lectura || null; f.archivo = archivo.name;
    f.desde = 'pedido'; f.pedidoSap = d.pedido_sap || ''; f.entrega = d.entrega || '';
    toast(f.errores.length ? 'Leí el archivo, pero hay cosas por corregir' : `${fmt(d.pedido.lineas.length)} productos leídos`);
  } catch(e){ f.error = e.message === 'Failed to fetch' ? 'Sin conexión con el servidor. Revisa que run.bat siga abierto.' : e.message; }
  f.leyendo = false; render();
}

async function ffEjecutar(ensayo){
  const f = UI.ff; if (!ffPuedeCrear()) return;
  if (!ensayo){
    const r = await preguntar({titulo: 'Crear en SAP', ok: 'Crear en SAP', peligro: true,
      texto: `Esto <b>graba en SAP</b> (${f.desde === 'pedido' ? `un pedido de traslado con ${f.pedido.lineas.length} líneas, su entrega y su grupo` : 'las etapas desde «' + FF_ETAPAS.find(x => x[0] === f.desde)[1] + '»'}) y no se puede deshacer. ¿Hiciste antes el ensayo?`});
    if (!r) return toast('Cancelado');
  }
  f.error = ''; f.resultado = null;
  try { UI.job = await api('POST', '/sap/fulfillment', {pedido: f.pedido, ensayo, desde: f.desde, pedido_sap: f.pedidoSap, entrega: f.entrega}); render(); }
  catch(e){ f.error = e.message; render(); return; }
  await seguirJob();
  if (UI.job && UI.job.estado === 'ok'){
    f.resultado = UI.job.datos || {ensayo, mensaje: 'Listo.'};
    if (!ensayo){ if (f.resultado.pedido_sap) f.pedidoSap = f.resultado.pedido_sap; if (f.resultado.entrega) f.entrega = f.resultado.entrega; }
    Avisos.agregar('ok', ensayo ? 'Ensayo de pedido Fulfillment terminado' : 'Pedido Fulfillment creado en SAP', f.resultado.mensaje || '');
  } else if (UI.job){
    f.error = UI.job.error || 'SAP no terminó el proceso.';
    Avisos.agregar('error', 'Pedido Fulfillment: se detuvo', f.error);
  }
  render();
}

document.addEventListener('click', ev => {
  if (UI.view !== 'fulfillment') return;
  const t = ev.target.closest && ev.target.closest('[data-ff]'); if (!t) return;
  if (t.dataset.ff === 'ensayo') ffEjecutar(true); else if (t.dataset.ff === 'crear') ffEjecutar(false);
});
document.addEventListener('change', ev => {
  const i = ev.target; if (UI.view !== 'fulfillment' || !i.dataset) return;
  if (i.dataset.ffArchivo !== undefined){ ffLeer(i.files[0]); i.value = ''; }
  else if (i.dataset.ffDesde !== undefined){ UI.ff.desde = i.value; render(); }
});
document.addEventListener('input', ev => {
  const i = ev.target; if (UI.view !== 'fulfillment' || !i.dataset) return;
  if (i.dataset.ffPo !== undefined){ UI.ff.pedidoSap = i.value.trim(); }
  else if (i.dataset.ffEntrega !== undefined){ UI.ff.entrega = i.value.trim(); }
  else return;
  const ok = ffPuedeCrear();
  document.querySelectorAll('[data-ff]').forEach(b => { b.disabled = !ok; });
});
