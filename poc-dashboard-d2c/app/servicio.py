"""Orquesta la carga de datos y arma los agregados de cada pagina del dashboard.

ACTUALIZACION EN VIVO
  - Un monitor en segundo plano hace cada pocos segundos una consulta LIVIANA (solo conteos).
  - Si detecta un cambio (pedido nuevo, cambio de estado, ingreso a SAP, factura) recarga TODO
    al tiro. Si no hay cambios, no molesta a las bases.
  - El navegador pregunta cada pocos segundos por la "version" (consulta barata, sin SQL).

Los filtros (slicers, marcadores) se aplican en memoria: responden al instante.
"""
from __future__ import annotations

import hashlib
import math
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import calidad, snapshot, items as lineas, modelo, queries, skus
from .config import settings
from .demo import datos_demo, firma_demo

_RELOAD_LOCK = threading.Lock()
_STOP = threading.Event()
_THREAD: threading.Thread | None = None
_CACHE: dict = {"ts": 0.0, "dim": None, "hoy": None, "ref": None, "version": "0",
                "error": None, "consulta": None, "ultimo_pedido": None}
_MON: dict = {"firma": None, "ultima_ok": 0.0, "error": None, "cargas": 0}
_PROG: dict = {"inicio": None, "pasos": {}, "total": None, "modelo": None}   # avance y tiempos de la carga
_STK: dict = {"df": None, "t": 0.0, "hilo": None, "listo": threading.Event(), "seg": None, "error": None, "inicio": None, "huella": None}
_STK_LOCK = threading.Lock()
_PRIMERA_VEZ: dict = {}        # Sequence -> instante en que se vio por primera vez (tras la 1a carga)

ORDEN_ESTADO = ["Integrado · Pendiente", "No integrado · Pendiente",
                "No integrado · Facturado", "Integrado · Facturado", "Cancelado"]
ABIERTOS = ["Integrado · Pendiente", "No integrado · Pendiente", "No integrado · Facturado"]
# Estados del grafico de entrega estimada (pedidos abiertos):
#  - En proceso (On time): integrado en SAP y todavia dentro del plazo (entrega estimada de hoy en adelante)
#  - Atrasado (Out time):  integrado en SAP y con la entrega estimada ya vencida
#  - No integrado:         todavia sin pedido en SAP (sea cual sea su status en VTEX), pendiente de integrar
ENT_ESTADOS = ["Integrado · En proceso (On time)", "Integrado · Atrasado (Out time)", "No integrado · Pendiente"]
COLOR_ESTADO = {
    "Integrado · Facturado": "#2F9E6B", "Integrado · Pendiente": "#3B7DD8",
    "No integrado · Facturado": "#D0483A", "No integrado · Pendiente": "#E09A22",
    "Cancelado": "#A3AFBD",
}
BASE_BODEGA = ["EC01", "POST_Fechado"]
# Marcadores del Power BI: cada boton fija su propio alcance (igual que los bookmarks).
ALERTAS = {
    "bws": {"col": "Alerta BWS", "val": "Atención BWS", "ov": {"bodega": ["EC01"], "sla_excluir": ["Servicios"]}},
    "pos": {"col": "Alerta POST Fechado", "val": "POST Fechado", "ov": {"bodega": BASE_BODEGA}},
    "mkp": {"col": "Alerta MKP", "val": "Atención MKP", "ov": {"bodega": BASE_BODEGA}},
    "fac": {"col": "Facturado Sin Despacho", "val": "Facturado sin despacho", "ov": {"bodega": BASE_BODEGA}},
}
DIM_KEYS = ("canal", "cliente", "status", "sla", "sla_excluir", "bodega", "buscar", "clasif2", "codigo")


# --------------------------------------------------------------------------- utilidades
def _sanear(obj):
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _sanear(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanear(v) for v in obj]
    if isinstance(obj, np.floating):
        f = float(obj)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    if obj is None or isinstance(obj, (str, int, bool)):
        return obj
    try:
        if obj is pd.NaT or pd.isna(obj):
            return None
    except (ValueError, TypeError):
        pass
    return obj


def _cargar_crudo():
    """Ejecuta las 6 consultas EN PARALELO (VTEX y SAP estan en servidores distintos) y mide cada una."""
    if settings.demo:
        t0 = time.time()
        r = datos_demo()
        _PROG.update(inicio=t0, total=round(time.time() - t0, 1),
                     pasos={"Datos de ejemplo": {"estado": "ok", "seg": round(time.time() - t0, 1), "filas": len(r[0])}})
        return r
    if settings.fuente_snapshot:
        from . import snapshot
        t0 = time.time()
        fr, man = snapshot.cargar()
        _CACHE["manifiesto"] = man
        _PROG.update(inicio=t0, total=round(time.time() - t0, 1),
                     pasos={"Paquete de datos " + man["id"]: {"estado": "ok", "seg": round(time.time() - t0, 1), "filas": len(fr["orders"])}})
        return fr["orders"], fr["items"], fr["sap"], fr["fact"], fr["stock"], pd.Timestamp(man["hoy"])
    tareas = {"Pedidos VTEX": queries.q_orders, "Líneas VTEX": queries.q_order_items,
              "Ingresos SAP": queries.q_sap_ingresos, "Facturación SAP": queries.q_facturacion,
              "Fecha de hoy": queries.q_hoy_cl}
    _PROG.update(inicio=time.time(), total=None, pasos={k: {"estado": "cargando"} for k in tareas})
    _pedir_stock()                                  # arranca en paralelo, sin frenar al resto

    def correr(nombre, fn):
        t0 = time.time()
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001
            _PROG["pasos"][nombre] = {"estado": "error", "seg": round(time.time() - t0, 1)}
            raise RuntimeError(f"{nombre}: {e}") from e
        filas = len(r) if isinstance(r, pd.DataFrame) else None
        _PROG["pasos"][nombre] = {"estado": "ok", "seg": round(time.time() - t0, 1), "filas": filas}
        print(f"  [carga] {nombre}: {time.time() - t0:.1f} s" + (f", {filas} filas" if filas is not None else ""), flush=True)
        return r

    with ThreadPoolExecutor(max_workers=len(tareas)) as ex:
        fut = {k: ex.submit(correr, k, fn) for k, fn in tareas.items()}
        res = {k: f.result() for k, f in fut.items()}
    stock = _esperar_stock()
    _PROG["total"] = round(time.time() - _PROG["inicio"], 1)
    print(f"  [carga] consultas listas en {_PROG['total']} s (en paralelo)", flush=True)
    return (res["Pedidos VTEX"], res["Líneas VTEX"], res["Ingresos SAP"],
            res["Facturación SAP"], stock, res["Fecha de hoy"])


# --------------------------------------------------------------------------- stock aparte
def _cargar_stock_hilo():
    t0 = time.time()
    _STK.update(inicio=t0, error=None)
    _PROG["pasos"]["Stock VTEX"] = {"estado": "cargando"}
    try:
        df = queries.q_stock_vtex()
        err = queries.ERROR_STOCK[0] if queries.ERROR_STOCK else None
    except Exception as e:  # noqa: BLE001
        df, err = pd.DataFrame(columns=["codigoSap", "VTEX", "Reservado"]), str(e)[:300]
    seg = round(time.time() - t0, 1)
    huella = (len(df), float(pd.to_numeric(df["VTEX"], errors="coerce").sum()) if len(df) else 0.0)
    cambio = _STK["huella"] != huella
    with _STK_LOCK:
        if err and _STK["df"] is not None and len(_STK["df"]):
            pass                                       # si falla una actualizacion, se conserva el ultimo stock bueno
        else:
            _STK["df"] = df
        _STK.update(t=time.time(), seg=seg, error=err, huella=huella if not err else _STK["huella"])
    _PROG["pasos"]["Stock VTEX"] = {"estado": "error" if err else "ok", "seg": seg, "filas": len(df)}
    print(f"  [carga] Stock VTEX: {seg:.1f} s, {len(df)} filas" + (f" (ERROR: {err[:80]})" if err else ""), flush=True)
    _STK["listo"].set()
    if cambio and not err and _CACHE["dim"] is not None:   # llego despues del tablero: se reconstruye con el stock (no vuelve a consultar el stock)
        try:
            _recargar(forzar=True)
        except Exception:  # noqa: BLE001
            pass


def _pedir_stock() -> None:
    """Lanza la consulta de stock en su propio hilo si no hay una corriendo y el stock guardado ya caduco (o no hay)."""
    with _STK_LOCK:
        h = _STK["hilo"]
        fresco = _STK["df"] is not None and time.time() - _STK["t"] < settings.stock_ttl
        if fresco or (h is not None and h.is_alive()):
            return
        _STK["listo"].clear()
        _STK["hilo"] = threading.Thread(target=_cargar_stock_hilo, daemon=True, name="stock-vtex")
        _STK["hilo"].start()


def _esperar_stock() -> pd.DataFrame:
    """Stock para esta carga: el guardado (aunque este viejo) o, la primera vez, lo que llegue en STOCK_ESPERA_SEGUNDOS."""
    if _STK["df"] is None:
        _STK["listo"].wait(settings.stock_espera)
    with _STK_LOCK:
        df = _STK["df"]
    if df is None:
        _PROG["pasos"]["Stock VTEX"] = {"estado": "cargando", "seg": None}
        return pd.DataFrame(columns=["codigoSap", "VTEX", "Reservado"])      # el tablero sale sin stock; se completa solo al llegar
    return df


# --------------------------------------------------------------------------- carga y monitor
def _recargar(forzar: bool = False):
    """Carga completa de las bases y reconstruccion del modelo. Una a la vez."""
    with _RELOAD_LOCK:
        if not forzar and _CACHE["dim"] is not None:
            return
        orders, items, sap, fact, stock, hoy = _cargar_crudo()
        try:                                                    # controles de calidad del pipeline (ver calidad.py)
            _CACHE["calidad"] = ((_CACHE.get("manifiesto") or {}).get("calidad") if settings.fuente_snapshot
                                 else calidad.evaluar(orders, items, sap, fact, stock, hoy, settings.fecha_validada))
        except Exception as e:  # noqa: BLE001
            _CACHE["calidad"] = {"controles": [], "ok": 0, "alertas": 0, "fallas": 1, "puntaje": 0, "error": str(e)[:150]}
        tm = time.time()
        m = modelo.construir(orders, items, sap, fact, stock, hoy)
        _PROG["modelo"] = round(time.time() - tm, 1)
        dim, hoy, ref = m["dim"], m["hoy"], m["ref"]
        ultimo = None
        try:
            col = "Creation_DateTime" if "Creation_DateTime" in orders.columns else "Creation_Date"
            u = pd.to_datetime(orders[col]).max()
            ultimo = None if pd.isna(u) else u.strftime("%d-%m-%y %H:%M")
        except Exception:  # noqa: BLE001
            pass
        h = int(pd.util.hash_pandas_object(
            dim[["Sequence", "Status", "Estado Ingreso", "Facturado Sin Despacho"]].astype(str),
            index=False).sum())
        ver = hashlib.md5(f"{len(dim)}|{h}|{ref}".encode()).hexdigest()[:12]
        ahora = time.time()
        prev = _CACHE["dim"]
        if prev is not None:                       # pedidos que no estaban en la carga anterior
            for s in set(dim["Sequence"]) - set(prev["Sequence"]):
                _PRIMERA_VEZ.setdefault(s, ahora)
        for s in [s for s, t in _PRIMERA_VEZ.items() if ahora - t > 3600]:
            _PRIMERA_VEZ.pop(s, None)
        _CACHE.update(ts=ahora, dim=dim, hoy=hoy, ref=ref, version=ver, error=None, stock=stock,
                      consulta=time.strftime("%H:%M:%S"), ultimo_pedido=ultimo, codigos=_codigos_por_pedido(items))
        if settings.fuente_snapshot:
            _CACHE["firma"] = _firma()
            _CACHE["consulta"] = "paquete " + str((_CACHE.get("manifiesto") or {}).get("creado_utc", ""))
        _MON["cargas"] += 1


def _cargar_dim():
    if _CACHE["dim"] is None:
        try:
            _recargar()
        except Exception as e:  # noqa: BLE001
            _CACHE["error"] = {"msg": str(e), "trace": traceback.format_exc()[-1500:]}
            raise
    elif (_THREAD is None or not _THREAD.is_alive()) and time.time() - _CACHE["ts"] > settings.recarga_maxima:
        _recargar(forzar=True)         # sin monitor activo: igual se mantiene al dia
    return _CACHE["dim"], _CACHE["hoy"]


def _firma() -> str:
    if settings.fuente_snapshot:
        from . import snapshot
        p = snapshot.puntero()
        return p["id"] if p else "sin-datos"
    return str(firma_demo()) if settings.demo else queries.q_firma()


def _monitor():
    while not _STOP.is_set():
        firma = None
        try:                                     # 1) deteccion rapida de cambios (consulta liviana)
            firma = _firma()
            _MON.update(ultima_ok=time.time(), error=None)
        except Exception as e:  # noqa: BLE001
            _MON["error"] = str(e)[:220]
        try:                                     # 2) recarga completa si hubo cambio, o de respaldo cada
            vieja = time.time() - _CACHE["ts"] > settings.recarga_maxima   # RECARGA_MAXIMA aunque 1) falle
            cambio = firma is not None and firma != _MON["firma"]
            if _CACHE["dim"] is None or cambio or vieja:
                _recargar(forzar=True)
                if firma is not None:
                    _MON["firma"] = firma
        except Exception as e:  # noqa: BLE001
            _MON["error"] = str(e)[:220]
        _STOP.wait(settings.revisar_cada)


def iniciar_monitor():
    global _THREAD
    if _THREAD is not None and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_monitor, name="monitor-cambios", daemon=True)
    _THREAD.start()


def detener_monitor():
    _STOP.set()


def estado_version() -> dict:
    """Respuesta barata para el navegador: version actual + hace cuanto se reviso por ultima vez."""
    ahora = time.time()
    if settings.fuente_snapshot and _CACHE["dim"] is not None:       # sin hilo vigilante en Vercel: se mira el puntero (barato) en cada consulta
        try:
            if _firma() != _CACHE.get("firma"):
                _recargar(forzar=True)
                _CACHE["firma"] = _firma()
            _MON.update(ultima_ok=ahora, error=None)
        except Exception as e:  # noqa: BLE001
            _MON["error"] = str(e)[:200]
    rev = int(ahora - _MON["ultima_ok"]) if _MON["ultima_ok"] else None
    # 'lento': falla la deteccion rapida pero los datos se siguen recargando (respaldo)
    estado = "ok"
    if _MON["error"]:
        al_dia = _CACHE["dim"] is not None and ahora - _CACHE["ts"] <= settings.recarga_maxima + 3 * settings.revisar_cada
        estado = "lento" if al_dia else "sin_bases"
    return {"version": _CACHE["version"], "revisado": rev, "error": _MON["error"], "estado": estado,
            "respaldo_min": max(1, round(settings.recarga_maxima / 60)),
            "carga": {"inicio": _PROG["inicio"], "pasos": _PROG["pasos"], "total": _PROG["total"], "modelo": _PROG["modelo"]},
            "consulta": _CACHE["consulta"], "cargado": _CACHE["dim"] is not None,
            "poll": settings.navegador_cada}


def version() -> str:
    _cargar_dim()
    return _CACHE["version"]


def _snapshot():
    _cargar_dim()
    return _CACHE["dim"], _CACHE["hoy"], _CACHE["ref"]


# --------------------------------------------------------------------------- filtros
def opciones_filtros() -> dict:
    dim, hoy, ref = _snapshot()

    def ops(col):
        return sorted(str(x) for x in dim[col].dropna().unique())
    fechas = dim["Creation_Date"].dropna()
    return {"canal": ops("Canal"), "cliente": ops("SalesChannelName"), "status": ops("Status"),
            "sla": ops("SLA_Type"), "bodega": ops("warehouse"), "bodega_base": BASE_BODEGA,
            "estado_pedido": ORDEN_ESTADO, "hoy": hoy.strftime("%Y-%m-%d"),
            "fecha_min": fechas.min().strftime("%Y-%m-%d"), "fecha_max": fechas.max().strftime("%Y-%m-%d")}


def _sel_dia(f: dict) -> bool:
    """Un clic en una barra de dia deja desde = hasta: es una seleccion de dia (como en Power BI)."""
    return bool(f.get("fecha_ini") and f.get("fecha_fin") and f["fecha_ini"] == f["fecha_fin"])


def _sel_mes(f: dict) -> bool:
    """Un clic en una barra de mes deja del dia 1 a un dia del mismo mes."""
    ini, fin = str(f.get("fecha_ini") or ""), str(f.get("fecha_fin") or "")
    return len(ini) == 10 and len(fin) == 10 and ini[:7] == fin[:7] and ini[8:10] == "01"


_CLAS_SEQ: dict = {"version": None, "d": {}}


def _codigos_por_pedido(items: pd.DataFrame) -> pd.DataFrame:
    """Sequence y codigo SAP de cada linea (sin ceros a la izquierda), para buscar pedidos por codigo de producto."""
    col = settings.item_col_sku or "Reference_Code"
    if items is None or col not in getattr(items, "columns", []) or "Sequence" not in items.columns:
        return pd.DataFrame({"Sequence": pd.Series(dtype=str), "cod": pd.Series(dtype=str)})
    t = pd.DataFrame({"Sequence": items["Sequence"].astype(str).str.strip(), "cod": skus.limpiar(items[col]).str.upper()})
    return t.drop_duplicates().reset_index(drop=True)


def _mascara_busqueda(d: pd.DataFrame, q: str) -> pd.Series:
    """Busca el pedido en Sequence, PV SAP, Order (MEL-2000017857656370) y N° de orden del cliente (2000017857656370)."""
    m = pd.Series(False, index=d.index)
    for c in ("Sequence", "Order", "Pedido SAP", "Pedido_Cliente"):
        if c in d.columns:
            m |= d[c].astype(str).str.contains(q, case=False, regex=False, na=False)
    return m


def secuencias_codigo(q: str) -> set:
    """Sequence de los pedidos que traen un producto con ese codigo SAP (con o sin ceros; desde 4 caracteres acepta una parte)."""
    cods = _CACHE.get("codigos")
    qc = str(q or "").strip().upper().lstrip("0")
    if cods is None or not qc:
        return set()
    sel = cods["cod"] == qc if len(qc) < 4 else cods["cod"].str.contains(qc, regex=False, na=False)
    return set(cods.loc[sel, "Sequence"])


def secuencias_clasif2(nombres) -> set:
    """Sequence de los pedidos con al menos un producto de esas clasificaciones 2 (maestra de productos x lineas), por version de datos."""
    from . import maestra
    claves = tuple(sorted(str(x) for x in (nombres if isinstance(nombres, (list, tuple)) else [nombres])))
    if _CLAS_SEQ["version"] != _CACHE["version"]:
        _CLAS_SEQ.update(version=_CACHE["version"], d={})
    if claves not in _CLAS_SEQ["d"]:
        mae, err, _ = maestra.cargar()
        if mae is None:
            raise RuntimeError("No se puede filtrar por clasificación: " + (err or "falta la maestra de productos"))
        _, _, lin, _ = lineas_todas()
        m = lin.merge(mae[["SKU", "Clasif2"]], on="SKU", how="left")
        m["Clasif2"] = m["Clasif2"].fillna("Sin clasificar")
        _CLAS_SEQ["d"][claves] = set(m.loc[m["Clasif2"].isin(claves), "Sequence"])
    return _CLAS_SEQ["d"][claves]


def mascara_entrega(d: pd.DataFrame, claves, hoy: pd.Timestamp) -> pd.Series:
    """Pedidos ABIERTOS cuya entrega estimada cae en alguna de las claves: 'vencido' (antes de hoy), 'hoy', '<' (antes de la ventana),
    '>' (despues de la ventana) o una fecha AAAA-MM-DD. Es la misma ventana que dibuja el grafico de entrega estimada."""
    sed = d["Shipping_Estimate_Date"]
    base = d["Estado Pedido"].isin(ABIERTOS) & sed.notna() & (sed.dt.year >= 2000)
    dia = sed.dt.normalize()
    m = pd.Series(False, index=d.index)
    for k in (claves if isinstance(claves, (list, tuple, set)) else [claves]):
        k = str(k)
        if k == "vencido":
            m |= dia < hoy
        elif k == "hoy":
            m |= dia == hoy
        elif k == "<":
            m |= dia < hoy - pd.Timedelta(days=6)
        elif k == ">":
            m |= dia > hoy + pd.Timedelta(days=14)
        elif len(k) == 10:
            try:
                m |= dia == pd.Timestamp(k)
            except ValueError:
                pass
    return base & m


def estado_entrega(d: pd.DataFrame, hoy: pd.Timestamp) -> pd.Series:
    """Estado de entrega de cada pedido abierto (ver ENT_ESTADOS); vacio para los que no estan abiertos."""
    sed = d["Shipping_Estimate_Date"].dt.normalize()
    ip = d["Estado Pedido"] == "Integrado · Pendiente"
    out = pd.Series(np.nan, index=d.index, dtype=object)
    out[ip & (sed < hoy)] = ENT_ESTADOS[1]
    out[ip & ~(sed < hoy)] = ENT_ESTADOS[0]
    out[d["Estado Pedido"].isin(["No integrado · Pendiente", "No integrado · Facturado"])] = ENT_ESTADOS[2]
    return out


def _aplicar_filtros(dim: pd.DataFrame, f: dict) -> pd.DataFrame:
    d = dim
    if f.get("alcance") == "abiertos":                       # = filtro de pagina Trazabilidad "En seguimiento"
        d = d[d["Trazabilidad"] == "En seguimiento"]
    if f.get("bodega"):
        d = d[d["warehouse"].isin(f["bodega"])]
    if f.get("sla_excluir"):
        d = d[~d["SLA_Type"].isin(f["sla_excluir"])]
    if f.get("canal"):
        d = d[d["Canal"].isin(f["canal"])]
    if f.get("cliente"):
        d = d[d["SalesChannelName"].isin(f["cliente"])]
    if f.get("status"):
        d = d[d["Status"].isin(f["status"])]
    if f.get("sla"):
        d = d[d["SLA_Type"].isin(f["sla"])]
    if f.get("clasif2"):                                     # clic en una barra de "Ventas por Clasif2": pedidos que traen productos de esa clasificacion
        d = d[d["Sequence"].isin(secuencias_clasif2(f["clasif2"]))]
    if f.get("entrega"):                                     # clic en una barra del grafico de entrega estimada
        d = d[mascara_entrega(d, f["entrega"], _CACHE["hoy"])]
    if f.get("causa"):                                       # clic en una causa de pendiente
        d = d[d["Causa Pendiente"].isin(f["causa"])]
    if f.get("estado_ent"):                                  # clic en un estado de la leyenda del grafico de entrega estimada
        d = d[estado_entrega(d, _CACHE["hoy"]).isin(f["estado_ent"])]
    if f.get("estado_ped"):                                  # clic en un estado del pedido (leyenda de los graficos)
        d = d[d["Estado Pedido"].isin(f["estado_ped"])]
    q = str(f.get("buscar") or "").strip()
    if q:
        d = d[_mascara_busqueda(d, q)]
    cod = str(f.get("codigo") or "").strip()
    if cod:                                                  # filtro de producto por codigo SAP
        d = d[d["Sequence"].isin(secuencias_codigo(cod))]
    if f.get("fecha_ini"):
        d = d[d["Creation_Date"] >= pd.Timestamp(f["fecha_ini"])]
    if f.get("fecha_fin"):
        d = d[d["Creation_Date"] <= pd.Timestamp(f["fecha_fin"])]
    t = f.get("tarjeta")
    if t == "ing":
        d = d[d["Estado Ingreso"] == "Ingresado"]
    elif t == "noing":
        d = d[d["Estado Ingreso"] == "No ingresado"]
    elif t == "canc":
        d = d[d["Estado Ingreso"] == "Cancelado VTEX"]
    a = ALERTAS.get(f.get("alerta") or "")
    if a:
        d = d[d[a["col"]] == a["val"]]
    return d


# --------------------------------------------------------------------------- agregados
def _delta(a, b):
    if a is None or b is None:
        return None
    return round(a - b, 4)


def _mtd_anterior(dim, hoy):
    """Mismo tramo (dia 1 al dia de hoy) del mes anterior."""
    dia = hoy.day
    fin_ant = hoy.replace(day=1) - pd.Timedelta(days=1)
    ini_ant = fin_ant.replace(day=1)
    corte = min(ini_ant + pd.Timedelta(days=dia - 1), fin_ant)
    sub = dim[(dim["Creation_Date"] >= ini_ant) & (dim["Creation_Date"] <= corte)]
    return modelo.medidas(sub) if len(sub) else {}


def _matriz(dim):
    """Pedidos por dia de CREACION x estado (pestana Diagnostico)."""
    if not len(dim):
        return {"fechas": [], "columnas": ORDEN_ESTADO, "filas": [],
                "totales_col": [0] * len(ORDEN_ESTADO), "totales_fila": [], "total": 0}
    piv = dim.pivot_table(index=dim["Creation_Date"].dt.strftime("%Y-%m-%d"), columns="Estado Pedido",
                          values="Sequence", aggfunc="count", fill_value=0)
    for c in ORDEN_ESTADO:
        if c not in piv.columns:
            piv[c] = 0
    piv = piv[ORDEN_ESTADO]
    return {"fechas": list(piv.index), "columnas": ORDEN_ESTADO, "filas": piv.values.tolist(),
            "totales_col": piv.sum(axis=0).tolist(), "totales_fila": piv.sum(axis=1).tolist(),
            "total": int(piv.values.sum())}


def _matriz_entrega(dim, hoy):
    """Pedidos ABIERTOS por dia de ENTREGA ESTIMADA x estado de entrega (En proceso / Atrasado / No integrado)."""
    d = dim[dim["Estado Pedido"].isin(ABIERTOS) & dim["Shipping_Estimate_Date"].notna()
            & (dim["Shipping_Estimate_Date"].dt.year >= 2000)]
    vacio = {"cols": [], "estados": ENT_ESTADOS, "filas": [[] for _ in ENT_ESTADOS], "totales": [], "total": 0}
    if not len(d):
        return vacio
    ini, fin = hoy - pd.Timedelta(days=6), hoy + pd.Timedelta(days=14)
    sed = d["Shipping_Estimate_Date"].dt.normalize()
    clave = sed.map(lambda x: "<" if x < ini else (">" if x > fin else x.strftime("%Y-%m-%d")))
    piv = d.assign(_k=clave, _e=estado_entrega(d, hoy)).pivot_table(index="_e", columns="_k", values="Sequence", aggfunc="count",
                                                                      fill_value=0).reindex(ENT_ESTADOS, fill_value=0)
    fechas = sorted(c for c in piv.columns if c not in ("<", ">"))
    orden = (["<"] if "<" in piv.columns else []) + fechas + ([">"] if ">" in piv.columns else [])
    cols = []
    for k in orden:
        if k == "<":
            cols.append({"k": k, "etq": "Anteriores", "rel": -1})
        elif k == ">":
            cols.append({"k": k, "etq": "Posteriores", "rel": 1})
        else:
            f = pd.Timestamp(k)
            cols.append({"k": k, "etq": f.strftime("%d-%m"), "dow": "LMXJVSD"[f.weekday()], "rel": -1 if f < hoy else (0 if f == hoy else 1)})
    piv = piv[orden]
    return {"cols": cols, "estados": ENT_ESTADOS, "filas": piv.values.tolist(),
            "totales": piv.sum(axis=0).tolist(), "total": int(piv.values.sum())}


def _cierre(base, hoy):
    """% cumplimiento y antiguedad promedio al CIERRE de cada mes ya terminado (medida 'Es Mes Cerrado')."""
    actual = hoy.strftime("%Y-%m")
    meses, cumpl, antig = [], [], []
    for mes, g in base.groupby("Mes"):
        if mes >= actual:
            continue
        b = g[g["Cumple Entrega al Cierre"].notna()]
        a = g["Antigüedad al Cierre"].dropna()
        meses.append(mes)
        cumpl.append(round(float((b["Cumple Entrega al Cierre"] == "En plazo").mean()), 4) if len(b) else None)
        antig.append(round(float(a.mean()), 2) if len(a) else None)
    return {"meses": meses, "cumpl": cumpl, "antig": antig}


def _composicion(dim):
    if not len(dim):
        return {"meses": [], "columnas": ORDEN_ESTADO, "filas": []}
    comp = dim.pivot_table(index="Mes", columns="Estado Pedido", values="Sequence", aggfunc="count", fill_value=0)
    for c in ORDEN_ESTADO:
        if c not in comp.columns:
            comp[c] = 0
    comp = comp[ORDEN_ESTADO].sort_index()
    return {"meses": list(comp.index), "columnas": ORDEN_ESTADO, "filas": comp.values.tolist()}


def _canal(dim, sin_fecha, hoy):
    """Riesgo por canal. 'Vigentes' = vigentes del MES ACTUAL (igual que 'Pedidos Vigentes Mes Actual')."""
    mes_ini = hoy.replace(day=1)
    mes = sin_fecha[(sin_fecha["Creation_Date"] >= mes_ini) & (sin_fecha["Creation_Date"] <= hoy)]
    vm = mes[mes["Estado Pedido"] != "Cancelado"].groupby("Canal").size()
    pm = mes[mes["Status"] == "ready-for-handling"].groupby("Canal").size()
    out = []
    for c in sorted(set(dim["Canal"].unique()) | set(vm.index)):
        g = dim[dim["Canal"] == c]
        v = int(vm.get(c, 0))
        pp = int(pm.get(c, 0))
        no_int = g.loc[g["Estado Ingreso"] == "No ingresado", "Total_Value"].sum()
        fsd = g.loc[g["Facturado Sin Despacho"] == "Facturado sin despacho", "Total_Value"].sum()
        out.append({"canal": c, "vigentes": v, "pendientes": pp,
                    "pct_pendiente": round(pp / v, 4) if v else None,
                    "monto_riesgo": float((no_int or 0) + (fsd or 0))})
    out.sort(key=lambda x: x["monto_riesgo"], reverse=True)
    return out


def _top(dim, col, n=12):
    vc = dim[col].value_counts().head(n)
    return {"labels": [str(x) for x in vc.index], "valores": [int(v) for v in vc.values],
            "total": int(dim[col].nunique())}


# Columnas por las que se puede ordenar cada tabla (clave del navegador -> columna del modelo)
ORDEN_DET = {"sequence": "Sequence", "pedido_sap": "Pedido SAP", "orden": "Order", "estado": "Estado Pedido", "canal": "Canal", "cliente": "SalesChannelName",
             "sla": "SLA_Type", "fecha": "Creation_Date", "sed": "Shipping_Estimate_Date", "monto": "Total_Value"}
ORDEN_CRIT = {"sequence": "Sequence", "canal": "Canal", "dias": "Dias Facturado Pendiente", "monto": "Total_Value"}


def _ordenar(df, orden, mapa):
    """Ordena TODO el conjunto filtrado (no solo lo visible). Vacios siempre al final.
    Empate (ej. misma fecha de creacion): Sequence, en el mismo sentido (mayor = mas reciente)."""
    if not isinstance(orden, dict) or orden.get("col") not in mapa:
        return None
    asc = orden.get("dir") != "desc"
    col = mapa[orden["col"]]
    d = df.copy()
    k = d[col]
    if col in ("Sequence", "Pedido SAP"):
        k = pd.to_numeric(k.replace("", np.nan), errors="coerce").fillna(
            pd.to_numeric(k.astype(str).str.extract(r"(\d+)")[0], errors="coerce"))
    d["_k"] = k
    d["_s"] = pd.to_numeric(d["Sequence"], errors="coerce")
    return d.sort_values(["_k", "_s"], ascending=[asc, asc], na_position="last", kind="mergesort")


def _criticos(dim, orden=None):
    crit = dim[dim["Facturado Sin Despacho"] == "Facturado sin despacho"].copy()
    o = _ordenar(crit, orden, ORDEN_CRIT)
    crit = o if o is not None else crit.sort_values("Dias Facturado Pendiente", ascending=False)
    filas = [{"sequence": r["Sequence"], "canal": r["Canal"],
              "dias": None if pd.isna(r["Dias Facturado Pendiente"]) else int(r["Dias Facturado Pendiente"]),
              "monto": float(r["Total_Value"] or 0), "pedido_sap": r["Pedido SAP"]}
             for _, r in crit.head(80).iterrows()]
    return filas, {"n": int(len(crit)), "monto": float(crit["Total_Value"].sum() or 0)}


COLS_DET = ["Sequence", "Creation_Date", "Estado Pedido", "Canal", "SLA_Type", "warehouse", "Status", "Total_Value",
            "Pedido SAP", "Shipping_Estimate_Date", "Antigüedad Días", "SalesChannelName", "Order", "Pedido_Cliente"]


def _fecha(serie):
    return serie.dt.strftime("%Y-%m-%d").fillna("").tolist()


def _detalle(dim, recientes, orden=None):
    det = dim[COLS_DET].copy()               # solo las columnas que se muestran: copiar las ~40 del modelo era lo mas caro
    det["_nuevo"] = det["Sequence"].isin(recientes)
    det["_ord"] = det["Estado Pedido"].map({e: i for i, e in enumerate(ORDEN_ESTADO)}).fillna(9)
    o = _ordenar(det, orden, ORDEN_DET)
    if o is not None:
        det = o.head(500)                    # orden elegido por el usuario sobre TODO el conjunto
    else:
        det = det.sort_values(["_nuevo", "_ord", "Antigüedad Días"], ascending=[False, True, False]).head(500)
    cols = zip(det["Sequence"], _fecha(det["Creation_Date"]), det["Estado Pedido"], det["Canal"], det["SLA_Type"],
               det["warehouse"], det["Status"], det["Total_Value"].fillna(0).astype(float), det["Pedido SAP"],
               det["_nuevo"], _fecha(det["Shipping_Estimate_Date"]), det["SalesChannelName"], det["Order"], det["Pedido_Cliente"])
    return [{"sequence": sq, "fecha": f, "estado": e, "canal": c, "sla": sla, "warehouse": w, "status": st, "monto": m,
             "pedido_sap": ps, "nuevo": bool(n), "sed": sed, "cliente": cl, "orden": str(o or ""), "pedido_cliente": str(pc or "")}
            for sq, f, e, c, sla, w, st, m, ps, n, sed, cl, o, pc in cols]


def construir(filtros: dict) -> dict:
    dim_full, hoy, ref = _snapshot()
    f = dict(filtros or {})
    dim = _aplicar_filtros(dim_full, f)
    dim.attrs["hoy"] = hoy
    sin_fecha = _aplicar_filtros(dim_full, {**f, "fecha_ini": None, "fecha_fin": None})
    # Filtrado cruzado como en Power BI: el grafico donde se hizo clic NO se filtra por su propia seleccion
    # (sigue mostrando todas las barras; el navegador resalta las elegidas). Los demas si se filtran.
    dim_sla = _aplicar_filtros(dim_full, {**f, "sla": None})
    dim_cli = _aplicar_filtros(dim_full, {**f, "cliente": None})
    dim_mes = sin_fecha if (_sel_mes(f) or _sel_dia(f)) else dim            # composicion: muestra todos los meses
    dim_dia = sin_fecha if _sel_dia(f) else dim                              # estado por dia: muestra todos los dias
    mes_ini = hoy.replace(day=1)
    mes = sin_fecha[(sin_fecha["Creation_Date"] >= mes_ini) & (sin_fecha["Creation_Date"] <= hoy)]
    vig_mes = int((mes["Estado Pedido"] != "Cancelado").sum())
    pp_mes = int((mes["Status"] == "ready-for-handling").sum())
    kpi = modelo.medidas(dim)
    kpi["pct_pendiente"] = round(pp_mes / vig_mes, 4) if vig_mes else None
    base = _aplicar_filtros(dim_full, {k: f.get(k) for k in DIM_KEYS})
    mtd = _mtd_anterior(base, hoy)

    def d(k):
        return _delta(kpi.get(k), mtd.get(k)) if mtd else None

    # tarjetas: cuentan todo el alcance (la seleccion de una tarjeta no apaga a las demas)
    dim_t = _aplicar_filtros(dim_full, {**f, "tarjeta": None})
    tarjetas = {"Órdenes VTEX": int(len(dim_t)),
                "Órdenes Integradas": int((dim_t["Estado Ingreso"] == "Ingresado").sum()),
                "Órdenes Sin PV": int((dim_t["Estado Ingreso"] == "No ingresado").sum()),
                "Órdenes Canceladas": int((dim_t["Estado Ingreso"] == "Cancelado VTEX").sum())}
    # botones de alerta: el numero es exactamente lo que se vera al presionarlos
    alertas = {}
    for k, cfg in ALERTAS.items():
        d2 = _aplicar_filtros(dim_full, {**f, "alerta": None, "tarjeta": None, "alcance": "todos", **cfg["ov"]})
        alertas[k] = int((d2[cfg["col"]] == cfg["val"]).sum())

    dim_causa = _aplicar_filtros(dim_full, {**f, "causa": None})
    pend = dim_causa[(dim_causa["Status"] == "ready-for-handling") & (dim_causa["Estado Ingreso"] == "Ingresado")]
    causa = pend["Causa Pendiente"].value_counts().to_dict() if len(pend) else {}
    dim_ent = _aplicar_filtros(dim_full, {**f, "entrega": None})
    venc = dim_ent[mascara_entrega(dim_ent, ["vencido"], hoy)]

    ahora = time.time()
    recientes = {s for s, t in _PRIMERA_VEZ.items() if ahora - t <= settings.nuevo_segundos}
    llegadas = []
    if recientes:
        sub = dim_full[dim_full["Sequence"].isin(recientes)]
        for _, r in sub.iterrows():
            llegadas.append({"seq": r["Sequence"], "canal": r["Canal"], "estado": r["Estado Pedido"],
                             "hace": int(ahora - _PRIMERA_VEZ[r["Sequence"]])})
        llegadas.sort(key=lambda x: x["hace"])
        llegadas = llegadas[:30]

    crit_filas, crit_tot = _criticos(dim, f.get("orden_crit"))
    ejecutivo = {
        "pct_integracion": {"v": kpi["pct_integracion"], "d": d("pct_integracion"), "mejor": "arriba"},
        "pct_pendiente": {"v": kpi["pct_pendiente"], "d": d("pct_pendiente"), "mejor": "abajo"},
        "pct_cumplimiento": {"v": kpi["pct_cumplimiento"], "d": None, "mejor": "arriba"},
        "antig_prom": {"v": kpi["antig_prom"], "d": None, "mejor": "abajo"},
        "pct_fac_sd": {"v": kpi["pct_fac_sd"], "d": d("pct_fac_sd"), "mejor": "abajo"},
        "monto_en_riesgo": {"v": kpi["monto_en_riesgo"], "d": None, "mejor": "abajo"}}

    payload = {
        "hoy": hoy.strftime("%Y-%m-%d"), "generado": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "version": _CACHE["version"], "consulta": _CACHE["consulta"], "ultimo_pedido": _CACHE["ultimo_pedido"],
        "kpi": kpi, "ejecutivo": ejecutivo, "tarjetas": tarjetas, "alertas": alertas, "causa": causa,
        "matriz_entrega": _matriz_entrega(dim_ent, hoy),
        "vencidos": {"n": int(len(venc)), "monto": float(venc["Total_Value"].sum() or 0)}, "monto_filtrado": float(dim["Total_Value"].sum() or 0), "matriz_dia": _matriz(dim_dia),
        "composicion": _composicion(dim_mes), "canal": _canal(dim, sin_fecha, hoy),
        "cierre": _cierre(base, hoy),
        "g_sla": _top(dim_sla, "SLA_Type"), "g_cli": _top(dim_cli, "SalesChannelName"),
        "g_noint": _top(dim_cli[dim_cli["Estado Ingreso"] == "No ingresado"], "SalesChannelName"),
        "tabla_criticos": crit_filas, "criticos_total": crit_tot,
        "detalle": _detalle(dim, recientes, f.get("orden_det")), "nuevos": [x["sequence"] for x in []],
        "llegadas": llegadas, "color_estado": COLOR_ESTADO, "orden_estado": ORDEN_ESTADO,
        "n_filtrado": int(len(dim)), "n_total": int(len(dim_full))}
    payload["nuevos"] = [r["sequence"] for r in payload["detalle"] if r["nuevo"]]
    if _CACHE.get("error"):
        payload["error"] = _CACHE["error"]["msg"]
    return _sanear(payload)


def detalle_pedido(sequence: str) -> dict | None:
    """Cabecera + lineas (codigo SAP, descripcion, cantidad, precio, monto) de un pedido, para el cajon de detalle."""
    dim, hoy, _ = _snapshot()
    sq = str(sequence).strip()
    fila = dim[dim["Sequence"] == sq]
    if fila.empty:
        return None
    r = fila.iloc[0]
    sed = r["Shipping_Estimate_Date"]
    cab = {"sequence": sq, "orden": r["Order"], "estado": r["Estado Pedido"], "status": r["Status"], "canal": r["Canal"],
           "cliente": r["SalesChannelName"], "sla": r["SLA_Type"], "warehouse": r["warehouse"],
           "fecha": r["Creation_Date"].strftime("%Y-%m-%d"), "sed": sed.strftime("%Y-%m-%d") if pd.notna(sed) else "",
           "pedido_sap": r["Pedido SAP"], "pedido_cliente": r.get("Pedido_Cliente") or "",
           "monto": float(r["Total_Value"] or 0), "unidades": float(r["Unidades"] or 0),
           "causa": r.get("Causa Pendiente") if r["Status"] == "ready-for-handling" and r["Estado Ingreso"] == "Ingresado" else None}
    out = {"pedido": cab, "lineas": [], "aviso": None, "columnas": []}
    try:
        df, info = lineas.lineas_pedido(sq, dim)
    except Exception as e:  # noqa: BLE001
        out["aviso"] = ("No se pudieron leer las líneas del pedido." if settings.serverless else
                        "No se pudieron leer las líneas del pedido: " + str(e)[:200])
        return _sanear(out)
    out["columnas"] = info["columnas"]
    faltan = [n for n, c in (("descripción", info["mapa"]["descripcion"]), ("precio", info["mapa"]["precio_unitario"])) if not c]
    if faltan and not df.empty:
        out["aviso"] = ("No encontré la columna de " + " ni de ".join(faltan) + " en OrderItems. Indica el nombre en el .env "
                        "(ITEM_COL_DESC, ITEM_COL_PRECIO). Columnas disponibles: " + ", ".join(info["columnas"]) + ".")
    out["lineas"] = [{"sku": x.SKU, "descripcion": x.Descripcion, "qty": x.Qty,
                      "precio": None if pd.isna(x.PrecioUnit) else float(x.PrecioUnit),
                      "monto": None if pd.isna(x.Monto) else float(x.Monto)} for x in df.itertuples()]
    return _sanear(out)


def base_pedidos():
    """(dim, hoy): los pedidos ya modelados, sin tocar las lineas."""
    dim, hoy, _ = _snapshot()
    return dim, hoy


def filtrar_pedidos(filtros: dict) -> pd.DataFrame:
    """Los pedidos que quedan con los mismos filtros del tablero (para calcular otras cifras sobre ellos)."""
    dim, _, _ = _snapshot()
    return _aplicar_filtros(dim, dict(filtros or {}))


def estado_stock() -> dict:
    """Por que no hay stock (o cuanto hay) para explicarlo en pantalla."""
    s = _CACHE.get("stock")
    return {"filas": 0 if s is None else int(len(s)), "error": queries.ERROR_STOCK[0] if queries.ERROR_STOCK else None,
            "ejemplo_codigos": [] if s is None or not len(s) else [str(x) for x in s["codigoSap"].head(3)],
            "cargando": bool(_STK["hilo"] is not None and _STK["hilo"].is_alive()),
            "segundos_corriendo": None if not (_STK["hilo"] is not None and _STK["hilo"].is_alive()) or not _STK["inicio"] else round(time.time() - _STK["inicio"]),
            "ultima_duracion_seg": _STK["seg"], "timeout_seg": settings.stock_timeout, "ttl_seg": settings.stock_ttl,
            "tabla": queries.INFO_STOCK["tabla"], "columnas": queries.INFO_STOCK["columnas"], "tablas_vistas": queries.INFO_STOCK["candidatas"][:5]}


COLS_EXPORT = [("Sequence", "Sequence"), ("Order", "Orden VTEX"), ("Creation_Date", "Creación"), ("Estado Pedido", "Estado"), ("Status", "Status VTEX"),
               ("Canal", "Canal"), ("SalesChannelName", "Cliente"), ("SLA_Type", "SLA Type"), ("warehouse", "Bodega"),
               ("Shipping_Estimate_Date", "Entrega estimada"), ("Pedido SAP", "Pedido SAP"), ("Pedido_Cliente", "Pedido cliente"), ("Unidades", "Unidades"), ("Total_Value", "Monto"),
               ("Causa Pendiente", "Causa pendiente"), ("Dias Facturado Pendiente", "Días facturado pendiente")]


def exportar_pedidos(filtros: dict, criticos: bool = False) -> tuple[str, int]:
    """Todos los pedidos que dejan los filtros del tablero (no solo las 500 filas de la tabla), en CSV. -> (csv, cantidad)."""
    from .exportar import a_csv
    dim, _, _ = _snapshot()
    f = dict(filtros or {})
    d = _aplicar_filtros(dim, f)
    if criticos:
        d = d[d["Facturado Sin Despacho"] == "Facturado sin despacho"]
        o = _ordenar(d.copy(), f.get("orden_crit"), ORDEN_CRIT)
        d = o if o is not None else d.sort_values("Dias Facturado Pendiente", ascending=False)
    else:
        o = _ordenar(d.copy(), f.get("orden_det"), ORDEN_DET)
        d = o if o is not None else d.sort_values(["Creation_Date", "Sequence"], ascending=[False, False])
    pend = (d["Status"] == "ready-for-handling") & (d["Estado Ingreso"] == "Ingresado")
    d = d.assign(**{"Causa Pendiente": d["Causa Pendiente"].where(pend, "")})
    fecha = lambda s: s.dt.strftime("%Y-%m-%d").fillna("")  # noqa: E731
    d = d.assign(Creation_Date=fecha(d["Creation_Date"]), Shipping_Estimate_Date=fecha(d["Shipping_Estimate_Date"]))
    cols = [c for c, _ in COLS_EXPORT]
    filas = d[cols].astype(object).where(d[cols].notna(), "").itertuples(index=False, name=None)
    return a_csv([n for _, n in COLS_EXPORT], filas), int(len(d))


def stock_vtex():
    """Stock por codigo SAP (disponible = VTEX - Reservado), o None si no hay datos de stock."""
    _cargar_dim()
    if not (settings.demo or settings.fuente_snapshot):
        _pedir_stock()                                           # renueva en segundo plano si caduco
    s = _STK["df"] if (_STK["df"] is not None and len(_STK["df"])) else _CACHE.get("stock")
    if s is None or len(s) == 0:
        return None
    out = pd.DataFrame({"SKU": skus.limpiar(s["codigoSap"]),
                        "VTEX": pd.to_numeric(s["VTEX"], errors="coerce").fillna(0),
                        "Reservado": pd.to_numeric(s["Reservado"], errors="coerce").fillna(0)}).groupby("SKU", as_index=False).sum()
    out["Disponible"] = out["VTEX"] - out["Reservado"]
    return out


def informe_calidad() -> dict:
    _cargar_dim()
    return _CACHE.get("calidad") or {"controles": [], "ok": 0, "alertas": 0, "fallas": 0, "puntaje": None}


def linaje() -> dict:
    """De donde salen los datos y que les paso (documentado para auditoria). Sin servidores ni credenciales."""
    _cargar_dim()
    man = _CACHE.get("manifiesto")
    if settings.fuente_snapshot and man:
        return {"modo": "snapshot", **snapshot.manifiesto_publico(man)}
    from .snapshot import LINAJE, ORIGEN
    return {"modo": "demo" if settings.demo else "directo", "linaje": LINAJE[:3] + LINAJE[6:], "tablas": {k: {"origen": v} for k, v in ORIGEN.items()},
            "calidad": _CACHE.get("calidad"), "uso_de_ia": "Los datos no se usan para entrenar modelos. La IA opcional solo traduce preguntas a planes."}


def resumen_datos() -> dict:
    """Cobertura de los datos cargados (para que el asistente conteste hasta cuando hay datos)."""
    dim, hoy, _ = _snapshot()
    f = dim["Creation_Date"]
    return {"desde": f.min(), "hasta": f.max(), "pedidos": int(len(dim)), "hoy": hoy, "ultimo_pedido": _CACHE["ultimo_pedido"],
            "consulta": _CACHE["consulta"], "demo": settings.demo}


def lineas_todas():
    """(dim, hoy, lineas normalizadas, info, version) para el asistente."""
    dim, hoy, _ = _snapshot()
    df, info = lineas.todas(_CACHE["version"], dim)
    return dim, hoy, df, info


_ULTIMA: dict = {}                       # pestaña del navegador -> N° de su ultima consulta
_ULTIMA_LOCK = threading.Lock()
_ARMADO = threading.Lock()               # una consulta del tablero a la vez: las viejas ceden el turno a la ultima
_RES: dict = {}                          # resultados recientes (volver a un filtro ya visto es instantaneo)


def obtener(filtros: dict | None = None, pestana: str = "", n: int | None = None) -> dict:
    """Tablero con esos filtros. Si la misma pestaña ya pidio otra cosa despues (el usuario siguio cambiando filtros),
    esta consulta se descarta sin calcular: asi una fila de cambios rapidos no hace esperar a la ultima."""
    filtros = dict(filtros or {})
    if pestana and isinstance(n, int):
        with _ULTIMA_LOCK:
            _ULTIMA[pestana] = max(_ULTIMA.get(pestana, 0), n)
            if len(_ULTIMA) > 500:
                _ULTIMA.clear()
                _ULTIMA[pestana] = n
    with _ARMADO:
        if pestana and isinstance(n, int) and _ULTIMA.get(pestana, 0) > n:
            return {"obsoleto": True}
        _snapshot()
        llave = (_CACHE["version"], int(time.time() // 30), repr(sorted(filtros.items(), key=lambda kv: kv[0])))
        if llave in _RES:
            return _RES[llave]
        res = construir(filtros)
        if len(_RES) > 48:
            _RES.clear()
        _RES[llave] = res
        return res


def diagnostico() -> dict:
    """Tiempos de la ultima carga (abrir /api/diagnostico en el navegador)."""
    return {"ultima_carga": {"pasos": _PROG["pasos"], "consultas_total_seg": _PROG["total"],
                             "modelo_seg": _PROG["modelo"]},
            "datos_de_las": _CACHE["consulta"], "pedidos_en_memoria": None if _CACHE["dim"] is None else int(len(_CACHE["dim"])),
            "deteccion_rapida": {"error": _MON["error"], "revisado_hace_seg": int(time.time() - _MON["ultima_ok"]) if _MON["ultima_ok"] else None},
            "recargas_completas": _MON["cargas"], "stock": estado_stock(),
            "pedido_cliente": {"columna": settings.col_pedido_cliente or queries._PCLI["col"],
                               "columnas_orders": queries._PCLI["columnas"][:80]}}
