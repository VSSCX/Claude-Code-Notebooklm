/* Acciones en SAP, clientes, Base de Medidas y archivos.
   Parte de la interfaz de Trazabilidad Order Desk. */

/* ============ Acciones en SAP (todo nativo: la plataforma no abre Excel) ============ */
/* Barra fija arriba de cualquier pantalla mientras SAP trabaja: qué paso va, desde cuándo y qué no hacer.
   Antes el avance solo se veía dentro del pedido abierto; analizando un pedido nuevo no había dónde mirar. */
const PASOS_ANALISIS = ['Revisión previa', 'Leer pedido en SAP', 'Qty en entrega', 'Cálculo de saldos', 'Stock'];
function barraJob(){
  const j = UI.job; if (!j || j.estado !== 'en_curso') return '';
  const m = /^(\d)\/4\b\s*(.*)$/.exec(j.progreso || '');
  const esAnalisis = ['analizar_pedido'].includes(j.accion) && m;
  const actual = esAnalisis ? +m[1] : -1;
  const pasos = esAnalisis ? `<ol class="job-pasos" aria-label="Pasos del análisis">${PASOS_ANALISIS.map((n, i) =>
    `<li class="${i < actual ? 'hecho' : i === actual ? 'ahora' : ''}"${i === actual ? ' aria-current="step"' : ''}><i>${i < actual ? ICON.check : i + 1}</i>${n}</li>`).join('')}</ol>` : '';
  const detalle = esAnalisis ? m[2] : (j.progreso || '');
  const aviso = ['analizar_pedido', 'sap_leer_pedido'].includes(j.accion) ? 'No uses el mouse ni el teclado sobre SAP hasta que termine.' : '';
  return `<section class="job-bar" role="status" aria-live="polite" data-k="job-bar">
    <div class="job-top"><span class="job-spin" aria-hidden="true"></span><b>${esc(j.label)}</b>
      <span class="small muted">desde ${esc(j.inicio.slice(11, 16))}</span>${j.reconectando ? ' <span class="tag err">Reconectando con la plataforma…</span>' : ''}</div>
    ${pasos}
    <div class="small">${detalle ? esc(detalle) + ' · ' : ''}${esc(aviso || (j.accion === 'analizar_pedido' ? '' : 'Si Excel muestra un mensaje, ciérralo para que termine.'))}</div>
  </section>`;
}
function estadoJob(){
  const j = UI.job; if (!j) return '';
  if (j.estado === 'en_curso') return '';            // el avance está en la barra fija de arriba (barraJob)
  if (j.estado === 'ok') return `<p class="small"><span class="tag ok">Listo</span> ${esc(j.label)}: ${esc(j.resultado || 'terminó')}</p>`;
  return `<p class="small"><span class="tag err">Error</span> ${esc(j.label)}: ${esc(j.error)}${j.paso ? ` <span class="muted">(se detuvo en: ${esc(j.paso)})</span>` : ''}</p>`;
}
/* Sigue un trabajo de SAP hasta que termine. Un fallo pasajero de red (o de sesión) ya no da el trabajo por perdido:
   antes el primer error de consulta cortaba el seguimiento, la pantalla se quedaba sin resultado y parecía que
   el análisis había terminado solo. */
async function seguirJob(){
  let fallos = 0;
  while (UI.job && UI.job.estado === 'en_curso'){
    await new Promise(r => setTimeout(r, 1500));
    try { const j = await api('GET', '/acciones/trabajos/' + UI.job.id); UI.job = j; fallos = 0; }
    catch(e){
      if (e.status === 404){
        UI.job = {...UI.job, estado: 'error', paso: UI.job.progreso, reconectando: false,
          error: 'La plataforma se reinició mientras SAP trabajaba y el trabajo se perdió. Vuelve a lanzarlo.'};
        break;
      }
      if (!(Sesion.conCuentas() && !Sesion.cuenta)) fallos++;       // mientras se vuelve a entrar no se cuenta como fallo
      if (fallos >= 40){
        UI.job = {...UI.job, estado: 'error', paso: UI.job.progreso, reconectando: false,
          error: 'Se perdió la conexión con la plataforma y no volvió en un minuto. El trabajo puede haber terminado: revisa el pedido o vuelve a lanzarlo.'};
        break;
      }
      UI.job.reconectando = true; render(); continue;
    }
    render();
  }
  render();
  if (UI.job && UI.job.estado === 'ok') await Store.refresh();
  else if (UI.job && UI.job.estado === 'error') toast(UI.job.error);
}
/* Si se recarga la página mientras SAP trabaja, se retoma el seguimiento */
async function retomarTrabajo(){
  if (UI.job) return;
  let lista = [];
  try { lista = await api('GET', '/acciones/trabajos'); } catch(e){ return; }
  const j = lista.find(x => x.estado === 'en_curso'); if (!j) return;
  UI.job = j; render(); toast('Hay una acción de SAP en curso: sigo mostrándote cómo va');
  const eraAnalisis = j.accion === 'analizar_pedido';
  await seguirJob();
  if (eraAnalisis) cierreAnalisis();
}
/* Clientes para elegir: los de Configuración (con su código de solicitante) y los que ya tienen pedidos. Se puede escribir otro. */
function opcionesClientes(){
  return [...new Set([...(UI.clientes || []).map(x => x.nombre), ...clientes()].filter(Boolean))].sort();
}
/* Atajos de un clic: los clientes con más pedidos (el campo sigue aceptando cualquier otro) */
function chipsClientes(){
  const uso = {}; Store.list('pedidos').forEach(p => { if (p.cliente) uso[p.cliente] = (uso[p.cliente] || 0) + 1; });
  const lista = opcionesClientes().sort((a, b) => (uso[b] || 0) - (uso[a] || 0) || a.localeCompare(b)).slice(0, 8);
  return lista.map(c => `<button type="button" class="btn sm" data-cli-pick="${esc(c)}">${esc(c)}</button>`).join('');
}
document.addEventListener('click', ev => {
  const b = ev.target.closest && ev.target.closest('[data-cli-pick]'); if (!b) return;
  const campo = dlg.querySelector('[name="lsCliente"]'); if (!campo) return;
  campo.value = b.dataset.cliPick; campo.dispatchEvent(new Event('input', {bubbles: true})); campo.focus();
});
function avisoCliente(){
  const campo = dlg.querySelector('[name="lsCliente"]'), nota = dlg.querySelector('[data-cli-aviso]'); if (!campo || !nota) return;
  const v = campo.value.trim().toUpperCase();
  const conf = (UI.clientes || []).find(x => x.nombre.toUpperCase() === v);
  nota.textContent = !v || !UI.clientes ? '' : !conf ? 'Este cliente no está en Configuración → Clientes: agrégalo con su código de solicitante para poder analizar.'
    : !conf.codigo ? 'A este cliente le falta el código de solicitante en Configuración → Clientes.' : '';
}
document.addEventListener('input', ev => { if (ev.target.matches && ev.target.matches('#dlg [name="lsCliente"]')) avisoCliente(); });
function abrirLecturaSap(modo){
  if (!UI.pasosAn) cargarPasosAnalisis();
  const p = UI.sel && Store.get('pedidos', UI.sel);
  const cfg = config();
  const analizar = modo === 'analizar';
  abrirDlg(analizar ? 'Analizar pedido (VL01N + ZSD001_03 + MMBE)' : 'Leer pedido desde SAP (directo, sin Excel)', `
    <p style="margin-top:0" class="small">${analizar
      ? 'Hace en un solo paso lo del botón 01 del Excel: lee el pedido en VL01N, trae la Qty en entrega de ZSD001_03, calcula saldo SOP, carga y alertas, y consulta MMBE solo para los SKU con alerta. Sin mensajes que aceptar.'
      : 'Abre VL01N con tu sesión de SAP y trae las posiciones del pedido.'} <b>Solo lee</b>: no crea ni modifica nada en SAP. Mientras corre, no uses el mouse ni el teclado sobre SAP.</p>
    ${analizar && pasosDesactivados().length ? `<p class="small"><span class="tag warn">Pasos desactivados</span> Este análisis se saltará: ${pasosDesactivados().map(esc).join(' y ')} (Configuración → Pasos del análisis).</p>` : ''}
    <div class="fgrid">
      <label class="f">N° de pedido<input type="text" name="lsPedido" value="${esc(p ? p.pedido : '')}"></label>
      <label class="f">…o la orden de compra<input type="text" name="lsOc" placeholder="OC del cliente y Enter"></label>
      <label class="f">Puesto de expedición<input type="text" name="lsPuesto" value="${esc(cfg.puesto || 'PN01')}"></label>
      <label class="f">Fecha de picking<input type="date" name="lsFecha" value="${new Date().toISOString().slice(0,10)}"></label>
      <label class="f">Cliente<input type="text" name="lsCliente" list="dl-cli2" autocomplete="off" placeholder="Elige o escribe un cliente" value="${esc(p ? p.cliente : (UI.cliente || ''))}"></label>
    </div>
    <div class="oc-res" data-oc-res aria-live="polite"></div>
    <div class="row tight" data-cli-chips style="margin-top:8px">${chipsClientes()}</div>
    <p class="small muted" data-cli-aviso aria-live="polite" style="margin:6px 0 0;min-height:18px"></p>
    <datalist id="dl-cli2">${opcionesClientes().map(c => `<option value="${esc(c)}">`).join('')}</datalist>`,
    `<button class="btn primary" data-act="${analizar ? 'analizarSap' : 'leerSap'}">${analizar ? 'Analizar' : 'Leer desde SAP'}</button>`);
  if (!UI.clientes) cargarClientes().then(() => {                       // el desplegable se completa apenas llegan los clientes
    const dl = dlg.querySelector('#dl-cli2'); if (dl) dl.innerHTML = opcionesClientes().map(c => `<option value="${esc(c)}">`).join('');
    const ch = dlg.querySelector('[data-cli-chips]'); if (ch) ch.innerHTML = chipsClientes();
    avisoCliente();
  });
  else avisoCliente();
}
async function analizarSap(){
  const body = {puesto:dval('lsPuesto').toUpperCase(), fecha:dval('lsFecha'), cliente:dval('lsCliente')};
  const pedido = dval('lsPedido');
  if (!pedido) return dErr('Ingresa el N° de pedido.');
  if (!body.cliente) return dErr('Ingresa el cliente.');
  dlg.close();
  const cfg = clone(config()); if (cfg.puesto !== body.puesto){ cfg.puesto = body.puesto; save('config', 'app', cfg); }
  await lanzarAnalisis(pedido, body);
}
async function lanzarAnalisis(pedido, body){
  try { UI.job = await api('POST', `/analisis/${encodeURIComponent(pedido)}`, body); render(); }
  catch(e){ toast(e.message); return; }
  await seguirJob();
  cierreAnalisis();
}
/* Qué tan frescos son los datos de SAP de un análisis (stock, cantidades y Qty en entrega se leen en ese momento) */
const HORAS_VIEJO = 2;
function edadAnalisis(hora){
  if (!hora || hora.indexOf('T') < 0) return null;
  const d = new Date(hora); if (isNaN(d)) return null;
  const h = Math.max(0, (Date.now() - d) / 36e5), hh = d.toTimeString().slice(0, 5);
  const cuando = d.toDateString() === new Date().toDateString() ? `hoy ${hh}` : `${fmtFecha(hora.slice(0, 10))} ${hh}`;
  const hace = h < 1 ? `hace ${Math.max(1, Math.round(h * 60))} min` : h < 48 ? `hace ${Math.round(h)} h` : `hace ${Math.round(h / 24)} días`;
  return {cuando, hace, horas: h, vieja: h > HORAS_VIEJO};
}
setInterval(() => { if (!document.hidden && UI.view === 'pedidos' && UI.sel && UI.sub === 'analisis') render(); }, 60000);   // el «hace X h» sigue corriendo
const URL_KAM = pedido => `/api/analisis/${encodeURIComponent(pedido)}/excel`;
function descargarKam(pedido){ const a = document.createElement('a'); a.href = URL_KAM(pedido); a.download = ''; document.body.appendChild(a); a.click(); a.remove(); }
/* Antes de exportar para un KAM: si los datos de SAP tienen horas, se ofrece actualizarlos */
document.addEventListener('click', ev => {
  const b = ev.target.closest && ev.target.closest('[data-exp-kam]'); if (!b) return;
  const p = UI.sel && Store.get('pedidos', UI.sel); const an = p && flujoDe(p).an;
  const e = an && edadAnalisis(an.generado_hora);
  if (!e || !e.vieja) return;                                  // datos de hace poco: baja el archivo directamente
  ev.preventDefault();
  abrirDlg('Los datos de SAP tienen horas', `<p class="prose">El análisis de este pedido es de <b>${esc(e.cuando)}</b> (${esc(e.hace)}). El <b>stock</b> y lo que está <b>en entrega en SAP</b> pueden haber cambiado desde entonces.
      El plan SOP, la próxima liberación, el control de calidad y las entregas de la plataforma se actualizan solos al exportar.</p>`,
    `<button class="btn" data-act="exportarKam" data-ped="${esc(p.pedido)}">Exportar así</button>
     <button class="btn primary" data-act="actualizarYExportar" data-ped="${esc(p.pedido)}">Actualizar desde SAP y exportar</button>`);
});
function actualizarYExportar(pedido){
  dlg.close(); UI.exportarAlTerminar = pedido; abrirLecturaSap('analizar');
}
function cierreAnalisis(){
  const j = UI.job; if (!j) return;
  if (j.estado === 'ok' && j.datos){
    const d = j.datos;
    const sinPlan = !!(d.sin_sql && d.sin_sql.plan);
    j.resultado = `${d.posiciones} productos analizados${d.completos ? ` (${d.completos} ya completos en entregas)` : ''} · ${sinPlan ? 'SIN cruce con el plan SOP (sin conexión a SQL Server)' : d.limitadas + ' limitados por el plan'} · ${d.alertadas} con alerta` + (d.export_ruta ? ` · Qty en entrega guardada en ${d.export_ruta}` : '') + (d.sesion_sap ? ` · SAP ${d.sesion_sap}` : '');
    if ((d.omitidos || []).length) Avisos.agregar('warn', `Pedido ${d.pedido} analizado sin ${d.omitidos.map(k => PASOS_OPCIONALES[k] ? PASOS_OPCIONALES[k][0] : k).join(' ni ')}`,
      'Esos pasos están desactivados en Configuración → Pasos del análisis, así que el análisis quedó incompleto.', []);
    if (d.sin_sql && (d.sin_sql.plan || d.sin_sql.disponibilidad)) Avisos.agregar('error', `Pedido ${d.pedido} analizado sin conexión a SQL Server`,
      (sinPlan ? 'No se cruzó con el plan SOP: la carga no está limitada por el plan. ' : '') + (d.sin_sql.disponibilidad ? 'Faltan la primera disponibilidad y, si no venía en ZSD001_03, la OC. ' : '') + 'Lo de SAP sí se leyó.',
      ['Revisa la VPN o la red y la conexión en Configuración, y vuelve a analizar antes de crear entregas.']);
    if (d.suministro_nuevo) Avisos.agregar('info', `Pedido ${d.pedido}: se abrió el suministro ${d.suministro}`,
      'Lo que ya se suministró queda registrado en el suministro anterior, con sus entregas y su cubicaje. Este análisis trabaja solo lo que se liberó ahora.', []);
    if (d.export_aviso) Avisos.agregar('info', 'La copia de la Qty en entrega no quedó guardada', d.export_aviso, ['El análisis sí terminó con los datos leídos de SAP.']);
    else if (d.aviso_sap) toast(d.aviso_sap);
    delete UI.analisis[d.pedido]; delete UI.cubicaje[d.pedido]; UI.autoCub[d.pedido] = false;
    if (UI.exportarAlTerminar === d.pedido){ UI.exportarAlTerminar = null; setTimeout(() => descargarKam(d.pedido), 400); }
    if (!UI.juntar){ UI.sel = safeId(d.pedido); UI.sub = 'analisis'; UI.view = 'pedidos'; }      // juntando pedidos se queda en el panel
    render();
  } else if (j.estado === 'error'){
    UI.exportarAlTerminar = null;
    // un aviso que no se va solo: el motivo y el paso en que se detuvo (el toast desaparecía en segundos)
    Avisos.agregar('error', 'El análisis no terminó', j.error || '', j.paso ? [`Se detuvo en: ${j.paso}`] : []);
  }
}

/* ---- Pestaña Análisis (igual a la hoja 02_Posiciones) ---- */
UI.analisis = {};
async function cargarAnalisis(pedido){
  UI.analisis[pedido] = {cargando:true}; render();
  try { UI.analisis[pedido] = await api('GET', `/analisis/${encodeURIComponent(pedido)}`); }
  catch(e){ UI.analisis[pedido] = {error:e.message}; }
  render();
}
/* Lo que se mueve solo (plan SOP, disponibilidad, control de calidad) y las entregas se actualizan sin entrar a SAP.
   Solo el stock (MMBE) y la Qty en entrega de SAP piden «Volver a analizar». */
UI.sqlIntento = {}; UI.sqlCargando = {};
const MIN_ACTUALIZAR_SQL = 0.5;                  // minutos: con el análisis abierto, el plan SOP y el control de calidad se miran cada ~30 s
const cargaTotal = a => a && a.resultado ? a.resultado.filas.reduce((x, f) => x + f.carga, 0) : 0;
const firmaAnalisis = a => a && a.resultado ? JSON.stringify([a.resultado.filas.map(f => [f.sku, f.carga, f.saldo, f.control_calidad, f.alertas, f.disponibilidad]), (a.completos || []).length]) : '';
async function actualizarSql(pedido, manual){
  if (UI.sqlCargando[pedido]) return;
  UI.sqlCargando[pedido] = true; UI.sqlIntento[pedido] = Date.now();
  if (manual) render();                                     // solo la persona que lo pide ve «actualizando…»; el automático es silencioso
  const antes = UI.analisis[pedido], firma = firmaAnalisis(antes), carga = cargaTotal(antes);
  try {
    const nuevo = await api('POST', `/analisis/${encodeURIComponent(pedido)}/actualizar`);
    UI.analisis[pedido] = nuevo;
    if (cargaTotal(nuevo) !== carga){ delete UI.cubicaje[pedido]; Store.refresh(); }    // la carga cambió: el cubicaje y el flujo se vuelven a pedir
    if (manual){ const e = nuevo.sql_estado || {}; toast(e.ok ? 'Plan SOP, control de calidad y entregas al día' : 'Sin conexión a SQL Server: se muestran los datos de antes'); }
    UI.sqlCargando[pedido] = false;
    if (manual || firmaAnalisis(nuevo) !== firma || (antes && antes.sql_estado && antes.sql_estado.ok !== (nuevo.sql_estado || {}).ok)) render();
    else renderSoon();
    return;
  } catch(e){ if (manual) toast(e.message); }
  UI.sqlCargando[pedido] = false; render();
}
/* Mientras el análisis está abierto, se mira cada ~30 s sin que nadie tenga que presionar nada */
setInterval(() => {
  if (document.hidden || UI.view !== 'pedidos' || UI.sub !== 'analisis' || !UI.sel) return;
  const p = Store.get('pedidos', UI.sel), a = p && UI.analisis[p.pedido];
  if (a && a.resultado && sqlVencido(p.pedido, a)) actualizarSql(p.pedido);
}, 10000);
/* Al mirar el análisis se pone al día solo (cada pocos minutos), salvo que la persona esté escribiendo */
function sqlVencido(pedido, a){
  if (UI.sqlCargando[pedido] || (UI.job && UI.job.estado === 'en_curso') || dlg.open) return false;
  if (document.activeElement && document.activeElement.closest && document.activeElement.closest('.tbl input')) return false;
  const ult = Math.max(UI.sqlIntento[pedido] || 0, a.sql_actualizado ? new Date(a.sql_actualizado).getTime() || 0 : 0);
  return Date.now() - ult > MIN_ACTUALIZAR_SQL * 60000;
}
async function ajustarCarga(pedido, sku, valor){ return ajustarLote(pedido, {[sku]: valor === '' ? null : valor}); }
async function ajustarLote(pedido, ajustes){
  try {
    const r = await api('PUT', `/analisis/${encodeURIComponent(pedido)}/carga`, {ajustes});
    UI.analisis[pedido] = r;
    if (r.cubicaje) UI.cubicaje[pedido] = r.cubicaje;      // cubicaje y visor en vivo
    render();
    Store.refresh();
  } catch(e){ toast(e.message); render(); }
}
const TAG_ALERTA = {'Sin stock':'err', 'Stock parcial':'warn', 'Limitado SOP':'warn', 'Completo':'ok'};
const PIP_ALERTA = {'Sin stock':'err', 'Stock parcial':'warn', 'Limitado SOP':'lim', 'Completo':'ok'};
const ICONO_ALERTA = Object.fromEntries(Object.entries(PIP_ALERTA).map(([k, t]) => [k, `<span class="pip ${t}"></span>`]));
/* Lo primero que se ve al analizar: qué productos limitó el plan SOP y si se puede exceder */
function avisosAnalisis(p, a, r){
  const out = [];
  const omitidos = a.omitidos || [];
  if (omitidos.length){
    const efecto = [omitidos.includes('zsd') ? '<b>Qty en entrega:</b> no se descontó lo que el cliente ya tiene en entrega en SAP, así que el saldo SOP y la carga pueden estar de más.' : '',
                    omitidos.includes('mmbe') ? '<b>Stock:</b> no se consultó MMBE, no hay stock por almacén.' : ''].filter(Boolean).join(' ');
    out.push(`<div class="aviso warn" role="alert"><div class="aviso-cuerpo"><b>Análisis incompleto: se omitió ${omitidos.map(k => esc(PASOS_OPCIONALES[k] ? PASOS_OPCIONALES[k][0] : k)).join(' y ')}.</b>
      <div class="small">Estaba desactivado en Configuración → Pasos del análisis. ${efecto}</div></div>
      <button class="btn primary sm" data-act="abrirAnalisis">Volver a analizar</button></div>`);
  }
  if (a.sin_sql && a.sin_sql.control_calidad && !a.sin_sql.plan && !a.sin_sql.disponibilidad)
    out.push(`<div class="aviso warn"><div class="aviso-cuerpo"><b>No se pudo consultar el control de calidad en SQL Server.</b>
      <div class="small">La columna Control de calidad quedó vacía; el resto del análisis está completo. Vuelve a analizar cuando haya conexión.</div></div></div>`);
  if (a.sin_sql && (a.sin_sql.plan || a.sin_sql.disponibilidad)){
    const s = a.sin_sql;
    out.push(`<div class="aviso error" role="alert"><div class="aviso-cuerpo"><b>No hubo conexión con SQL Server: este análisis no se cruzó con el plan SOP.</b>
      <div class="small">${s.plan ? 'No hay <b>plan SOP, real ni saldo SOP</b>, así que la carga <b>no está limitada por el plan</b>: se toma lo que pide el pedido y puede exceder lo que el plan permite. ' : ''}${s.disponibilidad ? 'Tampoco hay la <b>primera disponibilidad</b> de los productos' + (s.plan ? ' ni la OC de Pedidos Ingresados (si venía en ZSD001_03, se usó esa). ' : '. ') : ''}Lo de SAP (pedido, Qty en entrega y stock) sí está al día.
      Revisa la VPN o la red y la conexión en Configuración, y presiona <b>Volver a analizar</b> para cruzarlo con el plan antes de crear entregas.</div>
      ${s.motivo ? `<div class="small muted">Detalle: ${esc(s.motivo)}</div>` : ''}</div>
      <button class="btn primary sm" data-act="abrirAnalisis">Volver a analizar</button></div>`);
  }
  const previo = resumen(p).sums.filter(s => s.n < (a.suministro || 1)).reduce((x, s) => x + s.unidades, 0);
  if ((a.suministro || 1) > 1) out.push(`<div class="aviso info aviso-sum"><div class="aviso-cuerpo"><b>Suministro ${a.suministro}.</b> Del pedido ya se suministraron <b>${fmt(previo)} un.</b> en los suministros anteriores (con sus entregas y cubicaje guardados). Aquí se trabaja solo lo que se liberó ahora.</div></div>`);
  if ((a.cliente || '').toUpperCase() !== (p.cliente || '').toUpperCase())
    out.push(`<div class="aviso warn"><div><b>Este análisis es de ${esc(a.cliente)}, pero el pedido ahora es de ${esc(p.cliente || 'sin cliente')}.</b>
      El plan SOP, lo facturado y la Qty en entrega siguen siendo los del cliente anterior.</div>
      <button class="btn primary sm" data-act="reanalizarCliente">Analizar con ${esc(p.cliente || 'el cliente')}</button></div>`);
  if (a.oc_sap && p.oc && claveOc(p.oc) !== claveOc(a.oc_sap))
    out.push(`<div class="aviso warn"><div><b>La OC de SAP (${esc(a.oc_sap)}) no coincide con la del pedido (${esc(p.oc)}).</b>
      La de SAP viene de ${esc(a.oc_origen || 'SAP')}; la del pedido se escribió a mano y no se reemplaza sola.</div>
      <button class="btn sm" data-act="usarOcSap">Usar la OC de SAP</button></div>`);
  if ((r.zsd_sin_cruce || []).length)
    out.push(`<div class="aviso warn"><div><b>ZSD001_03 trajo ${r.zsd_sin_cruce.length} producto${r.zsd_sin_cruce.length === 1 ? '' : 's'} que no calzan por nombre con ningún SKU del pedido:</b>
      ${r.zsd_sin_cruce.map(esc).join(' · ')}. Su Qty en entrega no se descontó del saldo: revisa si corresponde a algún producto del pedido.</div></div>`);
  const lim = r.filas.filter(f => f.carga_calculada < f.qty_entrega);
  if (r.sin_plan) return out.join('');                     // sin plan no hay recortes que explicar: el aviso de arriba lo dice todo
  if (lim.length){
    const pedidas = lim.reduce((x, f) => x + f.qty_entrega, 0), limite = lim.reduce((x, f) => x + f.carga_calculada, 0);
    const cargadas = lim.reduce((x, f) => x + f.carga, 0);
    const recortadas = lim.filter(f => f.carga < f.qty_entrega);
    out.push(`<div class="aviso warn"><div><b>El plan SOP limita ${lim.length} producto${lim.length === 1 ? '' : 's'}.</b>
      Se piden <b class="num">${fmt(pedidas)}</b> un. y el saldo del plan deja <b class="num">${fmt(limite)}</b>${cargadas > limite ? `; con la autorización, la carga queda en <b class="num">${fmt(cargadas)}</b>` : ': la carga ya está recortada a ese saldo'}.
      Si tienes autorización para exceder el plan, súbela por producto en la columna Carga o para todos a la vez.</div>
      <div class="row tight">${recortadas.length ? '<button class="btn sm" data-act="autorizarExceso">Autorizar exceder el plan</button>' : ''}
        ${cargadas > limite ? '<button class="btn sm" data-act="limitarAlPlan">Volver al límite del plan</button>' : ''}</div></div>`);
  }
  return out.join('');
}
function vistaAnalisis(p){
  const a = UI.analisis[p.pedido];
  if (!a) { setTimeout(() => cargarAnalisis(p.pedido), 0); return '<p class="small muted">Cargando análisis…</p>'; }
  if (a.cargando) return '<p class="small muted">Cargando análisis…</p>';
  if (a.error) return `<div class="empty"><h3>Este pedido todavía no tiene análisis</h3>
    <p>El análisis hace en un clic lo del botón 01 del Excel: VL01N, Qty en entrega, saldo SOP, alertas y stock MMBE.</p>
    <button class="btn primary" data-act="abrirAnalisis">Analizar pedido</button></div>`;
  const r = a.resultado, pct = x => x == null ? '—' : (100 * x).toFixed(1) + '%';
  if (sqlVencido(p.pedido, a)) setTimeout(() => actualizarSql(p.pedido), 0);
  let prev = '';
  const filas = r.filas.map(f => {
    const corte = f.alerta !== prev; prev = f.alerta;
    const st = f.stock || {};
    const aut = (a.autorizaciones || {})[f.sku], limitada = f.carga_calculada < f.qty_entrega && !aut && f.carga < f.qty_entrega;
    return `<tr class="${corte ? 'corte' : ''} ${limitada ? 'limitada' : ''}">
      <td><div class="alertas">${(f.alertas || [f.alerta]).map(x => `<span class="tag ${TAG_ALERTA[x]}">${ICONO_ALERTA[x]} ${esc(x)}</span>`).join('')}</div></td>
      <td class="num">${esc(f.sku)}</td><td class="desc">${esc(f.descripcion)}</td>
      <td class="n">${fmt(f.qty_entrega)}</td><td class="n">${fmt(f.pendiente)}${f.ya_entregado > 0 ? `<small class="ya-ent" title="El pedido tiene ${fmt(f.pedida)} un. y ${fmt(f.ya_entregado)} ya están en entregas: aquí queda lo que falta">de ${fmt(f.pedida)} · ${fmt(f.ya_entregado)} ya en entrega</small>` : ''}</td>
      <td class="n">${f.sin_plan ? '—' : fmt(f.plan)}</td><td class="n">${f.sin_plan ? '—' : fmt(f.real)}</td><td class="n"${f.cruce_zsd ? ` title="Calzó con «${esc(f.cruce_zsd)}» del reporte ZSD001_03"` : ''}>${fmt(f.en_entrega)}</td>
      <td class="n">${f.sin_plan ? '—' : `<b${f.saldo < f.pendiente ? ' class="warn-t"' : ''}>${fmt(f.saldo)}</b>`}</td>
      <td class="n"><input class="qty" type="number" min="0" step="1" value="${Math.round(f.carga)}" data-carga="${esc(f.sku)}" aria-label="Carga ${esc(f.sku)}" style="width:80px${f.ajustada ? ';border-color:var(--accent);font-weight:600' : ''}">
        ${f.ajustada ? `<button class="btn quiet sm" data-act="resetCarga" data-sku="${esc(f.sku)}" title="Volver a ${fmt(f.carga_calculada)} (calculado)" aria-label="Volver al valor calculado">${ICON.undo}</button>` : ''}
        ${aut ? `<span class="tag ink" title="Superó el plan SOP (calculado ${fmt(aut.calculada)}). Autorizó ${esc(aut.por)} el ${esc(aut.at.slice(0, 16).replace('T', ' '))}">Autorizado · ${esc(aut.por)}</span>` : ''}
        ${limitada ? `<span class="tag warn" title="El pedido pide ${fmt(f.qty_entrega)} y el saldo del plan deja ${fmt(f.carga_calculada)}">de ${fmt(f.qty_entrega)}</span>` : ''}</td>
      <td class="n">${pct(f.ocupacion)}</td><td class="n">${pct(f.acumulado)}</td>
      <td class="small">${esc(f.disponibilidad)}</td>
      <td class="n">${f.stock ? fmt(st.cd30) : ''}</td><td class="n">${f.stock ? fmt(st.reserva_cd30) : ''}</td>
      <td class="n">${f.stock ? fmt(st.cvev) : ''}</td><td class="n">${f.stock ? fmt(st.ec01) : ''}</td><td class="n">${f.stock ? fmt(st.tp01) : ''}</td>
      <td class="n">${f.control_calidad ? `<b>${fmt(f.control_calidad)}</b>` : ''}</td></tr>`;
  }).join('');
  const cuenta = k => r.filas.filter(f => (f.alertas || [f.alerta]).includes(k)).length;
  const e = edadAnalisis(a.generado_hora), q = a.sql_actualizado ? edadAnalisis(a.sql_actualizado) : null, st = a.sql_estado || {};
  const cargandoSql = !!UI.sqlCargando[p.pedido];
  const completos = a.completos || [], yaEnt = r.filas.reduce((x, f) => x + (f.ya_entregado || 0), 0);
  const totYa = yaEnt + completos.reduce((x, c) => x + c.ya_entregado, 0);
  const aviso = (yaEnt > 0 || completos.length) ? `<details class="aviso info solo-falta"><summary><b>Aquí solo se muestra lo que falta</b>${totYa ? ` · ya hay ${fmt(totYa)} un. en entregas` : ''}${completos.length ? ` · ${completos.length} producto${completos.length === 1 ? '' : 's'} ya completo${completos.length === 1 ? '' : 's'}` : ''}</summary>
      <div class="small" style="margin-top:6px">Lo que ya está en entregas se resta de lo pendiente y las líneas ya completas no se listan; la carga que se calcula es solo para lo que falta.</div>
      ${completos.length ? `<div class="tabla-corta" style="margin-top:8px"><table class="tbl"><thead><tr><th>SKU</th><th>Descripción</th><th class="n">Pedido</th><th class="n">En entregas</th></tr></thead><tbody>
        ${completos.map(c => `<tr><td class="num">${esc(c.sku)}</td><td>${esc(c.descripcion || '')}</td><td class="n">${fmt(c.pedida)}</td><td class="n">${fmt(c.ya_entregado)}</td></tr>`).join('')}</tbody></table></div>` : ''}</details>` : '';
  const sinLimites = !r.sin_plan && !r.filas.some(f => f.carga_calculada < f.qty_entrega);
  return `${avisosAnalisis(p, a, r)}${aviso}<div class="fuentes compactas" aria-label="De dónde salen los datos">
      <div class="fuente" title="Solo el stock y lo que hay en entrega en SAP piden «Volver a analizar»."><span class="tag ink">SAP</span><span class="fte-txt"><b>Pedido, Qty en entrega y stock</b> <span class="muted">${e ? `${e.cuando} (${e.hace})` : `análisis del ${fmtFecha(a.generado)}`}</span>${e && e.vieja ? ' <span class="tag warn">Pueden estar desactualizados</span>' : ''}</span>
        <button class="btn sm" data-act="abrirAnalisis">Volver a analizar</button></div>
      <div class="fuente" title="Se actualiza solo cada ~30 segundos mientras este análisis está abierto."><span class="tag ink">SQL</span><span class="fte-txt"><b>Plan SOP, disponibilidad y control de calidad</b> <span class="muted">${cargandoSql ? 'actualizando…' : q ? `actualizado ${q.cuando} (${q.hace})` : 'sin actualizar'}</span>
        ${st.ok === false && !cargandoSql ? `<span class="warn-t"> · no se pudo consultar SQL Server (${esc(st.motivo || 'sin conexión')}): se muestran los datos de antes</span>` : ''}</span>
        <button class="btn sm" data-act="actualizarSql" data-ped="${esc(p.pedido)}" ${cargandoSql ? 'disabled' : ''}>${cargandoSql ? 'Actualizando…' : 'Actualizar'}</button></div>
    </div>
    <div class="an-resumen">
      <div class="legend">
        <div>Ocupación<b>${pct(r.ocupacion_total)}</b></div>
        <div>Carga total<b>${fmt(r.filas.reduce((s, f) => s + f.carga, 0))}</b></div>
        ${['Sin stock','Stock parcial','Limitado SOP','Completo'].map(k => `<div>${ICONO_ALERTA[k]} ${k}<b>${cuenta(k)}</b></div>`).join('')}
        ${sinLimites ? '<div class="ok-t" title="Se carga lo que pide el pedido, sin recortes">✓ El plan SOP cubre todo</div>' : ''}
      </div>
      <div class="row tight">
        <a class="btn sm" data-exp-kam href="${URL_KAM(p.pedido)}" download title="Excel con lo pedido, lo que está en entrega, lo pendiente, la alerta, el saldo SOP, el stock CD30 y la próxima liberación">${ICON.descargar} Estatus para KAM</a>
        <a class="btn quiet sm" data-exp-kam href="${URL_KAM(p.pedido)}?interno=true" download title="Libro completo para el equipo (control de calidad, otros stocks, detalle). No es para enviar al KAM">${ICON.descargar} Detalle interno</a>
        <button class="btn primary sm" data-flujo="cubicaje">Continuar a cubicaje</button></div></div>
    <p class="an-meta small muted">grupo SOP ${esc(a.grupo_sop)}${(a.solicitantes || []).length > 1 ? ` (Qty en entrega de ${a.solicitantes.length} solicitantes del grupo)` : ''} · puesto ${esc(a.puesto)}${a.fecha ? ` · fecha de VL01N ${fmtFecha(a.fecha)} (la usan también las entregas)` : ''}</p>
    <div class="scroll tabla-larga"><table class="tbl compacta"><thead><tr>
      <th>Alerta</th><th>SKU</th><th>Descripción</th><th class="n">Qty entrega</th><th class="n">Pendiente</th>
      <th class="n">Plan SOP</th><th class="n">Real</th><th class="n">En entrega</th><th class="n" title="Saldo SOP = plan − real − Qty en entrega (igual que el Excel)">Saldo SOP</th>
      <th class="n" title="Se puede ajustar a mano: escribe la cantidad y presiona Enter. Subirla por sobre el plan SOP queda registrado a tu nombre.">Carga ✎</th><th class="n">% ocup.</th><th class="n">Acumulado</th><th>Disponibilidad</th>
      <th class="n">Stock CD30</th><th class="n">Reserva CD30</th><th class="n">Stock CVEV</th><th class="n">Stock EC01</th><th class="n">Stock TP01</th>
      <th class="n" title="Unidades en control de calidad (último stock cargado en SQL Server)">Control de calidad</th>
    </tr></thead><tbody>${filas}</tbody></table></div>`;
}
/* Resultados de Pedidos Ingresados dentro del diálogo: uno por línea, para elegir cuando una OC está en varios pedidos */
const filaPedidoSap = x => `<li><button type="button" data-oc-pedido="${esc(x.pedido)}"><span class="code">${esc(x.pedido)}</span>
  <span class="oc">OC <b>${esc(x.oc || '—')}</b></span><span class="f">${x.fecha ? 'creado ' + esc(fmtFecha(x.fecha)) : ''}${x.vence ? ' · vence ' + esc(fmtFecha(x.vence)) : ''}</span></button></li>`;
function mostrarPedidosSap(html){ const c = dlg.querySelector('[data-oc-res]'); if (c) c.innerHTML = html; }
async function buscarPorOc(valor){
  if (!valor) return;
  const campo = dlg.querySelector('[name="lsPedido"]');
  mostrarPedidosSap('<p class="small muted">Buscando…</p>');
  try {
    const r = await api('GET', '/pedidos-sap?q=' + encodeURIComponent(valor));
    if (!r.ok){ mostrarPedidosSap(''); return dErr('No se pudo consultar los pedidos ingresados: ' + r.error); }
    if (!r.resultados.length){ mostrarPedidosSap(''); return dErr(`No se encontró un pedido con la OC ${valor}. Si es muy reciente, puede no estar en Pedidos Ingresados todavía.`); }
    dErr('');
    if (r.resultados.length === 1){
      campo.value = r.resultados[0].pedido; mostrarPedidosSap(`<ul class="oc-lista">${filaPedidoSap(r.resultados[0])}</ul>`);
      return;
    }
    mostrarPedidosSap(`<p class="small">La OC está en <b>${r.resultados.length}</b> pedidos. Elige uno:</p><ul class="oc-lista">${r.resultados.map(filaPedidoSap).join('')}</ul>`);
  } catch(e){ mostrarPedidosSap(''); dErr(e.message); }
}
/* Al escribir el pedido se ve su OC de inmediato (sin que sea un error que todavía no aparezca) */
async function vistaPreviaPedido(numero){
  const n = String(numero || '').trim();
  if (!/^\d{4,12}$/.test(n)) return mostrarPedidosSap('');
  try {
    const r = await api('GET', '/pedidos-sap?q=' + encodeURIComponent(n));
    const exacto = (r.resultados || []).filter(x => String(x.pedido).replace(/^0+/, '') === n.replace(/^0+/, ''));
    mostrarPedidosSap(r.ok && exacto.length ? `<ul class="oc-lista">${filaPedidoSap(exacto[0])}</ul>`
      : '<p class="small muted">Este pedido todavía no está en Pedidos Ingresados: la OC se toma del reporte de SAP al analizar.</p>');
  } catch(e){ mostrarPedidosSap(''); }
}
async function leerSap(){
  const body = {pedido:dval('lsPedido'), puesto:dval('lsPuesto').toUpperCase(), fecha:dval('lsFecha'), cliente:dval('lsCliente')};
  if (!body.pedido) return dErr('Ingresa el N° de pedido.');
  dlg.close();
  const cfg = clone(config()); if (cfg.puesto !== body.puesto){ cfg.puesto = body.puesto; save('config', 'app', cfg); }
  try { UI.job = await api('POST', '/sap/leer_pedido', body); render(); }
  catch(e){ toast(e.message); return; }
  await seguirJob();
  if (UI.job && UI.job.estado === 'ok' && UI.job.datos){
    const d = UI.job.datos;
    UI.job.resultado = `${d.posiciones} productos leídos · ${d.agregadas} nuevos · ${d.actualizadas} actualizados`;
    UI.sel = safeId(d.pedido); UI.sub = 'pendientes'; UI.view = 'pedidos';
    render();
  }
}

function seccionAcciones(){
  const ocupado = UI.job && UI.job.estado === 'en_curso' ? 'disabled' : '';
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-h"><h2>SAP y bases</h2></div><div class="panel-b">
    <p style="margin-top:0;max-width:72ch"><b>Analizar pedido</b> lee el pedido en VL01N, trae la Qty en entrega de ZSD001_03, calcula el saldo SOP y la carga, y consulta MMBE solo para los productos con alerta. Todo desde la plataforma: no abre Excel. Solo lee.</p>
    <div class="row"><button class="btn primary" data-act="abrirAnalisis" ${ocupado}>Analizar pedido</button>
    <button class="btn" data-act="abrirLecturaSap" ${ocupado}>Solo leer VL01N</button>
    <button class="btn" data-act="actualizarBases" title="Vuelve a consultar el plan de ventas y los saldos en SQL Server">Actualizar bases</button></div>
    ${estadoJob()}</div></div>`;
}

/* ============ Clientes y sus reglas de cubicaje ============ */
UI.clientes = null; UI.cliEdit = null;
async function cargarClientes(){
  try { UI.clientes = (await api('GET', '/clientes')).filas; }
  catch(e){ UI.clientes = []; toast(e.message); }
  render();
}
async function guardarCliente(nombre, datos){
  try {
    await api('PUT', '/clientes/' + encodeURIComponent(nombre), datos);
    UI.cliEdit = null; await cargarClientes(); toast('Cliente guardado');
  } catch(e){ toast(e.message); }
}
function seccionClientes(){
  const cs = UI.clientes;
  if (!cs) setTimeout(cargarClientes, 0);
  const filas = cs || [];
  const ed = UI.cliEdit;
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-h" style="justify-content:space-between">
      <h2>Clientes y reglas de cubicaje</h2>
      <div class="row"><span class="small muted">${filas.length} clientes</span>
        <button class="btn" data-act="nuevoCliente">Agregar cliente</button></div>
    </div><div class="panel-b">
    <p style="margin-top:0;max-width:72ch">Cada cliente tiene su pallet, su grupo SOP, su código de solicitante y sus reglas: separar calefones en camiones aparte (HITES) o mandar los conchos a piso en vez de armar pallets mix (SODIMAC, RIPLEY).</p>
    ${ed ? `<div class="panel" style="margin-bottom:12px"><div class="panel-b">
      <div class="fgrid">
        <label class="f">Cliente<input type="text" name="cliNombre" value="${esc(ed.nombre || '')}" ${ed.nuevo ? '' : 'readonly'}></label>
        <label class="f">Grupo SOP<input type="text" name="cliGrupo" value="${esc(ed.grupo_sop || '')}"></label>
        <label class="f">Código solicitante<input type="text" name="cliCodigo" value="${esc(ed.codigo || '')}"></label>
        <label class="f">Canal<input type="text" name="cliCanal" value="${esc(ed.canal || 'RETAIL')}"></label>
        <label class="f">Región<input type="text" name="cliRegion" value="${esc(ed.region || 'RM')}"></label>
        <label class="f">Pallet largo<input type="number" step="1" name="cliPL" value="${(ed.pallet || [120,100,140])[0]}"></label>
        <label class="f">Pallet ancho<input type="number" step="1" name="cliPW" value="${(ed.pallet || [120,100,140])[1]}"></label>
        <label class="f">Pallet alto<input type="number" step="1" name="cliPH" value="${(ed.pallet || [120,100,140])[2]}"></label>
        <label class="f">Caja master por defecto<select name="cliCM"><option value=""></option>
          <option ${ed.caja_master === 'CON CAJA MASTER' ? 'selected' : ''}>CON CAJA MASTER</option>
          <option ${ed.caja_master === 'SIN CAJA MASTER' ? 'selected' : ''}>SIN CAJA MASTER</option></select></label>
      </div>
      <div class="row" style="margin-top:10px">
        <label class="row small"><input type="checkbox" name="cliCalefon" ${ed.calefon_aparte ? 'checked' : ''}> Calefones en camión aparte</label>
        <label class="row small"><input type="checkbox" name="cliHibrido" ${ed.hibrido ? 'checked' : ''}> Conchos a piso (sin pallets mix)</label>
        <label class="row small" title="En SDA Stock cada producto arma sus propios pallets: los excedentes no se juntan en un pallet mixto"><input type="checkbox" name="cliPorProducto" ${ed.pallet_por_producto ? 'checked' : ''}> Un producto por pallet (SDA Stock)</label>
      </div>
      <label class="f" style="margin-top:10px">Notas<input type="text" name="cliNotas" value="${esc(ed.notas || '')}"></label>
      <div class="row" style="margin-top:10px"><button class="btn primary" data-act="guardarCliente">Guardar</button>
        <button class="btn quiet" data-act="cancelarCliente">Cancelar</button></div>
    </div></div>` : ''}
    <div class="scroll"><table class="tbl"><thead><tr><th>Cliente</th><th>Grupo SOP</th><th>Código</th>
      <th>Pallet (L × A × Alto)</th><th>Caja master</th><th>Reglas</th><th></th></tr></thead><tbody>
      ${filas.map(f => `<tr><td><b>${esc(f.nombre)}</b></td><td>${esc(f.grupo_sop)}</td><td class="num">${esc(f.codigo)}</td>
        <td class="num">${f.pallet.map(x => fmt(x)).join(' × ')}</td><td class="small">${esc(f.caja_master || '—')}</td>
        <td>${f.calefon_aparte ? '<span class="tag">calefones aparte</span> ' : ''}${f.hibrido ? '<span class="tag">conchos a piso</span>' : ''}${f.pallet_por_producto ? ' <span class="tag">un producto por pallet</span>' : ''}</td>
        <td><button class="btn quiet sm" data-act="editarCliente" data-nombre="${esc(f.nombre)}">Editar</button></td></tr>`).join('')}
    </tbody></table></div>
  </div></div>`;
}

/* ============ Base de Medidas cargada en la plataforma ============ */
UI.medidas = null; UI.medidasBuscar = '';
async function cargarMedidas(){
  try { UI.medidas = await api('GET', '/medidas' + (UI.medidasBuscar ? `?buscar=${encodeURIComponent(UI.medidasBuscar)}` : '')); }
  catch(e){ UI.medidas = {error:e.message, filas:[]}; }
  render();
}
async function importarMedidas(input){
  const f = input.files[0]; if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  toast('Cargando medidas…');
  try {
    const r = await fetch('/api/medidas/importar', {method:'POST', body:fd});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || 'No se pudo importar');
    toast(`${d.nuevos} nuevos · ${d.actualizados} actualizados · ${d.sin_cambios} sin cambios`);
    UI.medidas = null; await cargarMedidas();
    // lo que estaba sin medidas se vuelve a calcular: el cubicador libre y los pedidos que tenían faltantes
    if (UI.cubIn) pedirCalculo();
    for (const [ped, cb] of Object.entries(UI.cubicaje)) if ((cb.faltantes || []).length && !cb.ajustado) cubicar(ped, {});
  } catch(e){ toast(e.message); }
}
/* Las bases que viven en la red (medidas y maestra) se leen solas cada pocos minutos: aquí se ve cómo van y se puede pedir la lectura ya */
UI.bases = null; UI.basesActualizando = false;
async function cargarBases(){
  try { UI.bases = await api('GET', '/bases-red/estado'); } catch(e){ UI.bases = {error: e.message}; }
  render();
}
async function actualizarBases(){
  if (UI.basesActualizando) return;
  UI.basesActualizando = true; render();
  try {
    const antes = (UI.medidas || {}).productos || 0;
    UI.bases = await api('POST', '/bases-red/actualizar');
    UI.medidas = null; await cargarMedidas();
    const nuevos = (UI.bases.productos_medidas || 0) - antes;
    toast(nuevos > 0 ? `Listo: ${fmt(nuevos)} ${nuevos === 1 ? 'producto nuevo' : 'productos nuevos'} en la Base de Medidas` : 'Listo: todo estaba al día');
  } catch(e){ toast(e.message); }
  UI.basesActualizando = false; render();
}
function fuentesBases(){
  const b = UI.bases;
  if (!b) { setTimeout(cargarBases, 0); return ''; }
  if (b.error) return `<p class="small"><span class="tag err">Error</span> ${esc(b.error)}</p>`;
  const fila = (nombre, f, extra) => `<li class="bases-fila"><span class="tag ${f.error ? 'err' : f.revisada ? 'ok' : ''}">${f.error ? 'Sin lectura' : f.revisada ? 'Conectada' : 'Pendiente'}</span>
    <b>${nombre}</b><span class="small muted">${f.error ? esc(f.error) : f.revisada ? `revisada ${haceDe(f.revisada)}${extra || ''}` : 'se revisa en unos minutos'}</span></li>`;
  const m = b.medidas, h = b.maestra, ign = (m.ejemplos_ignorados || []);
  return `<div class="bases-red"><ul>
      ${fila('Base de Medidas', m, m.leida ? ` · leída ${haceDe(m.leida)}${m.nuevos ? ` · ${fmt(m.nuevos)} nuevos` : ''}` : '')}
      ${fila('Maestra de homologación', h, h.productos ? ` · ${fmt(h.productos)} productos` : '')}</ul>
    <button type="button" class="btn sm" data-act="actualizarBases" ${UI.basesActualizando ? 'disabled' : ''}>${UI.basesActualizando ? '<i class="etq-giro chico" style="border-color:rgba(0,0,0,.2);border-top-color:var(--accent)" aria-hidden="true"></i> Actualizando…' : `${ICON.refrescar} Actualizar ahora`}</button>
    <span class="small muted">${b.cada_min ? `Se revisan solas cada ${b.cada_min} min; solo se leen si el archivo cambió.` : 'La revisión automática está apagada.'}</span>
    ${m.ignorados ? `<p class="small" style="flex-basis:100%;margin:0"><span class="tag warn">${fmt(m.ignorados)} sin medidas</span> en el archivo, no se cargan${ign.length ? ': ' + esc(ign.slice(0, 5).join(', ')) + (m.ignorados > 5 ? '…' : '') : ''}. Complétales largo, ancho y alto en la Base de Medidas.</p>` : ''}</div>`;
}
function seccionMedidas(){
  const m = UI.medidas;
  if (!m) setTimeout(cargarMedidas, 0);
  const filas = (m && m.filas) || [];
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-h" style="justify-content:space-between">
      <h2>Base de Medidas</h2>
      <div class="small muted">${m ? `${fmt(m.productos)} productos${m.ultima_carga ? ' · última carga ' + fmtFecha(m.ultima_carga.slice(0,10)) : ''}` : 'Cargando…'}</div>
    </div><div class="panel-b">
    <p style="margin-top:0;max-width:72ch">El cubicaje usa estas medidas. La plataforma las lee sola de <b>Base de Medidas.xlsm</b> en la red: cuando alguien agrega un producto, aparece aquí al poco rato. También puedes subir el archivo a mano. Se agregan los productos nuevos, se actualizan los que cambiaron y el resto queda igual. Si un producto aparece repetido, manda el primero, como en el Excel.</p>
    ${fuentesBases()}
    <div class="row">
      <label class="btn primary">Cargar archivo de medidas<input type="file" accept=".xlsm,.xlsx" data-medidas style="display:none"></label>
      <input type="search" placeholder="Buscar SKU o descripción y Enter" value="${esc(UI.medidasBuscar)}" data-buscarmed style="min-width:220px">
    </div>
    ${m && m.error ? `<p class="small"><span class="tag err">Error</span> ${esc(m.error)}</p>` : ''}
    ${filas.length ? `<div class="scroll" style="margin-top:12px"><table class="tbl"><thead><tr><th>SKU</th><th>Descripción</th>
      <th class="n">Largo</th><th class="n">Ancho</th><th class="n">Alto</th><th class="n">Peso</th>
      <th>Apilar</th><th>Inclinar</th><th>Rotar</th><th class="n">Máx camión</th><th class="n">Máx pallet</th></tr></thead><tbody>
      ${filas.map(f => `<tr><td class="num">${esc(f.sku)}</td><td>${esc(f.descripcion)}</td>
        <td class="n">${f.largo}</td><td class="n">${f.ancho}</td><td class="n">${f.alto}</td><td class="n">${f.peso}</td>
        <td>${esc(f.apilar)}</td><td>${esc(f.inclinar)}</td><td>${esc(f.rotar)}</td>
        <td class="n">${fmt(f.max_camion)}</td><td class="n">${fmt(f.max_pallet)}</td></tr>`).join('')}
    </tbody></table></div>${filas.length >= 50 ? '<p class="small muted">Se muestran los primeros 50. Usa el buscador para encontrar un producto.</p>' : ''}`
    : (m && !m.error ? '<p class="small muted" style="margin-top:12px">Todavía no hay medidas cargadas.</p>' : '')}
  </div></div>`;
}

/* ============ Kits: cajas separadas que viajan juntas ============ */
UI.kits = null; UI.kitsBuscar = '';
async function cargarKits(){
  try { UI.kits = await api('GET', '/kits' + (UI.kitsBuscar ? `?buscar=${encodeURIComponent(UI.kitsBuscar)}` : '')); }
  catch(e){ UI.kits = {error: e.message, filas: [], total: 0}; }
  if (!UI.ajustes) await cargarAjustes();
  render();
}
async function importarKits(input){
  const f = input.files[0]; if (!f) return;
  const fd = new FormData(); fd.append('file', f);
  toast('Cargando kits…');
  try {
    const r = await fetch('/api/kits/importar', {method: 'POST', body: fd});
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || 'No se pudo importar');
    toast(`${d.nuevos} nuevos · ${d.actualizados} actualizados · ${d.sin_cambios} sin cambios` + (d.ignoradas ? ` · ${d.ignoradas} filas ignoradas` : ''));
    if (d.problemas && d.problemas.length) Avisos.agregar('warn', 'Filas de kits que no se cargaron', d.problemas.join(' · '));
    UI.kits = null; await cargarKits();
    UI.cubicaje = {}; UI.autoCub = {};
  } catch(e){ toast(e.message); }
}
async function borrarKit(sku){
  if (!await preguntar({titulo: `Eliminar el kit ${sku}`, texto: 'Se quita del listado. Los pedidos que lo traigan dejarán de cubicarse como kit.', ok: 'Eliminar', peligro: true})) return;
  try { await api('DELETE', '/kits/' + encodeURIComponent(sku)); UI.kits = null; await cargarKits(); toast('Kit eliminado'); }
  catch(e){ toast(e.message); }
}
function seccionKits(){
  const k = UI.kits;
  if (!k) setTimeout(cargarKits, 0);
  const filas = (k && k.filas) || [];
  const mezclar = !!(UI.ajustes && UI.ajustes.kits_mezclar);
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-h" style="justify-content:space-between">
      <h2>Kits</h2>
      <div class="small muted">${k ? `${fmt(k.total)} kits` : 'Cargando…'}</div>
    </div><div class="panel-b">
    <p style="margin-top:0;max-width:72ch">Un kit es un SKU que reúne <b>cajas separadas</b> (por ejemplo horno + encimera + campana). Se cubica con las medidas de cada componente, que deben estar en la Base de Medidas, y <b>sus cajas siempre viajan juntas</b>: en el mismo pallet, o juntas en el camión si va a piso. Cargar de nuevo un kit reemplaza su composición.</p>
    <div class="row">
      <label class="btn primary">Cargar listado de kits<input type="file" accept=".xlsx,.xlsm" data-kits style="display:none"></label>
      <a class="btn" href="/api/kits/plantilla" download>Descargar plantilla</a>
      <input type="search" placeholder="Buscar kit y Enter" value="${esc(UI.kitsBuscar)}" data-buscarkit style="min-width:200px">
    </div>
    <label class="row tight" style="margin-top:14px;align-items:flex-start"><input type="checkbox" data-kitmezcla ${mezclar ? 'checked' : ''} style="margin-top:3px">
      <span><b>Permitir kits distintos en un mismo pallet</b> <span class="tag warn">Por validar con los analistas</span><br>
      <span class="small muted">Apagado: cada pallet lleva un solo tipo de kit. Encendido: los restos de kits distintos (los pallets que quedan incompletos) se juntan si caben todos.</span></span></label>
    ${k && k.error ? `<p class="small"><span class="tag err">Error</span> ${esc(k.error)}</p>` : ''}
    ${filas.length ? `<div class="scroll" style="margin-top:12px"><table class="tbl"><thead><tr><th>Kit</th><th>Descripción</th><th>Componentes (por kit)</th><th></th></tr></thead><tbody>
      ${filas.map(f => `<tr><td class="num">${esc(f.sku)}</td><td>${esc(f.descripcion)}</td>
        <td>${f.componentes.map(c => `<span class="tag">${esc(c.sku)}${c.cantidad > 1 ? ' × ' + c.cantidad : ''}</span>`).join(' ')}</td>
        <td><button class="btn quiet sm" data-act="borrarKit" data-sku="${esc(f.sku)}" aria-label="Eliminar kit ${esc(f.sku)}">${ICON.x}</button></td></tr>`).join('')}
    </tbody></table></div>${filas.length >= 100 ? '<p class="small muted">Se muestran los primeros 100. Usa el buscador para encontrar un kit.</p>' : ''}`
    : (k && !k.error ? '<p class="small muted" style="margin-top:12px">Todavía no hay kits cargados. Descarga la plantilla, complétala con tu listado y súbela aquí.</p>' : '')}
  </div></div>`;
}
async function cambiarMezclaKits(on){
  try { UI.ajustes = await api('PUT', '/ajustes-cubicaje', {...(UI.ajustes || {}), kits_mezclar: !!on}); }
  catch(e){ return toast(e.message); }
  UI.cubicaje = {}; UI.autoCub = {};
  toast(on ? 'Kits distintos podrán compartir pallet' : 'Un solo tipo de kit por pallet');
  render();
}

/* ============ Archivos (visor 3D y PDFs) ============ */
function archivosDe(pedido, grupo){
  return (Store.archivos || []).filter(a => (grupo ? a.grupo === grupo : a.pedido === pedido && !a.grupo));
}
UI.verArchivo = null;
function listaArchivos(pedido, grupo){
  const arch = archivosDe(pedido, grupo);
  const camiones = grupo ? [] : gruposDe(pedido).filter(g => !g.sinGrupo);
  const visible = arch.find(a => a.id === UI.verArchivo);
  return `<div class="row" style="margin-top:10px;gap:8px">
    ${arch.map(a => `<span class="tag">${a.tipo === 'visor' ? ICON.cube : ICON.file} <a href="${esc(a.url)}" target="_blank" rel="noopener">${esc(a.nombre)}</a>
      <button class="btn quiet sm" data-act="verArchivo" data-id="${a.id}" style="padding:0 4px">${UI.verArchivo === a.id ? 'Ocultar' : 'Ver aquí'}</button>
      ${camiones.length ? `<select data-asignar="${a.id}" aria-label="Asignar a camión" style="padding:1px 4px;font-size:12px"><option value="">Asignar a camión…</option>${camiones.map(g => `<option value="${esc(g.grupo)}">Grupo ${esc(g.grupo)}</option>`).join('')}</select>` : ''}
      ${grupo ? `<button class="btn quiet sm" data-act="desasignar" data-id="${a.id}" title="Volver al pedido" aria-label="Volver al pedido">${ICON.undo}</button>` : ''}
      <button class="btn quiet sm" data-act="borrarArchivo" data-id="${a.id}" title="Quitar" aria-label="Quitar archivo">${ICON.x}</button></span>`).join('') || '<span class="small muted">Sin archivos</span>'}
    <label class="btn quiet sm">Subir PDF<input type="file" accept=".pdf,.png,.jpg,.html" data-subir data-pedido="${esc(pedido)}" data-grupo="${esc(grupo || '')}" style="display:none"></label>
  </div>
  ${visible ? `<iframe src="${esc(visible.url)}" title="${esc(visible.nombre)}" style="width:100%;height:560px;border:1px solid var(--hair);border-radius:8px;margin-top:10px;background:#fff"></iframe>` : ''}`;
}
async function asignarArchivo(id, grupo){
  try { await api('PATCH', '/archivos/' + id, {grupo}); await Store.refresh(); toast(grupo ? `Asignado al grupo ${grupo}` : 'Devuelto al pedido'); }
  catch(e){ toast(e.message); }
}
async function subirArchivo(input){
  const f = input.files[0]; if (!f) return;
  const fd = new FormData();
  fd.append('file', f); fd.append('pedido', input.dataset.pedido || '');
  fd.append('grupo', input.dataset.grupo || ''); fd.append('tipo', f.name.toLowerCase().endsWith('.pdf') ? 'pdf' : 'adjunto');
  try {
    const r = await fetch('/api/archivos', {method:'POST', body:fd});
    if (!r.ok) throw new Error((await r.json()).detail || 'No se pudo subir');
    toast('Archivo guardado'); await Store.refresh();
  } catch(e){ toast(e.message); }
}

async function borrarArchivo(id){
  if (!await preguntar({titulo: 'Quitar archivo', texto: 'El archivo se quita del pedido.', ok: 'Quitar', peligro: true})) return;
  try { await api('DELETE', '/archivos/' + id); await Store.refresh(); toast('Archivo quitado'); }
  catch(e){ toast(e.message); }
}
async function plantilla(){
  if (!await asegurarXLSX()) return toast('No se pudo cargar el lector de Excel');
  const wb = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([['Pedido','OC','Cliente','Canal','Fecha OC','Material','Descripción','Cantidad']]), 'Pedidos');
  XLSX.utils.book_append_sheet(wb, XLSX.utils.aoa_to_sheet([['Entrega','Pedido','Grupo','Tipo','Material','Cantidad']]), 'Entregas');
  await descargar('plantilla_trazabilidad.xlsx', XLSX.write(wb, {bookType:'xlsx', type:'array'}));
}


/* ---- Conexión a SQL Server: cada quien la suya, desde la plataforma ---- */
UI.conexion = null;
async function cargarConexion(){
  try { UI.conexion = await api('GET', '/conexion'); } catch(e){ UI.conexion = {url:'', usuario:'', tiene_clave:false}; }
  render();
}
async function guardarConexion(){
  const v = n => (document.querySelector(`[name="${n}"]`) || {}).value || '';
  try {
    await api('PUT', '/conexion', {url: v('cxUrl').trim(), usuario: v('cxUsuario').trim(), clave: v('cxClave')});
    UI.conexion = null; await cargarConexion();
    toast('Conexión guardada');
  } catch(e){ toast(e.message); }
}
async function probarConexion(){
  UI.cxProbando = true; render();
  try {
    const r = await api('POST', '/conexion/probar');
    UI.cxResultado = r;
  } catch(e){ UI.cxResultado = {ok:false, mensaje:e.message}; }
  UI.cxProbando = false; render();
}
/* Pasos opcionales del análisis: si uno falla en el equipo de un analista, se desactiva mientras se arregla. */
const PASOS_OPCIONALES = {zsd: ['Qty en entrega (ZSD001_03)', 'Exporta de SAP lo que el cliente ya tiene en entrega y lo descuenta del saldo SOP.'],
                          mmbe: ['Stock (MMBE)', 'Consulta el stock de los productos con alerta (CD30, CVEV, EC01, TP01).']};
async function cargarPasosAnalisis(){
  try { UI.pasosAn = await api('GET', '/ajustes-analisis'); } catch(e){ UI.pasosAn = {zsd: true, mmbe: true}; }
  render();
}
async function cambiarPasoAnalisis(clave, activo){
  const antes = {...(UI.pasosAn || {zsd: true, mmbe: true})};
  UI.pasosAn = {...antes, [clave]: activo}; render();
  try { UI.pasosAn = await api('PUT', '/ajustes-analisis', {[clave]: activo}); toast(activo ? 'Paso activado' : 'Paso desactivado: el análisis lo omite'); }
  catch(e){ UI.pasosAn = antes; toast(e.message); }
  render();
}
function pasosDesactivados(){ return Object.entries(UI.pasosAn || {}).filter(([, v]) => v === false).map(([k]) => PASOS_OPCIONALES[k] ? PASOS_OPCIONALES[k][0] : k); }
function seccionPasosAnalisis(){
  if (!UI.pasosAn){ setTimeout(cargarPasosAnalisis, 0); return ''; }
  const fila = (clave) => { const [nombre, ayuda] = PASOS_OPCIONALES[clave], on = UI.pasosAn[clave] !== false;
    return `<label class="paso-op"><input type="checkbox" data-paso-analisis="${clave}" ${on ? 'checked' : ''}><span><b>${nombre}</b> ${on ? '' : '<span class="tag warn">desactivado</span>'}<span class="small muted">${ayuda}</span></span></label>`; };
  const off = pasosDesactivados();
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-h"><h2>Pasos del análisis de pedidos</h2></div><div class="panel-b">
    <p style="margin-top:0;max-width:72ch">Si un paso falla en el equipo de un analista (por ejemplo, la exportación de ZSD001_03), puedes desactivarlo por ahora y el análisis pasa al siguiente. Vale para <b>este equipo</b>; el pedido queda marcado como incompleto y dice qué falta.</p>
    <div class="pasos-op">
      <label class="paso-op"><input type="checkbox" checked disabled><span><b>Leer el pedido en VL01N</b><span class="small muted">Siempre se hace: sin él no hay análisis.</span></span></label>
      ${fila('zsd')}${fila('mmbe')}
    </div>
    ${off.length ? `<p class="small" style="margin-bottom:0"><span class="tag warn">Atención</span> Los análisis nuevos saltarán: ${off.map(esc).join(' y ')}. Vuelve a activarlo cuando el problema esté resuelto.</p>` : ''}
  </div></div>`;
}

function seccionConexion(){
  const cx = UI.conexion;
  if (!cx) { setTimeout(cargarConexion, 0); return ''; }
  const r = UI.cxResultado;
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-h"><h2>Conexión a las bases (SQL Server)</h2></div><div class="panel-b">
    <p style="margin-top:0;max-width:72ch">De aquí salen el plan SOP, la disponibilidad y los pedidos ingresados. Si dejas el usuario en blanco, la plataforma entra con tu cuenta de Windows. Estos datos quedan <b>solo en este equipo</b>: no se comparten ni viajan a ningún lado.</p>
    <div class="fgrid">
      <label class="f" style="grid-column:1 / -1">Servidor y base
        <input type="text" name="cxUrl" value="${esc(cx.url || '')}" placeholder="mssql+pyodbc://clws0156/161221_TS_ODS?driver=ODBC+Driver+17+for+SQL+Server&amp;trusted_connection=yes&amp;TrustServerCertificate=yes"></label>
      <label class="f">Usuario de SQL Server<input type="text" name="cxUsuario" value="${esc(cx.usuario || '')}" placeholder="vacío = cuenta de Windows"></label>
      <label class="f">Clave<input type="password" name="cxClave" placeholder="${cx.tiene_clave ? 'guardada · escribe solo si la cambias' : 'sin clave'}"></label>
    </div>
    <div class="row" style="margin-top:10px">
      <button class="btn primary" data-act="guardarConexion">Guardar</button>
      <button class="btn" data-act="probarConexion" ${UI.cxProbando ? 'disabled' : ''}>${UI.cxProbando ? 'Probando…' : 'Probar conexión'}</button>
      ${cx.desde_env ? '<span class="tag">viene del archivo .env</span>' : ''}
      ${cx.tiene_clave ? '<span class="tag ok">clave guardada</span>' : ''}
    </div>
    ${r ? `<p class="small"><span class="tag ${r.ok ? 'ok' : 'err'}">${r.ok ? 'Conecta' : 'No conecta'}</span> ${esc(r.mensaje)}</p>` : ''}
  </div></div>`;
}

/* ============ Vista: Configuración ============
   Lo que antes estaba mezclado en "SAP y archivos": clientes, medidas y ajustes. */
/* ---- Medidas de los camiones (mm en pantalla; el motor las guarda en cm) ---- */
const FABRICA_CAM = {rampla: {nombre: 'Rampla 53', largo: 1540, ancho: 245, alto: 235},
                     camion50: {nombre: 'Camión 50', largo: 620, ancho: 244, alto: 230}};
const CAMPOS_CAM = [['largo', 'Largo'], ['ancho', 'Ancho'], ['alto', 'Alto']];
function seccionCamiones(){
  if (!UI.ajustes && !UI.cargandoAjustes){ UI.cargandoAjustes = true; cargarAjustes().then(() => { UI.cargandoAjustes = false; render(); }); }
  const cam = (UI.ajustes && UI.ajustes.camiones) || FABRICA_CAM;
  const tarjeta = clave => {
    const f = FABRICA_CAM[clave], v = cam[clave] || f;
    const cambiado = CAMPOS_CAM.some(([k]) => Math.abs((+v[k] || 0) - f[k]) > 0.05);
    const vol = (v.largo * v.ancho * v.alto / 1e6).toFixed(2).replace('.', ',');
    return `<div class="docket" data-k="cam-${clave}"><div class="dk-h"><div class="dk-id">${esc(f.nombre)}
        ${cambiado ? '<span class="tag warn">Editado</span>' : '<span class="tag">De fábrica</span>'}</div>
        <div class="dk-qty num">${vol} <small>m³ útiles</small></div></div>
      <div class="fgrid" style="margin-top:10px">${CAMPOS_CAM.map(([k, n]) => `
        <label class="f">${n} (mm)<input type="number" inputmode="numeric" min="1000" step="10" name="cam-${clave}-${k}" value="${Math.round(v[k] * 10)}"></label>`).join('')}</div>
      ${cambiado ? `<p class="small muted" style="margin:8px 0 0">De fábrica: ${CAMPOS_CAM.map(([k, n]) => `${n.toLowerCase()} ${f[k] * 10}`).join(' · ')} mm</p>` : ''}</div>`;
  };
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-h" style="justify-content:space-between">
      <h2>Medidas de los camiones</h2>
      <div class="row"><button class="btn" data-act="restablecerCamiones">Volver a las de fábrica</button>
        <button class="btn primary" data-act="guardarCamiones">Guardar medidas</button></div>
    </div><div class="panel-b">
      <p style="margin-top:0;max-width:72ch">Las medidas útiles de la caja de cada vehículo, en milímetros. Las usa todo el cubicaje (pedidos, cubicador y visor 3D). Los cubicajes ya calculados no cambian solos: se actualizan al cubicar de nuevo.</p>
      ${tarjeta('rampla')}${tarjeta('camion50')}
    </div></div>`;
}
async function guardarCamiones(restablecer){
  const num = n => +String((document.querySelector(`[name="${n}"]`) || {}).value || '').replace(',', '.');
  const camiones = {};
  for (const clave of Object.keys(FABRICA_CAM)){
    camiones[clave] = {};
    for (const [k] of CAMPOS_CAM)
      camiones[clave][k] = restablecer ? FABRICA_CAM[clave][k] : num(`cam-${clave}-${k}`) / 10;     // mm → cm
  }
  try { UI.ajustes = await api('PUT', '/ajustes-cubicaje', {...(UI.ajustes || {}), camiones}); }
  catch(e){ return toast(e.message); }
  UI.cubicaje = {}; UI.autoCub = {};                         // lo calculado con las medidas anteriores se rehace al cubicar
  if (typeof pedirCalculo === 'function' && UI.cubIniciado) pedirCalculo();
  toast(restablecer ? 'Medidas de fábrica restauradas' : 'Medidas de los camiones guardadas');
  render();
}

function vistaConfiguracion(){
  return `<div class="panel" style="margin-bottom:20px"><div class="panel-b">
      <h2 style="margin:0 0 6px">Configuración</h2>
      <p class="small muted" style="margin:0;max-width:72ch">Los datos que usa el cubicaje y el análisis: las reglas de cada cliente y la Base de Medidas. Se cargan una vez y quedan guardados.</p>
    </div></div>` + seccionConexion() + seccionPasosAnalisis() + seccionCamiones() + seccionClientes() + seccionMedidas() + seccionKits();
}
