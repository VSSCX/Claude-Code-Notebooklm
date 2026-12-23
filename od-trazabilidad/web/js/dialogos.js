/* Diálogos, render y manejo de eventos.
   Parte de la interfaz de Trazabilidad Order Desk. */

/* ============ Diálogos ============ */
const dlg = $('#dlg');
function abrirDlg(titulo, cuerpo, pie){
  delete dlg.dataset.excesoOk;
  dlg.innerHTML = `<div class="dlg-h"><h3>${esc(titulo)}</h3><button class="btn quiet icon" data-close aria-label="Cerrar">${ICON.x}</button></div>
    <div class="dlg-b">${cuerpo}</div><div class="dlg-f"><span class="err" id="dlgErr" style="margin-right:auto" role="alert"></span><button class="btn" data-close>Cancelar</button>${pie}</div>`;
  if (!dlg.open) dlg.showModal();
}
/* Pregunta propia en lugar de prompt()/confirm() del navegador: mismo estilo que el resto, no congela
   la página y deja claro qué se va a hacer. Devuelve los valores de los campos, o null si se cancela. */
function preguntar({titulo, texto = '', campos = [], ok = 'Aceptar', peligro = false, validar}){
  return new Promise(resolver => {
    const cuerpo = (texto ? `<p class="prose">${texto}</p>` : '') +
      (campos.length ? `<div class="stack" style="margin-top:12px">${campos.map(c =>
        `<label class="f">${esc(c.etiqueta)}<input type="${c.tipo || 'text'}" name="${esc(c.nombre)}" value="${esc(c.valor || '')}" placeholder="${esc(c.ayuda || '')}" autocomplete="off"></label>`).join('')}</div>` : '');
    dlg.classList.add('angosto');
    abrirDlg(titulo, cuerpo, `<button class="btn ${peligro ? 'danger-solid' : 'primary'}" data-pregunta-ok>${esc(ok)}</button>`);
    dlg._pregunta = {resolver, validar, campos};
    const primero = dlg.querySelector('input'); if (primero) primero.focus();
    else dlg.querySelector('[data-pregunta-ok]').focus();
  });
}
function responderPregunta(){
  const q = dlg._pregunta; if (!q) return;
  const v = {}; q.campos.forEach(c => { v[c.nombre] = dval(c.nombre); });
  const error = q.validar ? q.validar(v) : '';
  if (error) return dErr(error);
  dlg._pregunta = null; dlg.close(); q.resolver(v);
}
dlg.addEventListener('close', () => {
  dlg.classList.remove('angosto');
  if (dlg._pregunta){ const q = dlg._pregunta; dlg._pregunta = null; q.resolver(null); }
});
dlg.addEventListener('keydown', ev => { if (ev.key === 'Enter' && dlg._pregunta && ev.target.tagName === 'INPUT'){ ev.preventDefault(); responderPregunta(); } });
const sel = (name, opts, val) => `<select name="${name}">${opts.map(o => `<option ${o === val ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
const dval = n => dlg.querySelector(`[name="${n}"]`)?.value?.trim() ?? '';
const dErr = m => { $('#dlgErr').textContent = m; };

function abrirPedido(id){
  const p = id ? Store.get('pedidos', id) : {};
  const lineas = (p.lineas || []).map(l => [l.sku, l.desc, l.qty].join('\t')).join('\n');
  abrirDlg(id ? `Editar pedido ${p.pedido}` : 'Nuevo pedido', `
    <div class="fgrid">
      <label class="f">N° pedido SAP<input type="text" name="pedido" value="${esc(p.pedido || '')}" ${id ? 'readonly' : ''}></label>
      <label class="f">OC cliente<input type="text" name="oc" value="${esc(p.oc || '')}"></label>
      <label class="f">Cliente<input type="text" name="cliente" list="dl-cli" value="${esc(p.cliente || UI.cliente || '')}"></label>
      <label class="f">Canal${sel('canal', CAT.canal, p.canal || patron(UI.cliente).canal)}</label>
      <label class="f">Recibido<input type="date" name="fechaOC" value="${esc(p.fechaOC || new Date().toISOString().slice(0,10))}"></label>
    </div>
    <datalist id="dl-cli">${[...new Set([...clientes(), 'PARIS', 'PARIS FULL', 'HITES'])].map(c => `<option value="${esc(c)}">`).join('')}</datalist>
    <label class="f" style="margin-top:14px">Productos: pega desde Excel o SAP una línea por producto (SKU, descripción, cantidad separados por tabulación o ;)
      <textarea name="lineas" placeholder="955117816&#9;Exprimidor MJP10&#9;120">${esc(lineas)}</textarea></label>
    <label class="f" style="margin-top:12px">Observaciones<input type="text" name="obs" value="${esc(p.obs || '')}"></label>
    ${id ? `<p style="margin:16px 0 0"><button class="btn danger" data-act="borrarPedido" data-id="${esc(id)}">Eliminar pedido y sus entregas</button></p>` : ''}`,
    `<button class="btn primary" data-act="guardarPedido" data-id="${esc(id || '')}">${id ? 'Guardar cambios' : 'Crear pedido'}</button>`);
}
function parseLineas(txt){
  const out = new Map(), errs = [];
  txt.split(/\r?\n/).forEach((raw, i) => {
    if (!raw.trim()) return;
    const c = raw.split(/\t|;/).map(s => s.trim());
    const sku = normSku(c[0]); const qtyTxt = c.length >= 3 ? c[c.length - 1] : c[1];
    const desc = c.length >= 3 ? c.slice(1, -1).join(' ') : '';
    const qty = +String(qtyTxt ?? '').replace(/\./g,'').replace(',','.');
    if (!sku || !isFinite(qty) || qty <= 0){ errs.push(i + 1); return; }
    const l = out.get(sku) || {sku, desc, qty:0}; l.qty += qty; if (!l.desc) l.desc = desc; out.set(sku, l);
  });
  return {lineas:[...out.values()], errs};
}
async function usarOcSap(){
  const p = Store.get('pedidos', UI.sel), a = p && UI.analisis[p.pedido];
  if (!p || !a || !a.oc_sap) return;
  const cur = clone(p); cur.oc = a.oc_sap;
  if (await save('pedidos', safeId(p.pedido), cur)) toast('OC actualizada con la de SAP');
}
/* Pedido nuevo a mano: si la OC está vacía se trae de Pedidos Ingresados (el pedido ya existe en SAP) */
async function autocompletarOc(numero){
  const oc = dlg.querySelector('[name="oc"]'); const n = String(numero || '').trim();
  if (!oc || oc.value.trim() || !/^\d{4,12}$/.test(n)) return;
  try {
    const r = await api('GET', '/pedidos-sap?q=' + encodeURIComponent(n));
    const x = (r.resultados || []).find(y => String(y.pedido).replace(/^0+/, '') === n.replace(/^0+/, '') && y.oc);
    if (x && !oc.value.trim()){ oc.value = x.oc; toast(`OC ${x.oc} traída de Pedidos Ingresados`); }
  } catch(e){ /* sin conexión a SQL: la OC se escribe a mano */ }
}
async function guardarPedido(id){
  const ped = dval('pedido'); if (!ped) return dErr('Ingresa el N° de pedido.');
  const nid = safeId(ped);
  if (!id && Store.get('pedidos', nid)) return dErr('Ese pedido ya existe. Búscalo en la lista para editarlo.');
  const {lineas, errs} = parseLineas(dval('lineas'));
  if (errs.length) return dErr(`Revisa las líneas ${errs.join(', ')}: falta SKU o cantidad válida.`);
  const cur = clone(Store.get('pedidos', nid) || {pedido:ped, creado:nowISO()});
  Object.assign(cur, {oc:dval('oc'), cliente:dval('cliente').toUpperCase(), canal:dval('canal'), fechaOC:dval('fechaOC'), obs:dval('obs'), lineas});
  const antes = id ? ((Store.get('pedidos', nid) || {}).cliente || '') : '';
  dlg.close(); UI.sel = nid; UI.view = 'pedidos';
  if (await save('pedidos', nid, cur)){
    toast(id ? 'Pedido actualizado' : 'Pedido creado');
    if (id && antes && cur.cliente && antes.toUpperCase() !== cur.cliente.toUpperCase() && flujoDe(cur).desact) await reanalizarPorCliente(nid, antes);
  }
}
/* Cambiar el cliente cambia el plan SOP, lo facturado y la Qty en entrega: hay que analizar de nuevo con el cliente nuevo */
async function reanalizarPorCliente(pedido, antes){
  const p = Store.get('pedidos', safeId(pedido)); if (!p) return;
  const fl = flujoDe(p);
  const r = await preguntar({titulo: 'Cambió el cliente del pedido',
    texto: `El análisis es de <b>${esc(antes || (fl.an || {}).cliente || 'otro cliente')}</b> y ahora el pedido es de <b>${esc(p.cliente)}</b>. Para traer el plan SOP, lo facturado y la Qty en entrega de <b>${esc(p.cliente)}</b> hay que analizar de nuevo: usa tu SAP (no uses el mouse ni el teclado mientras corre).${fl.cb ? ' El cubicaje se rehace con la carga nueva.' : ''}`,
    ok: `Analizar con ${p.cliente}`});
  if (!r){ toast('El análisis sigue siendo del cliente anterior. Puedes actualizarlo desde la pestaña Análisis.'); return; }
  let previo = {};
  try { previo = await api('GET', `/analisis/${encodeURIComponent(p.pedido)}`); } catch(e){ /* sin análisis guardado: se usan los valores por defecto */ }
  await lanzarAnalisis(p.pedido, {puesto: previo.puesto || config().puesto || 'PN01', fecha: previo.fecha || new Date().toISOString().slice(0, 10), cliente: p.cliente});
}
/* Cerrar no es borrar: el pedido sale de las listas de trabajo pero conserva entregas, análisis y cubicaje */
async function cerrarPedido(id){
  const p = Store.get('pedidos', id); if (!p) return;
  const pend = resumen(p).tot.pendiente;
  const r = await preguntar({titulo: `Cerrar pedido ${p.pedido}`,
    texto: `Sale de <b>Pedidos</b> y de <b>Por hacer</b>, pero no se borra: conserva sus entregas, análisis y cubicaje, y lo puedes reabrir cuando quieras.${pend > 0 ? ` Quedan <b>${fmt(pend)}</b> unidades por suministrar.` : ''}`,
    campos: [{nombre: 'motivo', etiqueta: 'Motivo (opcional)', valor: 'Vencido sin stock', ayuda: 'Vencido, sin stock, cancelado por el cliente…'}], ok: 'Cerrar pedido'});
  if (!r) return;
  try {
    await api('POST', `/pedidos/${encodeURIComponent(p.pedido)}/cerrar`, {motivo: r.motivo});
    await Store.refresh(); UI.sel = null; toast(`Pedido ${p.pedido} cerrado. Lo ves desmarcando «Ocultar cerrados» en la lista.`);
  } catch(e){ toast(dbErr(e)); }
}
async function reabrirPedido(id){
  const p = Store.get('pedidos', id); if (!p) return;
  try { await api('POST', `/pedidos/${encodeURIComponent(p.pedido)}/reabrir`); await Store.refresh(); toast(`Pedido ${p.pedido} reabierto`); }
  catch(e){ toast(dbErr(e)); }
}
async function borrarPedido(id){
  const p = Store.get('pedidos', id); const ents = entregasDe(p.pedido);
  if (!await preguntar({titulo: `Eliminar pedido ${p.pedido}`, texto: `Se elimina el pedido y sus <b>${ents.length}</b> entregas. No se puede deshacer.`, ok: 'Eliminar', peligro: true})) return;
  dlg.close();
  try { await Store.del('pedidos', id); UI.sel = null; toast('Pedido eliminado'); }
  catch(e){ toast(dbErr(e)); }
}

function abrirEntrega(pedId, entId, opts = {}){
  const p = Store.get('pedidos', safeId(pedId)); const e = entId ? Store.get('entregas', entId) : {...DEF_ENT, region: patron(p.cliente).region};
  const {filas} = resumen(p);
  const actual = new Map((e.lineas || []).map(l => [normSku(l.sku), +l.qty]));
  const filasForm = filas.filter(r => entId ? (r.pedida > 0 || actual.has(r.sku)) : r.pendiente > 0);
  const c = e.cita || {};
  abrirDlg(entId ? `Entrega ${e.entrega}` : `Nueva entrega · pedido ${p.pedido}`, `
    <div class="fgrid">
      <label class="f">N° entrega (VL01N)<input type="text" name="entrega" value="${esc(e.entrega || '')}" ${entId ? 'readonly' : ''}></label>
      <label class="f">Grupo<input type="text" name="grupo" value="${esc(e.grupo || '')}"></label>
      <label class="f">Tipo${sel('tipo', CAT.tipo, e.tipo)}</label>
      <label class="f">N° cita cliente<input type="text" name="citaNum" value="${esc(c.numero || '')}"></label>
      <label class="f">Fecha cita<input type="date" name="citaFecha" value="${esc(c.fecha || '')}"></label>
      <label class="f">Hora cita<input type="time" name="citaHora" value="${esc(c.hora || '')}"></label>
      <label class="f">Vehículo${sel('vehiculo', CAT.vehiculo, e.vehiculo)}</label>
      <label class="f">Carga${sel('carga', CAT.carga, e.carga)}</label>
      <label class="f">Unidad de negocio${sel('un', CAT.un, e.un)}</label>
      <label class="f">Región${sel('region', CAT.region, e.region)}</label>
      <label class="f">N° factura<input type="text" name="factura" value="${esc(e.factura || '')}"></label>
    </div>
    <label class="f" style="margin-top:12px">Observaciones<input type="text" name="obs" value="${esc(e.obs || '')}"></label>
    <h3 style="margin:18px 0 6px">Productos en esta entrega</h3>
    ${filasForm.length ? `<div class="scroll"><table class="tbl"><thead><tr><th>SKU</th><th>Descripción</th><th class="n">Pedido</th><th class="n">Disponible</th><th class="n">Cantidad</th></tr></thead><tbody>
    ${filasForm.map(r => { const mia = actual.get(r.sku) || 0; const disp = r.pedida - r.externa - (r.enEntrega - mia);
      return `<tr><td class="num">${esc(r.sku)}</td><td>${esc(r.desc)}</td><td class="n">${fmt(r.pedida)}</td><td class="n">${fmt(Math.max(0, disp))}</td>
      <td class="n"><input class="qty" type="number" min="0" step="1" data-sku="${esc(r.sku)}" data-disp="${disp}" value="${entId ? mia : Math.max(0, disp)}" aria-label="Cantidad ${esc(r.sku)}"></td></tr>`; }).join('')}
    </tbody></table></div>` : `<p class="muted">El pedido no tiene productos por suministrar. Edita el pedido para agregarlos.</p>`}
    ${opts.msg ? `<p class="err" style="margin-top:10px">${esc(opts.msg)}</p>` : ''}`,
    `<button class="btn primary" data-act="guardarEntrega" data-ped="${esc(safeId(pedId))}" data-id="${esc(entId || '')}" data-marcar="${esc(opts.marcar || '')}">${entId ? 'Guardar cambios' : 'Crear entrega'}</button>`);
  if (opts.marcar === 'confirmada') dlg.querySelector('[name="citaFecha"]').focus();
  if (opts.marcar === 'facturada') dlg.querySelector('[name="factura"]').focus();
}
async function guardarEntrega(pedId, id, marcar){
  const num = dval('entrega'); if (!num) return dErr('Ingresa el N° de entrega.');
  const nid = safeId(num);
  if (!id && Store.get('entregas', nid)) return dErr('Esa entrega ya existe.');
  const lineas = [], exceso = [];
  dlg.querySelectorAll('input.qty').forEach(inp => {
    const q = Math.round(+inp.value || 0); if (q > 0) lineas.push({sku:inp.dataset.sku, qty:q});
    if (q > +inp.dataset.disp) exceso.push(inp.dataset.sku);
  });
  if (!lineas.length) return dErr('La entrega debe tener al menos un producto con cantidad.');
  if (exceso.length && dlg.dataset.excesoOk !== exceso.join(',')){
    dlg.dataset.excesoOk = exceso.join(',');
    return dErr(`Superas lo disponible del pedido en ${exceso.join(', ')}. Presiona Guardar otra vez para confirmar.`);
  }
  const p = Store.get('pedidos', pedId);
  const e = clone(Store.get('entregas', nid) || {entrega:num, pedido:p.pedido, creado:nowISO(), pasos:{}});
  const antes = JSON.stringify(e.cita || {});
  Object.assign(e, {grupo:dval('grupo'), tipo:dval('tipo'), vehiculo:dval('vehiculo'), carga:dval('carga'), un:dval('un'), region:dval('region'),
    factura:dval('factura'), obs:dval('obs'), lineas, cita:{numero:dval('citaNum'), fecha:dval('citaFecha'), hora:dval('citaHora')}});
  if (marcar === 'confirmada' && !(e.cita.fecha && e.cita.hora)) return dErr('Falta fecha u hora de la cita.');
  if (marcar === 'facturada' && !e.factura) return dErr('Falta el N° de factura.');
  if (marcar){ e.pasos[marcar] = {ok:true, at:nowISO()}; addLog(e, `Hecho: ${STEPS.find(s => s.k === marcar).t}`); }
  if (marcar === 'confirmada') e.pasos.solicitada = e.pasos.solicitada?.ok ? e.pasos.solicitada : {ok:true, at:nowISO()};
  addLog(e, id ? (antes !== JSON.stringify(e.cita) ? 'Datos de cita editados' : 'Entrega editada') : 'Entrega creada');
  dlg.close(); UI.open.add(nid);
  if (await save('entregas', nid, e)) toast(id ? 'Entrega actualizada' : 'Entrega creada');
}

/* Facturar un camión: solo pide el N° de factura y confirma qué se facturó de cada entrega.
   Lo que no se facturó (p. ej. 2 de 100 refrigeradores con daños) sale de la entrega y vuelve a «por suministrar» en el pedido. */
function facturarGrupo(key){
  const g = grupo1(key); if (!g) return;
  const pend = g.entregas.filter(e => !pasoOk(e, 'facturada'));
  if (!pend.length){
    abrirDlg(`Factura · ${g.sinGrupo ? 'camión' : 'grupo ' + g.grupo}`, `<p class="prose" style="margin-top:0">Todas las entregas de este camión están facturadas:</p>
      <ul class="prose">${g.entregas.map(e => `<li>Entrega <span class="code">${esc(e.entrega)}</span> · factura <span class="code">${esc(e.factura || '—')}</span> · ${fmt(unidades(e))} un.</li>`).join('')}</ul>`,
      `<button class="btn" data-act="quitarFactura" data-grupo="${esc(key)}" title="Deja el paso Facturada sin hacer. No devuelve cantidades a lo pendiente">Quitar el paso Facturada</button>`);
    return;
  }
  const filas = pend.flatMap(e => (e.lineas || []).map((l, i) => ({e, l, i})));
  const desc = (e, sku) => { const p = Store.get('pedidos', safeId(e.pedido)); return ((p && (p.lineas || []).find(x => normSku(x.sku) === normSku(sku))) || {}).desc || ''; };
  const total = pend.reduce((a, e) => a + unidades(e), 0);
  abrirDlg(`Registrar factura · ${g.sinGrupo ? 'camión' : 'grupo ' + g.grupo}`, `
    <label class="f">N° de factura<input type="text" name="factura" value="${esc(pend.map(e => e.factura).find(Boolean) || '')}" autocomplete="off" inputmode="numeric"></label>
    ${pend.length > 1 ? `<details class="fact-cada"><summary>Cada entrega con su propia factura</summary><div class="stack">${pend.map(e =>
      `<label class="f">Entrega ${esc(e.entrega)}<input type="text" name="factura-${esc(safeId(e.entrega))}" value="${esc(e.factura || '')}" placeholder="Si se deja vacío usa la de arriba" autocomplete="off"></label>`).join('')}</div></details>` : ''}
    <label class="chk fact-todo"><input type="checkbox" data-fact-todo checked> <span>Se facturó <b>todo</b> lo de ${pend.length === 1 ? 'la entrega' : 'las entregas'} (<b class="num">${fmt(total)}</b> un.)</span></label>
    <div id="fact-detalle" hidden>
      <p class="small muted" style="margin:10px 0 6px">Anota cuántas unidades se facturaron de cada producto. Lo que no se facturó sale de la entrega y vuelve a <b>por suministrar</b> en el pedido.</p>
      <div class="scroll"><table class="tbl compacta"><thead><tr><th>Entrega</th><th>SKU</th><th>Descripción</th><th class="n">Entregadas</th><th class="n">Facturadas</th></tr></thead><tbody>
      ${filas.map(({e, l, i}) => `<tr><td class="code">${esc(e.entrega)}</td><td class="code">${esc(l.sku)}</td><td>${esc(desc(e, l.sku))}</td><td class="n">${fmt(l.qty)}</td>
        <td class="n"><input class="qty" type="number" min="0" max="${+l.qty || 0}" step="1" data-fact-q data-ent="${esc(safeId(e.entrega))}" data-i="${i}" data-orig="${+l.qty || 0}" value="${+l.qty || 0}" aria-label="Facturadas de ${esc(l.sku)} en la entrega ${esc(e.entrega)}"></td></tr>`).join('')}
      </tbody></table></div>
      <p class="small" id="fact-resumen" aria-live="polite"></p>
    </div>`,
    `<button class="btn primary" data-act="guardarFactura" data-grupo="${esc(key)}">Registrar factura</button>`);
  const f = dlg.querySelector('[name="factura"]'); if (f){ f.focus(); f.select(); }
}
function resumenFactura(){
  const hay = [...dlg.querySelectorAll('[data-fact-q]')], el = $('#fact-resumen');
  const sin = hay.reduce((a, i) => a + Math.max(0, (+i.dataset.orig || 0) - Math.max(0, Math.min(+i.dataset.orig || 0, Math.round(+i.value || 0)))), 0);
  if (el) el.innerHTML = sin ? `<b class="num">${fmt(sin)}</b> un. sin facturar vuelven a <b>por suministrar</b>.` : 'Se factura todo.';
}
dlg.addEventListener('change', ev => {
  if (!ev.target.matches || !ev.target.matches('[data-fact-todo]')) return;
  const d = $('#fact-detalle'); if (!d) return;
  d.hidden = ev.target.checked;
  if (ev.target.checked) dlg.querySelectorAll('[data-fact-q]').forEach(i => { i.value = i.dataset.orig; });
  resumenFactura();
});
dlg.addEventListener('input', ev => { if (ev.target.matches && ev.target.matches('[data-fact-q]')) resumenFactura(); });
async function guardarFactura(key){
  const g = grupo1(key); if (!g) return;
  const pend = g.entregas.filter(e => !pasoOk(e, 'facturada'));
  const comun = dval('factura');
  const todo = dlg.querySelector('[data-fact-todo]').checked;
  const cambios = [];
  for (const orig of pend){
    const nid = safeId(orig.entrega);
    const factura = dval(`factura-${nid}`) || comun;
    if (!factura) return dErr('Ingresa el N° de factura.');
    const e = clone(Store.get('entregas', nid)); e.pasos = e.pasos || {};
    const antes = unidades(e); let lineas = e.lineas || [], sinFact = [];
    if (!todo){
      lineas = [];
      (e.lineas || []).forEach((l, i) => {
        const inp = dlg.querySelector(`[data-fact-q][data-ent="${CSS.escape(nid)}"][data-i="${i}"]`);
        const q = inp ? Math.max(0, Math.min(+l.qty || 0, Math.round(+inp.value || 0))) : (+l.qty || 0);
        if (q > 0) lineas.push({...l, qty: q});
        if (q < (+l.qty || 0)) sinFact.push(`${l.sku} ${(+l.qty || 0) - q}`);
      });
      if (!lineas.length) return dErr(`En la entrega ${orig.entrega} no se facturó ninguna unidad: no la marques como facturada.`);
    }
    e.factura = factura; e.lineas = lineas;
    e.pasos.facturada = {ok: true, at: nowISO()};
    const despues = unidades(e);
    addLog(e, sinFact.length ? `Facturada (factura ${factura}): ${fmt(despues)} de ${fmt(antes)} un.; sin facturar, vuelven a por suministrar: ${sinFact.join(', ')}` : `Hecho: Facturada (factura ${factura})`);
    cambios.push([nid, e, antes - despues]);
  }
  dlg.close();
  let sin = 0, ok = true;
  for (const [nid, e, dif] of cambios){ if (!await save('entregas', nid, e)) ok = false; sin += dif; }
  if (ok) toast(sin ? `Factura registrada. ${fmt(sin)} un. sin facturar vuelven a por suministrar en el pedido.` : 'Factura registrada');
}
async function quitarFactura(key){
  const g = grupo1(key); if (!g) return;
  dlg.close();
  await Promise.all(g.entregas.map(e => marcarPasoQuitar(e)));
}
async function marcarPasoQuitar(orig){
  const e = clone(orig); e.pasos = e.pasos || {};
  if (!pasoOk(e, 'facturada')) return;
  e.pasos.facturada = {ok: false, at: nowISO()}; addLog(e, 'Reabierto: Facturada');
  await save('entregas', safeId(e.entrega), e);
}

/* Nota de crédito: el cliente devolvió unidades ya facturadas. Salen de la entrega y vuelven a «por suministrar» en el pedido,
   para que el nuevo suministro las considere. */
function notaCreditoGrupo(key){
  const g = grupo1(key); if (!g) return;
  const fact = g.entregas.filter(e => pasoOk(e, 'facturada') && (e.lineas || []).length);
  if (!fact.length){ toast('Este camión no tiene entregas facturadas con unidades.'); return; }
  const desc = (e, sku) => { const p = Store.get('pedidos', safeId(e.pedido)); return ((p && (p.lineas || []).find(x => normSku(x.sku) === normSku(sku))) || {}).desc || ''; };
  abrirDlg(`Nota de crédito · ${g.sinGrupo ? 'camión' : 'grupo ' + g.grupo}`, `
    <div class="fgrid">
      <label class="f">N° de nota de crédito<input type="text" name="nc" autocomplete="off" inputmode="numeric"></label>
      <label class="f">Motivo (opcional)<input type="text" name="ncMotivo" maxlength="120" placeholder="Dañado en destino, error de pedido…" autocomplete="off"></label>
    </div>
    <p class="small muted" style="margin:12px 0 6px">Anota cuántas unidades devolvió el cliente de cada producto. Salen de la entrega y vuelven a <b>por suministrar</b> en el pedido.</p>
    <div class="scroll"><table class="tbl compacta"><thead><tr><th>Entrega</th><th>Factura</th><th>SKU</th><th>Descripción</th><th class="n">En la entrega</th><th class="n">Devuelve</th></tr></thead><tbody>
    ${fact.flatMap(e => (e.lineas || []).map(l => `<tr><td class="code">${esc(e.entrega)}</td><td class="code">${esc(e.factura || '—')}</td><td class="code">${esc(l.sku)}</td><td>${esc(desc(e, l.sku))}</td><td class="n">${fmt(l.qty)}</td>
      <td class="n"><input class="qty" type="number" min="0" max="${+l.qty || 0}" step="1" value="0" data-nc-q data-ent="${esc(e.entrega)}" data-sku="${esc(l.sku)}" aria-label="Devuelve de ${esc(l.sku)} en la entrega ${esc(e.entrega)}"></td></tr>`)).join('')}
    </tbody></table></div>`,
    `<button class="btn primary" data-act="guardarNotaCredito" data-grupo="${esc(key)}">Registrar nota de crédito</button>`);
  const f = dlg.querySelector('[name="nc"]'); if (f) f.focus();
}
async function guardarNotaCredito(key){
  const numero = dval('nc'); if (!numero) return dErr('Ingresa el N° de la nota de crédito.');
  const porEntrega = new Map();
  dlg.querySelectorAll('[data-nc-q]').forEach(i => {
    const q = Math.round(+i.value || 0), max = Math.round(+i.max || 0);
    if (q > max) { porEntrega.set('__exceso', i.dataset.sku); return; }
    if (q > 0) (porEntrega.get(i.dataset.ent) || porEntrega.set(i.dataset.ent, []).get(i.dataset.ent)).push({sku: i.dataset.sku, qty: q});
  });
  if (porEntrega.has('__exceso')) return dErr(`De ${porEntrega.get('__exceso')} no puede devolver más de lo que tiene la entrega.`);
  if (!porEntrega.size) return dErr('Indica cuántas unidades devolvió el cliente.');
  const motivo = dval('ncMotivo');
  let total = 0, todas = true;
  try {
    for (const [ent, lineas] of porEntrega){
      await api('POST', `/entregas/${encodeURIComponent(ent)}/notas-credito`, {numero, motivo, lineas});
      total += lineas.reduce((a, l) => a + l.qty, 0);
    }
  } catch(e){ todas = false; dErr(dbErr(e)); }
  await Store.refresh();
  if (todas){ dlg.close(); toast(`Nota de crédito registrada: ${fmt(total)} un. vuelven a por suministrar en el pedido.`); }
}
async function anularNotaCredito(entrega, numero){
  if (!await preguntar({titulo: `Anular la nota de crédito ${numero}`, texto: `Las unidades vuelven a la entrega <b>${esc(entrega)}</b> y dejan de estar por suministrar. Úsalo solo si se registró por error.`, ok: 'Anular nota', peligro: true})) return;
  try { await api('DELETE', `/entregas/${encodeURIComponent(entrega)}/notas-credito/${encodeURIComponent(numero)}`); await Store.refresh(); toast('Nota de crédito anulada'); }
  catch(e){ toast(dbErr(e)); }
}

function abrirGrupo(key){
  const g = grupo1(key); if (!g) return;
  const c = g.cita || {};
  abrirDlg(g.sinGrupo ? `Camión de la entrega ${g.entregas[0].entrega}` : `Camión · grupo ${g.grupo}`, `
    <p style="margin-top:0" class="small">Se aplica a ${g.entregas.length} entrega(s): ${esc(g.entregas.map(e => e.entrega).join(', '))}${g.pedidos.length > 1 ? ' (de más de un pedido)' : ''}.</p>
    <div class="fgrid">
      <label class="f">Referencia del grupo (N° de cita)<input type="text" name="citaNum" value="${esc(c.numero || '')}"></label>
      <label class="f">Fecha cita<input type="date" name="citaFecha" value="${esc(c.fecha || '')}"></label>
      <label class="f">Hora cita<input type="time" name="citaHora" value="${esc(c.hora || '')}"></label>
      <label class="f">Vehículo${sel('vehiculo', CAT.vehiculo, g.vehiculo)}</label>
      <label class="f">Carga${sel('carga', CAT.carga, g.carga)}</label>
      <label class="f">Unidad de negocio${sel('un', CAT.un, g.un)}</label>
      <label class="f">Región${sel('region', CAT.region, g.region)}</label>
      <label class="f">Tipo${sel('tipo', CAT.tipo, g.tipo)}</label>
    </div>`,
    `<button class="btn primary" data-act="guardarGrupo" data-grupo="${esc(key)}">Guardar en todo el camión</button>`);
}
async function guardarGrupo(key){
  const g = grupo1(key); if (!g) return;
  const cita = {numero:dval('citaNum'), fecha:dval('citaFecha'), hora:dval('citaHora')};
  const campos = {vehiculo:dval('vehiculo'), carga:dval('carga'), un:dval('un'), region:dval('region'), tipo:dval('tipo')};
  dlg.close();
  for (const orig of g.entregas){
    const e = clone(orig);
    Object.assign(e, campos); e.cita = cita;
    addLog(e, 'Datos del camión editados');
    if (!await save('entregas', safeId(e.entrega), e)) return;
  }
  toast('Camión actualizado');
}

/* Cita confirmada: solo se pregunta lo que hace falta (fecha, hora y la referencia de cada grupo). El resto de los datos
   del camión que alimentan la proyección queda para «Editar camión». Al guardar, la fecha y la hora van a las entregas y la
   referencia a la cabecera del grupo en SAP, sin pasos manuales. Un camión con pedidos de distinta categoría tiene varios
   grupos pero UNA cita: la fecha y la hora valen para todos y cada grupo lleva su referencia. */
function abrirCita(key, msg = ''){
  const g = grupo1(key); if (!g) return;
  const camion = gruposDelCamion(g), varios = camion.length > 1, c = g.cita || {};
  const nombre = x => (x.sinGrupo ? 'grupo por crear' : `grupo ${x.grupo}`) + (x.categoria && varios ? ` · categoría ${x.categoria}` : '');
  const nEnt = camion.reduce((a, x) => a + x.entregas.length, 0);
  const sinNumero = camion.filter(x => x.sinGrupo);
  abrirDlg(g.pasos.confirmada ? 'Cambiar la cita confirmada' : 'Confirmar la cita', `
    <p style="margin-top:0" class="small">${nEnt} entrega(s)${varios ? ` en ${camion.length} grupos del mismo camión (los pedidos son de distinta categoría)` : ''}: ${esc(camion.flatMap(x => x.entregas.map(e => e.entrega)).join(', '))}.</p>
    <div class="fgrid">
      <label class="f">Fecha de la cita<input type="date" name="citaFecha" value="${esc(c.fecha || '')}"></label>
      <label class="f">Hora de la cita<input type="time" name="citaHora" value="${esc(c.hora || '')}"></label>
    </div>
    <div class="stack" style="margin-top:12px">${camion.map((x, i) => `<label class="f">Referencia del ${esc(varios ? nombre(x) : 'grupo')}
      <input type="text" name="ref${i}" value="${esc((x.cita || {}).numero || '')}" placeholder="N° de cita del cliente o texto completo, sin límite de largo" autocomplete="off"></label>`).join('')}</div>
    <label class="chk" style="margin-top:14px"><input type="checkbox" name="enSap" checked> Actualizar en SAP al guardar</label>
    <p class="small muted" style="margin:6px 0 0">Pone fecha y hora en cada entrega y la referencia completa en la cabecera del grupo (VG02).${sinNumero.length ? ` ${sinNumero.length === 1 ? 'Un grupo aún no existe' : sinNumero.length + ' grupos aún no existen'} en SAP: sus entregas reciben la fecha y la hora ahora, y la referencia se usa al crear el grupo.` : ''}</p>
    ${msg ? `<p class="err" style="margin-top:10px">${esc(msg)}</p>` : ''}`,
    `<button class="btn primary" data-act="guardarCita" data-grupo="${esc(key)}">Confirmar cita</button>`);
  dlg.querySelector(c.fecha ? '[name="ref0"]' : '[name="citaFecha"]').focus();
}
async function guardarCita(key){
  const g = grupo1(key); if (!g) return;
  const camion = gruposDelCamion(g);
  const fecha = dval('citaFecha'), hora = dval('citaHora');
  if (!(fecha && hora)) return dErr('Falta la fecha o la hora de la cita.');
  const refs = camion.map((_, i) => dval('ref' + i));
  const enSap = !!dlg.querySelector('[name="enSap"]')?.checked;
  dlg.close();
  for (const [i, x] of camion.entries()) for (const orig of x.entregas){
    const e = clone(orig);
    const cambio = (orig.cita || {}).fecha !== fecha || (orig.cita || {}).hora !== hora;
    e.cita = {numero: refs[i], fecha, hora};
    e.pasos = e.pasos || {};
    if (!pasoOk(e, 'solicitada')) e.pasos.solicitada = {ok:true, at:nowISO()};
    e.pasos.confirmada = {ok:true, at:nowISO()};
    if (cambio && pasoOk(e, 'sap')) e.pasos.sap = {ok:false, at:nowISO()};     // otra fecha: SAP todavía tiene la anterior
    addLog(e, `Cita confirmada: ${fmtFecha(fecha)} ${hora}${refs[i] ? ' · ' + refs[i] : ''}`);
    if (!await save('entregas', safeId(e.entrega), e)) return;
  }
  toast('Cita confirmada');
  if (enSap) await citaCamionSap(camion.map(x => x.key));
}

function abrirReprogramar(key){
  const g = grupo1(key); if (!g) return;
  const c = g.cita || {}, camion = gruposDelCamion(g);
  abrirDlg(g.sinGrupo ? `Reprogramar entrega ${g.entregas[0].entrega}` : `Reprogramar grupo ${g.grupo}`, `
    <p style="margin-top:0">Se reabren: ${REABRE_AL_REPROGRAMAR.map(k => STEPS.find(s => s.k === k).t).join(', ')}. Cita actual: <b>${c.fecha ? fmtFecha(c.fecha) + ' ' + (c.hora || '') : '—'}</b>.${camion.length > 1 ? ` La nueva fecha y hora valen para los ${camion.length} grupos del camión.` : ''}</p>
    <div class="fgrid">
      <label class="f">Nueva fecha (si ya la tienes)<input type="date" name="f" value=""></label>
      <label class="f">Nueva hora<input type="time" name="h" value=""></label>
      <label class="f">Referencia nueva del grupo<input type="text" name="n" value="${esc(c.numero || '')}"></label>
    </div>
    <label class="f" style="margin-top:12px">Motivo<input type="text" name="motivo" placeholder="Ej.: cliente sin capacidad en andén"></label>
    <label class="chk" style="margin-top:14px"><input type="checkbox" name="enSap" checked> Con fecha y hora nuevas, actualizar en SAP al guardar</label>`,
    `<button class="btn primary" data-act="guardarReprog" data-grupo="${esc(key)}">Reprogramar</button>`);
}
async function guardarReprog(key){
  const g = grupo1(key); if (!g) return;
  const motivo = dval('motivo');
  if (!motivo) return dErr('Indica el motivo; queda en el historial.');
  const antes = g.cita || {}, camion = gruposDelCamion(g);
  const nuevaF = dval('f'), nuevaH = dval('h');
  const enSap = !!dlg.querySelector('[name="enSap"]')?.checked && !!(nuevaF && nuevaH);
  const numero = dval('n');
  dlg.close();
  for (const x of camion) for (const orig of x.entregas){
    const e = clone(orig);
    for (const k of REABRE_AL_REPROGRAMAR) e.pasos[k] = {ok:false, at:nowISO()};
    // cada grupo conserva su referencia; solo la del grupo desde el que se reprograma cambia
    e.cita = {numero: x.key === g.key ? numero : (x.cita || {}).numero || '', fecha: nuevaF || antes.fecha || '', hora: nuevaH || antes.hora || ''};
    if (nuevaF && nuevaH) e.pasos.confirmada = {ok:true, at:nowISO()};
    e.reprog = (e.reprog || 0) + 1;
    addLog(e, `Reprogramada (antes ${antes.fecha ? fmtFecha(antes.fecha) : '—'} ${antes.hora || ''}): ${motivo}`);
    if (!await save('entregas', safeId(e.entrega), e)) return;
  }
  toast('Cita reprogramada en el camión');
  if (enSap) await citaCamionSap(camion.map(x => x.key));
}
/* ---- Crear en SAP: primero ensayo, después de verdad ---- */
async function crearEntregasSap(pedido, ensayo){
  const cb = UI.cubicaje[pedido];
  if (!cb || !cb.camiones || !cb.camiones.length) return toast('Primero hay que cubicar el pedido');
  try { UI.job = await api('POST', '/sap/crear_entregas', {pedido, ensayo}); render(); }
  catch(e){ return toast(e.message); }
  await seguirJob();
  if (UI.job && UI.job.estado === 'ok'){
    const d = UI.job.datos || {};
    const hechas = (d.resultados || []).filter(x => x.entrega).map(x => x.entrega);
    const incid = (d.resultados || []).flatMap(x => x.incidencias || []);
    Avisos.agregar('ok', ensayo ? `Ensayo del pedido ${pedido} terminado` : `Entregas creadas en SAP`,
      ensayo ? 'Se recorrió VL01N sin guardar. Revisa la pantalla de SAP.'
             : `Pedido ${pedido}: ${hechas.join(', ') || 'sin número'}`, incid);
    await Store.refresh();
  } else if (UI.job) Avisos.agregar('error', 'No se pudieron crear las entregas', UI.job.error || '');
  render();
}
async function crearGrupoSap(entregas, ensayo, camion, clienteDe){
  if (!entregas.length) return toast('No hay entregas para agrupar');
  const p = Store.get('pedidos', UI.sel) || {};
  // si la cita ya trae su referencia, el grupo nace con ella (completa, sin tope de largo)
  const referencia = entregas.map(n => (Store.get('entregas', safeId(n)) || {}).cita?.numero).find(Boolean) || '';
  try { UI.job = await api('POST', '/sap/crear_grupo',
      {entregas, ensayo, camion: camion || '1', cliente: clienteDe || p.cliente || '', referencia}); render(); }
  catch(e){ return toast(e.message); }
  await seguirJob();
  if (UI.job && UI.job.estado === 'ok'){
    const d = UI.job.datos || {};
    Avisos.agregar('ok', ensayo ? 'Ensayo del grupo terminado' : `Grupo ${d.grupo} creado en SAP`,
                   d.mensaje || '', d.incidencias || []);
    await Store.refresh();
    // la cita ya estaba confirmada: el grupo recién creado la recibe sin que nadie lo pida
    const nuevo = !ensayo && d.grupo ? grupos().find(x => x.grupo === String(d.grupo)) : null;
    if (nuevo && nuevo.pasos.confirmada && nuevo.cita.fecha && nuevo.cita.hora) await citaCamionSap([nuevo.key]);
  } else if (UI.job) Avisos.agregar('error', 'No se pudo crear el grupo', UI.job.error || '');
  render();
}
/* Lleva a SAP la cita ya guardada en la plataforma: fecha y hora en las entregas y la referencia en la cabecera del grupo */
async function citaCamionSap(keys, ensayo = false){
  const gs = keys.map(grupo1).filter(Boolean);
  const c = (gs[0] || {}).cita || {};
  if (!gs.length || !(c.fecha && c.hora)) return abrirCita(keys[0]);       // sin fecha u hora no hay nada que llevar
  const [a, m, d] = c.fecha.split('-');
  const cuerpo = {fecha: `${d}.${m}.${a}`, hora: c.hora.length === 5 ? c.hora + ':00' : c.hora, ensayo,
    grupos: gs.filter(x => !x.sinGrupo).map(x => ({grupo: x.grupo, referencia: (x.cita || {}).numero || ''})),
    entregas: gs.filter(x => x.sinGrupo).flatMap(x => x.entregas.map(e => e.entrega))};
  try { UI.job = await api('POST', '/sap/cita_camion', cuerpo); render(); }
  catch(e){ return Avisos.agregar('error', 'La cita quedó guardada, pero SAP no se actualizó', e.message,
    ['Cuando SAP esté libre, usa «Actualizar en SAP» en el grupo.']); }
  await seguirJob();
  if (UI.job && UI.job.estado === 'ok'){
    const r = UI.job.datos || {};
    Avisos.agregar('ok', ensayo ? 'Ensayo de la cita terminado' : 'Cita actualizada en SAP',
      `${fmtFecha(c.fecha)} ${c.hora}` + (cuerpo.grupos.length ? ` · ${cuerpo.grupos.map(x => 'grupo ' + x.grupo).join(', ')}` : '') +
      (cuerpo.entregas.length ? ` · ${cuerpo.entregas.length} entrega(s)` : ''), r.incidencias || []);
    await Store.refresh();
  } else if (UI.job) Avisos.agregar('error', 'La cita quedó guardada, pero SAP no se actualizó', UI.job.error || '',
    ['Cuando SAP esté libre, usa «Actualizar en SAP» en el grupo.']);
  render();
}

async function borrarEnSap(tipo, numero){
  const que = tipo === 'entrega' ? 'la entrega' : 'el grupo';
  const r = await preguntar({titulo: `Borrar ${que} en SAP`, texto: `Esto <b>borra ${que} ${esc(numero)}</b> en SAP y no se puede deshacer.`,
    campos: [{nombre: 'c', etiqueta: `Escribe ${numero} para confirmar`}], ok: 'Borrar en SAP', peligro: true,
    validar: v => v.c === String(numero) ? '' : 'Lo escrito no coincide.'});
  if (!r) return toast('Cancelado');
  const txt = r.c;
  try { UI.job = await api('POST', `/sap/borrar_${tipo}`, {[tipo]: numero, confirmar: txt}); render(); }
  catch(e){ toast(e.message); return; }
  await seguirJob();
  if (UI.job && UI.job.estado === 'ok'){
    Avisos.agregar('ok', `${que.charAt(0).toUpperCase() + que.slice(1)} ${numero} borrado en SAP`, '');
    await Store.refresh();
  } else if (UI.job) Avisos.agregar('error', `No se pudo borrar ${que} ${numero}`, UI.job.error || '');
}
async function anular(id, valor){
  const e = clone(Store.get('entregas', id));
  let motivo = '';
  if (valor){
    const r = await preguntar({titulo: `Anular entrega ${e.entrega}`, texto: 'La entrega queda marcada como anulada y no cuenta en los saldos.',
      campos: [{nombre: 'motivo', etiqueta: 'Motivo'}], ok: 'Anular', peligro: true, validar: v => v.motivo ? '' : 'Indica el motivo; queda en el historial.'});
    if (!r) return;
    motivo = r.motivo;
  }
  e.anulada = valor; addLog(e, valor ? `Anulada: ${motivo}` : 'Reactivada');
  if (await save('entregas', id, e)) toast(valor ? 'Entrega anulada' : 'Entrega reactivada');
}

/* ---- Entrada: nombre de quien usa la plataforma y clave si está configurada ---- */
async function pedirSesion(forzar){
  let est = {requiere_clave:false, abierta:true};
  try { est = await api('GET', '/sesion'); } catch(e){}
  if (!forzar && est.abierta && Usuario.get()) return true;
  const r = await preguntar({titulo: 'Entrar a Order Desk', texto: 'Tu nombre queda en el historial de cada entrega que modifiques.',
    campos: [{nombre: 'nombre', etiqueta: 'Tu nombre', valor: Usuario.get() || ''},
             ...(est.requiere_clave ? [{nombre: 'clave', etiqueta: 'Clave de acceso', tipo: 'password'}] : [])],
    ok: 'Entrar', validar: v => v.nombre ? '' : 'Escribe tu nombre.'});
  if (!r) return false;
  Usuario.set(r.nombre);
  if (!est.requiere_clave) return true;
  const clave = r.clave || '';
  try {
    await api('POST', '/sesion', {clave, usuario: Usuario.get()});
    toast(`Hola ${Usuario.get()}`);
    await Store.refresh(); render();
    return true;
  } catch(e){ toast(e.message); return false; }
}

/* ============ Render y eventos ============ */
function render(){
  renderNav();
  const app = $('#app');
  if (!Store.loaded.size){
    pintar(app, Store.offline
      ? `<div class="panel empty"><h3>No hay conexión con el servidor</h3><p>Revisa que la plataforma esté abierta y recarga esta página.</p></div>`
      : `<div class="panel stack" style="padding:16px"><span class="skel" style="width:30%"></span><span class="skel"></span><span class="skel" style="width:70%"></span></div>`);
    return;
  }
  pintar(app, barraJob() + (UI.view === 'bandeja' ? vistaBandeja()
    : UI.view === 'cubicador' ? vistaCubicador()
    : UI.view === 'vev' ? vistaVev()
    : UI.view === 'fulfillment' ? vistaFulfillment()
    : UI.view === 'etiquetas' ? vistaEtiquetas()
    : UI.view === 'proyeccion' ? vistaProyeccion()
    : UI.view === 'importar' ? vistaImportar()
    : UI.view === 'config' ? vistaConfiguracion()
    : UI.view === 'miactividad' ? vistaMiActividad()
    : UI.view === 'admin' ? vistaAdmin()
    : vistaPedidos()));
  Visor.sincronizar();
  if (UI.view === 'admin') admPostRender();
  postRenderCub();
  moverIndicador();
}

document.addEventListener('click', ev => {
  const t = ev.target.closest('button'); if (!t) return;
  if (t.dataset.go){ go(t.dataset.go); return; }
  if (t.hasAttribute('data-close')){ dlg.close(); return; }
  if (t.dataset.flujo){ avanzarFlujo(t.dataset.flujo); return; }
  if (t.dataset.ocPedido){
    const campo = dlg.querySelector('[name="lsPedido"]'); if (campo) campo.value = t.dataset.ocPedido;
    mostrarPedidosSap(`<ul class="oc-lista">${t.closest('li').outerHTML}</ul>`); dErr(''); return;
  }
  if (t.dataset.sel){ UI.verConjunto = false; UI.sel = t.dataset.sel; const ps = Store.get('pedidos', t.dataset.sel); UI.sub = ps ? flujoDe(ps).tabSig : 'analisis'; render(); if (window.innerWidth <= 960) document.querySelector('.split > :last-child')?.scrollIntoView(); return; }
  if (t.dataset.sub){ cambiarSub(t.dataset.sub); return; }
  if (t.closest && t.closest('[data-ajustes]')) UI.verAjustes = true;   // no se cierra al recalcular
  if (t.hasAttribute('data-pregunta-ok')){ responderPregunta(); return; }
  if (t.dataset.abrir){ UI.sel = t.dataset.abrir; UI.sub = t.dataset.sub || 'analisis'; go('pedidos'); return; }
  if (t.dataset.gpaso){ marcarPasoGrupo(t.dataset.grupo, t.dataset.gpaso, t.dataset.forzar ? true : undefined); return; }
  if (t.dataset.paso){ marcarPaso(t.dataset.ent, t.dataset.paso, t.dataset.forzar ? true : undefined); return; }
  const a = t.dataset.act; const ent = t.dataset.ent;
  const ped = UI.sel && Store.get('pedidos', UI.sel);
  switch (a){
    case 'nuevoPedido': abrirPedido(null); break;
    case 'editarPedido': abrirPedido(UI.sel); break;
    case 'guardarPedido': guardarPedido(t.dataset.id); break;
    case 'borrarPedido': borrarPedido(t.dataset.id); break;
    case 'cerrarPedido': cerrarPedido(t.dataset.id); break;
    case 'guardarFactura': guardarFactura(t.dataset.grupo); break;
    case 'notaCreditoGrupo': notaCreditoGrupo(t.dataset.grupo); break;
    case 'notaCreditoEntrega': { const e = Store.get('entregas', t.dataset.ent), g = e && grupos().find(x => x.entregas.some(y => y.entrega === e.entrega)); if (g) notaCreditoGrupo(g.key); break; }
    case 'guardarNotaCredito': guardarNotaCredito(t.dataset.grupo); break;
    case 'anularNotaCredito': anularNotaCredito(t.dataset.ent, t.dataset.nc); break;
    case 'quitarFactura': quitarFactura(t.dataset.grupo); break;
    case 'reabrirPedido': reabrirPedido(t.dataset.id); break;
    case 'nuevaEntrega': if (ped) abrirEntrega(ped.pedido, null); break;
    case 'editarEntrega': abrirEntrega(Store.get('entregas', ent).pedido, ent); break;
    case 'guardarEntrega': guardarEntrega(t.dataset.ped, t.dataset.id, t.dataset.marcar); break;
    case 'editarGrupo': abrirGrupo(t.dataset.grupo); break;
    case 'guardarGrupo': guardarGrupo(t.dataset.grupo); break;
    case 'guardarCita': guardarCita(t.dataset.grupo); break;
    case 'reprogGrupo': abrirReprogramar(t.dataset.grupo); break;
    case 'guardarReprog': guardarReprog(t.dataset.grupo); break;
    case 'anular': anular(ent, true); break;
    case 'borrarEntregaSap': borrarEnSap('entrega', t.dataset.ent); break;
    case 'ensayoEntregas': { const p = Store.get('pedidos', UI.sel); if (p) crearEntregasSap(p.pedido, true); break; }
    case 'crearEntregas': { const p = Store.get('pedidos', UI.sel); if (p) crearEntregasSap(p.pedido, false); break; }
    case 'crearGrupoSap': crearGrupoSap((t.dataset.ents || '').split(',').filter(Boolean), false, t.dataset.cam); break;
    case 'citaGrupo': citaCamionSap([t.dataset.grupo]); break;
    case 'ensayoGrupo': crearGrupoSap((t.dataset.ents || '').split(',').filter(Boolean), true, t.dataset.cam); break;
    case 'borrarGrupoSap': borrarEnSap('grupo', t.dataset.num); break;
    case 'reactivar': anular(ent, false); break;
    case 'toggle': UI.open.has(ent) ? UI.open.delete(ent) : UI.open.add(ent); render(); break;
    case 'exportarKam': dlg.close(); descargarKam(t.dataset.ped); break;
    case 'actualizarYExportar': actualizarYExportar(t.dataset.ped); break;
    case 'verSuministro': cambiarSub('entregas'); break;
    case 'plegarEntrega': UI.plegadas.has(ent) ? UI.plegadas.delete(ent) : UI.plegadas.add(ent); render(); break;
    case 'irEntrega': {                       // del grupo a la entrega que lo forma (aunque sea de otro pedido del camión)
      const e = Store.list('entregas').find(x => safeId(x.entrega) === ent); if (!e) break;
      UI.sel = safeId(e.pedido); UI.plegadas.delete(ent); UI.sub = ''; cambiarSub('entregas');
      setTimeout(() => { const el = document.querySelector(`[data-k="e-${ent}"]`); if (el) el.scrollIntoView({block: 'start', behavior: 'smooth'}); }, 60); break; }
    case 'notasGrupo': { const k = t.dataset.grupo; UI.notasAbiertas.has(k) ? UI.notasAbiertas.delete(k) : UI.notasAbiertas.add(k); render();
      if (UI.notasAbiertas.has(k)) setTimeout(() => { const i = document.querySelector(`[data-nota="${CSS.escape(k)}"]`); if (i) i.focus(); }, 30); break; }
    case 'agregarNota': agregarNota(t.dataset.grupo); break;
    case 'borrarNota': borrarNota(t.dataset.id); break;
    case 'plegarTodas': Store.list('entregas').filter(x => x.pedido === (UI.sel && (Store.get('pedidos', UI.sel) || {}).pedido)).forEach(x => UI.plegadas.add(safeId(x.entrega))); render(); break;
    case 'expandirTodas': Store.list('entregas').filter(x => x.pedido === (UI.sel && (Store.get('pedidos', UI.sel) || {}).pedido)).forEach(x => UI.plegadas.delete(safeId(x.entrega))); render(); break;
    case 'logEntrega': UI.entLog.has(ent) ? UI.entLog.delete(ent) : UI.entLog.add(ent); render(); break;
    case 'verCubEntrega': { const e = Store.list('entregas').find(x => safeId(x.entrega) === ent);
      if (!e) break;
      if (UI.entCub === ent){ UI.entCub = null; render(); break; }
      UI.entCub = ent; cargarCubEntrega(e.entrega, true); render();
      break; }
    case 'pdfEntrega': pdfEntrega(t.dataset.num); break;
    case 'exportProy': exportarProyeccion(); break;
    case 'marcarProy': marcarProyeccion(); break;
    case 'plantilla': plantilla(); break;
    case 'cargarImp': cargarImportacion(); break;
    case 'cargarPkg': cargarPaquete(); break;
    case 'borrarArchivo': borrarArchivo(t.dataset.id); break;
    case 'borrarKit': borrarKit(t.dataset.sku); break;
    case 'cerrarTarea': cerrarTarea(t.dataset.clave, t.dataset.titulo); break;
    case 'restaurarTareas': restaurarTareas(); break;
    case 'guardarConexion': guardarConexion(); break;
    case 'probarConexion': probarConexion(); break;
    case 'nuevoCliente': UI.cliEdit = {nuevo:true, pallet:[120,100,140], canal:'RETAIL', region:'RM'}; render(); break;
    case 'editarCliente': UI.cliEdit = (UI.clientes || []).find(x => x.nombre === t.dataset.nombre); render(); break;
    case 'cancelarCliente': UI.cliEdit = null; render(); break;
    case 'guardarCliente': {
      const v = n => (document.querySelector(`[name="${n}"]`) || {}).value;
      const chk = n => !!(document.querySelector(`[name="${n}"]`) || {}).checked;
      guardarCliente(v('cliNombre').trim().toUpperCase(), {
        grupo_sop: v('cliGrupo'), codigo: v('cliCodigo'), canal: v('cliCanal'), region: v('cliRegion'),
        pallet: [+v('cliPL'), +v('cliPW'), +v('cliPH')], caja_master: v('cliCM'),
        calefon_aparte: chk('cliCalefon'), hibrido: chk('cliHibrido'), pallet_por_producto: chk('cliPorProducto'), notas: v('cliNotas')});
      break; }
    case 'abrirLecturaSap': abrirLecturaSap(); break;
    case 'abrirAnalisis': abrirLecturaSap('analizar'); break;
    case 'actualizarSql': actualizarSql(t.dataset.ped, true); break;
    case 'cambiarUsuario': pedirSesion(true); break;
    case 'guardarCamiones': guardarCamiones(false); break;
    case 'juntarModo': UI.juntar = !UI.juntar; if (!UI.juntar){ UI.juntarSel.clear(); } render(); break;
    case 'cubicarJuntos': cubicarJuntos(); break;
    case 'traerQuedo': traerQuedo(t.dataset.ped); break;
    case 'traerTodos': traerTodos(); break;
    case 'quitarJuntar': UI.juntarSel.delete(t.dataset.ped); render(); break;
    case 'verConjunto': if (t.dataset.cid) abrirConjuntoDe(t.dataset.cid); else { UI.verConjunto = true; render(); } break;
    case 'salirConjunto': UI.verConjunto = false; render(); break;
    case 'entregasConjunto': entregasConjunto(!!t.dataset.ensayo); break;
    case 'gruposConjunto': gruposConjunto(); break;
    case 'restablecerCamiones': guardarCamiones(true); break;
    case 'pdfPedido': pdfPedido(t.dataset.ped); break;
    case 'pdfConjunto': pdfConjunto(); break;
    case 'verVisorCub': UI.verVisorCub = !UI.verVisorCub; render(); break;
    case 'verPredist': UI.verPredist = !UI.verPredist; render(); break;
    case 'guardarPredist': { const p = Store.get('pedidos', UI.sel);
      const ta = document.querySelector('[data-predist]');
      if (p && ta) guardarPredist(p.pedido, ta.value); break; }
    case 'cubicar': { const p = Store.get('pedidos', UI.sel);
      if (p) cubicar(p.pedido, opcionesCub(UI.cubicaje[p.pedido] || {}, p.pedido)); break; }
    case 'actualizarBases': actualizarBases(); break;
    case 'cubVolver': pedirCalculo(true); break;
    case 'vevVolver': vevPedirCalculo(true); break;
    case 'volverSugerencia': { const p = Store.get('pedidos', UI.sel);
      if (p) cubicar(p.pedido, opcionesCub(UI.cubicaje[p.pedido] || {}, p.pedido)); break; }
    case 'cubVeh': { const p = Store.get('pedidos', UI.sel); if (!p) break;
      const cb = UI.cubicaje[p.pedido] || {}, v = t.dataset.veh || '';
      if (vehiculoDe(cb, p.pedido) === v) break;
      UI.cubVeh[p.pedido] = v;                                                         // cambiar de vehículo recalcula al momento
      cubicar(p.pedido, opcionesCub(cb, p.pedido)); break; }
    case 'cubMix': { const p = Store.get('pedidos', UI.sel); if (!p) break;
      const cb = UI.cubicaje[p.pedido] || {};
      UI.cubOpts.mix = !(UI.cubOpts.mix ?? cb.mezclar_pallets);                       // el marcador recalcula al momento
      cubicar(p.pedido, opcionesCub(cb, p.pedido)); break; }
    case 'cubProducto': { const p = Store.get('pedidos', UI.sel); if (!p) break;
      const cb = UI.cubicaje[p.pedido] || {};
      UI.cubOpts.por_producto = !(UI.cubOpts.por_producto ?? cb.mda_por_producto);
      cubicar(p.pedido, opcionesCub(cb, p.pedido)); break; }
    case 'conjProducto': { const o = UI.conjOpts = UI.conjOpts || {}; o.por_producto = !(o.por_producto ?? (UI.conjunto || {}).mda_por_producto); cubicarJuntos(); break; }
    case 'conjMix': { const o = UI.conjOpts = UI.conjOpts || {}; o.mix = !(o.mix ?? (UI.conjunto || {}).mezclar_pallets); cubicarJuntos(); break; }
    case 'analizarSap': analizarSap(); break;
    case 'resetCarga': { const p = Store.get('pedidos', UI.sel); if (p) ajustarCarga(p.pedido, t.dataset.sku, ''); break; }
    case 'leerSap': leerSap(); break;
    case 'verArchivo': UI.verArchivo = UI.verArchivo === +t.dataset.id ? null : +t.dataset.id; render(); break;
    case 'desasignar': asignarArchivo(t.dataset.id, ''); break;
    case 'actualizarBases': actualizarBases(); break;
    case 'usarOcSap': usarOcSap(); break;
    case 'reanalizarCliente': { const p = Store.get('pedidos', UI.sel); if (p) reanalizarPorCliente(p.pedido, ''); break; }
    case 'autorizarExceso': autorizarExceso(); break;
    case 'limitarAlPlan': limitarAlPlan(); break;
    case 'descartarPkg': UI.pkg = null; render(); break;
  }
});
document.addEventListener('paste', ev => {
  const txt = ev.clipboardData ? ev.clipboardData.getData('text') : '';
  const enCampo = ev.target.closest && ev.target.closest('input, textarea:not([data-pkg])');
  if (enCampo || !txt || !txt.includes('"od-traz"')) return;
  ev.preventDefault();
  if (dlg.open) dlg.close();
  recibirPaquete(txt);
});
// Los buscadores no se disparan mientras escribes: hay que presionar Enter
document.addEventListener('keydown', ev => {
  const el = ev.target;
  if (ev.key !== 'Enter') return;
  if (el.matches && el.matches('[name="lsOc"]')){ ev.preventDefault(); buscarPorOc(el.value.trim()); return; }
  if (el.matches && el.matches('[data-nota]')){ ev.preventDefault(); agregarNota(el.dataset.nota); return; }
  if (el.matches && el.matches('[data-q]')){ ev.preventDefault(); UI.q = el.value; render(); }
  else if (el.matches && el.matches('[data-buscarmed]')){ ev.preventDefault(); UI.medidasBuscar = el.value; cargarMedidas(); }
  else if (el.matches && el.matches('[data-buscarkit]')){ ev.preventDefault(); UI.kitsBuscar = el.value; cargarKits(); }
});
document.addEventListener('toggle', ev => {
  if (ev.target.matches && ev.target.matches('[data-ajustes]')) UI.verAjustes = ev.target.open;
}, true);
/* Con el redibujado por diferencias ya no se pierde el foco: la lista filtra mientras escribes */
document.addEventListener('input', ev => {
  if (ev.target.matches && ev.target.matches('[data-q]')){ UI.q = ev.target.value; renderSoon(); }
  if (ev.target.matches && ev.target.matches('[data-nota]')) UI.notaBorrador[ev.target.dataset.nota] = ev.target.value;      // el borrador no se pierde al redibujar
});
document.addEventListener('change', async ev => {
  const el = ev.target;
  if (el.matches('[data-cliente]')){ UI.cliente = el.value; render(); }
  else if (el.matches('[name="lsPedido"]') && dlg.open) vistaPreviaPedido(el.value);
  else if (el.matches('[name="pedido"]') && dlg.open && !el.readOnly) autocompletarOc(el.value);
  else if (el.matches('[data-abiertos]')){ UI.soloAbiertos = el.checked; render(); }
  else if (el.matches('[data-pdesde]')){ UI.pDesde = el.value || '0000-00-00'; render(); }
  else if (el.matches('[data-phasta]')){ UI.pHasta = el.value; render(); }
  else if (el.matches('[data-pporconf]')){ UI.pPorConf = el.checked; render(); }
  else if (el.matches('[data-paso-analisis]')){ cambiarPasoAnalisis(el.dataset.pasoAnalisis, el.checked); }
  else if (el.matches('[data-analista]')){ const c = clone(config()); c.analista = el.value.trim(); if (await save('config', 'app', c)) toast('Analista guardado'); }
  else if (el.matches('[data-predistimport]') && el.files[0]){ await importarPredist(el, el.dataset.predistimport); el.value = ''; }
  else if (el.matches('[data-medidas]') && el.files[0]){ await importarMedidas(el); el.value = ''; }
  else if (el.matches('[data-kits]') && el.files[0]){ await importarKits(el); el.value = ''; }
  else if (el.matches('[data-kitmezcla]')){ await cambiarMezclaKits(el.checked); }
  else if (el.matches('[data-subir]') && el.files[0]){ await subirArchivo(el); el.value = ''; }
  else if (el.matches('[data-asignar]') && el.value){ await asignarArchivo(el.dataset.asignar, el.value); }
  else if (el.matches('[data-cubmodo]')){ UI.cubOpts.modo = el.value; render(); }
  else if (el.matches('[data-cubcm]')){ UI.cubOpts.caja_master = el.value; }
  else if (el.matches('[data-cubh2]')){ UI.cubOpts.piso_pallet = el.value; }
  else if (el.matches('[data-cubflujo]')){ UI.cubOpts.flujo = el.value; }
  else if (el.matches('[data-carga]')){ const p = Store.get('pedidos', UI.sel); if (p) await ajustarCarga(p.pedido, el.dataset.carga, el.value); }
  else if (el.matches('[data-file]') && el.files[0] && /\.json$/i.test(el.files[0].name)){
    recibirPaquete(await el.files[0].text());
  }
  else if (el.matches('[data-file]') && el.files[0]){
    if (!await asegurarXLSX()) return toast('No se pudo cargar el lector de Excel');
    try { const buf = await el.files[0].arrayBuffer(); UI.imp = analizarLibro(XLSX.read(buf, {type:'array', cellDates:true})); render(); }
    catch(e){ toast('No se pudo leer el archivo. ¿Es un Excel válido?'); }
  }
});

render();
Sesion.iniciar().catch(() => {}).then(() => { if (!E.res){ document.body.classList.remove('entrando'); $('.app').inert = false; } Store.init().then(retomarTrabajo); });   // primero quién eres, después se carga todo

/* ---- Carga por sobre el plan SOP: autorización por lote ---- */
async function autorizarExceso(){
  const p = Store.get('pedidos', UI.sel), a = p && UI.analisis[p.pedido]; if (!a || !a.resultado) return;
  const filas = a.resultado.filas.filter(f => f.carga_calculada < f.qty_entrega && f.carga < f.qty_entrega);
  if (!filas.length) return;
  const extra = filas.reduce((x, f) => x + (f.qty_entrega - f.carga), 0);
  const r = await preguntar({titulo: 'Exceder el plan SOP', texto: `Vas a cargar <b>${fmt(extra)}</b> unidades por sobre lo que deja el plan en <b>${filas.length}</b> producto(s). Queda registrado a tu nombre.`, ok: 'Autorizar'});
  if (!r) return;
  await ajustarLote(p.pedido, Object.fromEntries(filas.map(f => [f.sku, f.qty_entrega])));
  toast('Carga ajustada a lo pedido');
}
async function limitarAlPlan(){
  const p = Store.get('pedidos', UI.sel), a = p && UI.analisis[p.pedido]; if (!a || !a.resultado) return;
  const filas = a.resultado.filas.filter(f => f.carga_calculada < f.qty_entrega && f.ajustada);
  if (filas.length) await ajustarLote(p.pedido, Object.fromEntries(filas.map(f => [f.sku, null])));
}
async function actualizarBases(){
  toast('Consultando SQL Server…');
  try { const r = await api('POST', '/bases/actualizar'); toast(r.ok ? 'Bases actualizadas' : r.mensaje); }
  catch(e){ toast(e.message); }
}

/* ---- Notas de grupo ---- */
async function agregarNota(clave){
  const texto = (UI.notaBorrador[clave] || '').trim();
  if (!texto) return toast('Escribe la nota');
  try {
    await api('POST', '/notas', {clave, texto}); delete UI.notaBorrador[clave];
    const campo = document.querySelector(`[data-nota="${CSS.escape(clave)}"]`); if (campo) campo.value = '';      // el redibujado conserva lo escrito: se vacía aparte
    await Store.refresh();
  }
  catch(e){ toast(e.message); return; }
  setTimeout(() => { const i = document.querySelector(`[data-nota="${CSS.escape(clave)}"]`); if (i) i.focus(); }, 30);       // para dejar otra seguida
}
async function borrarNota(id){
  try { await api('DELETE', '/notas/' + id); await Store.refresh(); } catch(e){ toast(e.message); }
}
