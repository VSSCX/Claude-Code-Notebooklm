"""Pedidos Fulfillment en SAP: pedido de traslado (ME21N) -> entrega (VL10B) -> interlocutor (VL02N) -> grupo (VL06).

Port del script de SAP que se grabó para el módulo (Script_DTC.vbs) y de las macros del Excel «Generación PT». Lo que cambia respecto
del Excel es que NADA depende de una posición fija: las columnas de las tablas de SAP (posiciones del pedido, interlocutores) se
buscan por el nombre técnico de su campo (EMATN, MENGE...), así que un layout distinto de ME21N, o una columna que cambió de lugar,
no tira el proceso. Los datos de entrada se leen por encabezado (ver fulfillment.py).

Todo acepta `ensayo=True`: se recorren las mismas pantallas, se escriben los mismos campos y se sale SIN grabar. Un ensayo del
pedido sirve para ver en pantalla que quedó bien antes de crearlo de verdad.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..fulfillment import LineaFF, PedidoFF
from .sap import (
    _esperar,
    _mensaje_sap,
    _mover,
    _por_id,
    _presionar,
    _salir_de_aviso,
    anotar,
    conectar,
    desde_el_inicio,
    incidencias,
    limpiar_incidencias,
)
from .sap_crear import _aceptar_popups, _error_sap, crear_grupo

# --- ME21N ---
# La pantalla cambia de «número» según tenga la cabecera abierta (0013) o cerrada (0016): los mismos campos aparecen en una u otra.
ME_CAB = "wnd[0]/usr/subSUB0:SAPLMEGUI:0013/subSUB0:SAPLMEGUI:0030/subSUB1:SAPLMEGUI:1105"
ME_CAB_CERRADA = "wnd[0]/usr/subSUB0:SAPLMEGUI:0016/subSUB0:SAPLMEGUI:0030/subSUB1:SAPLMEGUI:1105"
# El botón de la cabecera es el mismo: con la cabecera cerrada la abre, y con la abierta la cierra (así la tabla de posiciones gana filas).
ME_BTN_ABRIR_CAB = "wnd[0]/usr/subSUB0:SAPLMEGUI:0016/subSUB1:SAPLMEVIEWS:1100/subSUB1:SAPLMEVIEWS:4000/btnDYN_4000-BUTTON"
ME_BTN_CERRAR_CAB = "wnd[0]/usr/subSUB0:SAPLMEGUI:0013/subSUB1:SAPLMEVIEWS:1100/subSUB1:SAPLMEVIEWS:4000/btnDYN_4000-BUTTON"
ME_ORG = ("wnd[0]/usr/subSUB0:SAPLMEGUI:0013/subSUB1:SAPLMEVIEWS:1100/subSUB2:SAPLMEVIEWS:1200/subSUB1:SAPLMEGUI:1102/"
          "tabsHEADER_DETAIL/tabpTABHDT9/ssubTABSTRIPCONTROL2SUB:SAPLMEGUI:1221")
ME_TABLA = ("wnd[0]/usr/subSUB0:SAPLMEGUI:0016/subSUB2:SAPLMEVIEWS:1100/subSUB2:SAPLMEVIEWS:1200/subSUB1:SAPLMEGUI:1211/"
            "tblSAPLMEGUITC_1211")
# campo técnico de cada dato de la línea (todos son MEPO1211-<campo>): se buscan por nombre, no por columna
CAMPOS_ME = {"sku": "EMATN", "qty": "MENGE", "lote": "CHARG", "fecha": "EEIND", "almacen_origen": "RESLO_BEZ",
             "centro": "NAME1", "almacen_destino": "LGOBE"}
OBLIGATORIOS_ME = ("sku", "qty")
FILAS_POR_DEFECTO = 12            # filas visibles de la tabla si SAP no dice cuántas son
MAX_COLUMNAS = 60

# --- VL10B ---
VL10B_MULTI_PEDIDOS = ("wnd[0]/usr/tabsTABSTRIP_ORDER_CRITERIA/tabpS0S_TAB5/"
                       "ssub%_SUBSCREEN_ORDER_CRITERIA:RVV50R10C:1030/btn%_ST_EBELN_%_APP_%-VALU_PUSH")
VL10B_PESTANA = "wnd[0]/usr/tabsTABSTRIP_ORDER_CRITERIA/tabpS0S_TAB5"
VL10B_FILA_PEDIDO = ("wnd[1]/usr/tabsTAB_STRIP/tabpSIVA/ssubSCREEN_HEADER:SAPLALDB:3010/tblSAPLALDBSINGLE/"
                     "ctxtRSCSEL_255-SLOW_I[1,{}]")
VL10B_GRILLA = "wnd[0]/usr/cntlGRID1/shellcont/shell"

# --- VL02N ---
VL02N_PESTANA = "wnd[0]/usr/tabsTAXI_TABSTRIP_HEAD/tabpT\\08"
VL02N_TABLA = (VL02N_PESTANA + "/ssubSUBSCREEN_BODY:SAPMV50A:2114/subSUBSCREEN_PARTNER_OVERVIEW:SAPLV09C:1000/"
               "tblSAPLV09CGV_TC_PARTNER_OVERVIEW")
CAMPO_FUNCION, CAMPO_INTERLOCUTOR = "GVS_TC_DATA-REC-PARVW", "GVS_TC_DATA-REC-PARTNER"
PREFIJO_ESPERADO = {"MENGE": "txt", CAMPO_FUNCION: "cmb"}      # el resto de los campos de estas tablas lleva ayuda de entrada (ctxt)

ETAPAS = ("pedido", "entrega", "interlocutor", "grupo")


@dataclass
class ResultadoFF:
    ok: bool = False
    pedido_sap: str = ""
    entrega: str = ""
    grupo: str = ""
    mensaje: str = ""
    ensayo: bool = False
    etapa: str = ""                    # la última etapa que se intentó
    pasos: list[str] = field(default_factory=list)
    incidencias: list[str] = field(default_factory=list)

    def paso(self, txt: str):
        self.pasos.append(txt)


def _cerrar(res: ResultadoFF) -> ResultadoFF:
    res.incidencias = incidencias()
    return res


def _poner(ses, ident: str, valor: str, clave: bool = False, foco: bool = True) -> bool:
    """Escribe un campo (o elige la clave de una lista). Devuelve False y deja una nota si no existe o no se pudo.

    `foco=False` (las celdas de las tablas, que son decenas por pedido) escribe solo el texto, como el script grabado: cada
    SetFocus/CaretPosition son llamadas de más a SAP."""
    o = _por_id(ses, ident)
    if o is None:
        anotar(f"No existe el campo {ident.rsplit('/', 1)[-1]}")
        return False
    try:
        if clave:
            o.Key = valor
        else:
            o.Text = valor
            if foco:
                try:
                    o.SetFocus()
                    o.CaretPosition = len(valor)
                except Exception:  # noqa: BLE001
                    pass
    except Exception as e:  # noqa: BLE001
        anotar(f"No se pudo escribir {ident.rsplit('/', 1)[-1]} = {valor}", e)
        return False
    return True


def _n_columnas(tabla) -> int:
    """Cuántas columnas hay que probar: las que dice la tabla (así un campo que falta no recorre 60 columnas) o el tope."""
    try:
        n = int(tabla.Columns.Count)
        if n > 0:
            return min(n, MAX_COLUMNAS + 1)
    except Exception:  # noqa: BLE001
        pass
    return MAX_COLUMNAS + 1


def _columnas_de(ses, tabla_id: str, campos: dict[str, str], prefijo_campo: str) -> dict[str, tuple[int, str]]:
    """Dónde quedó cada campo en el layout de este usuario: {dato: (columna, prefijo)}.

    Se busca por el NOMBRE TÉCNICO del campo en la fila 0 (ctxt si tiene ayuda de entrada, txt si es texto, cmb si es lista), nunca
    por una columna fija: da igual en qué orden tenga el analista las columnas. Se prueba primero el prefijo que le corresponde al campo
    en todas las columnas y solo si no aparece se prueban los otros."""
    n = _n_columnas(_por_id(ses, tabla_id))
    halladas: dict[str, tuple[int, str]] = {}
    for dato, campo in campos.items():
        esperado = PREFIJO_ESPERADO.get(campo, "ctxt")
        for pref in (esperado, *(p for p in ("ctxt", "txt", "cmb") if p != esperado)):
            col = next((c for c in range(n) if _por_id(ses, f"{tabla_id}/{pref}{prefijo_campo}{campo}[{c},0]") is not None), None)
            if col is not None:
                halladas[dato] = (col, pref)
                break
        else:                                  # la tabla dice tener menos columnas de las que hay (RESLO_BEZ está en la 33): se sigue hasta el tope
            col = next((c for c in range(n, MAX_COLUMNAS + 1)
                        if _por_id(ses, f"{tabla_id}/{esperado}{prefijo_campo}{campo}[{c},0]") is not None), None)
            if col is not None:
                halladas[dato] = (col, esperado)
    return halladas


def _primero(ses, *ids: str) -> str:
    """El primero de estos ids que existe en la pantalla ('' si ninguno): el mismo campo vive en un lugar u otro según el estado de ME21N."""
    return next((i for i in ids if _por_id(ses, i) is not None), "")


def _leer_celda_me(ses, dato: str, cols: dict, fila: int) -> tuple[str, list[str]]:
    """Lo que dice una celda de la tabla de posiciones, y qué ids se miraron.

    Una celda cambia de tipo según su estado: lista para escribir es «ctxt» (con ayuda de entrada) y, ya aceptada por SAP, el material
    queda solo para leer y pasa a «txt». Por eso se miran las dos formas; mirar solo la que se usó para escribir da una celda «vacía»
    aunque en pantalla se vea el producto."""
    campo, col = CAMPOS_ME[dato], cols[dato][0]
    vistos = []
    for pref in dict.fromkeys((cols[dato][1], "ctxt", "txt")):
        ident = f"{ME_TABLA}/{pref}MEPO1211-{campo}[{col},{fila}]"
        vistos.append(ident.rsplit("/", 1)[-1])
        o = _por_id(ses, ident)
        if o is not None:
            texto = str(getattr(o, "Text", "") or "").strip()
            if texto:
                return texto, vistos
    return "", vistos


def _filas_visibles(tabla) -> int:
    for atributo in ("VisibleRowCount", "visibleRowCount"):
        try:
            n = int(getattr(tabla, atributo))
            if n > 0:
                return n
        except Exception:  # noqa: BLE001
            continue
    return FILAS_POR_DEFECTO


def _texto_cmd(ses, comando: str):
    ses.findById("wnd[0]/tbar[0]/okcd").Text = comando
    ses.findById("wnd[0]").sendVKey(0)
    _esperar(ses, 8)


# ----------------------------------------------------------------------------------------------------------------------
# 1) Pedido de traslado (ME21N)
# ----------------------------------------------------------------------------------------------------------------------
def _numero_pedido(ses) -> str:
    """El número del pedido recién grabado, de la barra de estado (10 dígitos que empiezan con 4, 5 o 6)."""
    txt = _mensaje_sap(ses)
    m = re.search(r"\b([456]\d{9})\b", txt)
    return m.group(1) if m else ""


@desde_el_inicio
def crear_pedido_traslado(p: PedidoFF, ensayo: bool = False, ses=None) -> ResultadoFF:
    """Crea UN pedido de traslado con todas las líneas del pedido (ME21N)."""
    res = ResultadoFF(ensayo=ensayo, etapa="pedido")
    limpiar_incidencias()
    if not p.lineas:
        res.mensaje = "El pedido no tiene líneas."
        return _cerrar(res)
    ses = ses or conectar()
    _texto_cmd(ses, "/nME21N")
    _aceptar_popups(ses)
    res.paso("ME21N abierto")
    try:
        ses.findById("wnd[0]").maximize()                         # ventana grande: la tabla muestra más filas y se scrollea menos
    except Exception:  # noqa: BLE001
        pass
    cab = _primero(ses, ME_CAB_CERRADA + "/ctxtMEPO_TOPLINE-SUPERFIELD", ME_CAB + "/ctxtMEPO_TOPLINE-SUPERFIELD")
    if not cab:                                              # ni cerrada ni abierta: el script anterior abría la cabecera con esta tecla
        ses.findById("wnd[0]").sendVKey(26)
        _esperar(ses, 5)
        cab = _primero(ses, ME_CAB + "/ctxtMEPO_TOPLINE-SUPERFIELD", ME_CAB_CERRADA + "/ctxtMEPO_TOPLINE-SUPERFIELD")
    if not cab:
        res.mensaje = "ME21N no mostró el campo del centro suministrador. Revisa que la transacción esté abierta."
        return _cerrar(res)
    cab = cab.rsplit("/", 1)[0]
    if _por_id(ses, cab + "/cmbMEPO_TOPLINE-BSART") is not None:
        _poner(ses, cab + "/cmbMEPO_TOPLINE-BSART", p.tipo_pedido, clave=True)
    else:
        anotar(f"ME21N no mostró el tipo de pedido: se deja el que trae por defecto (se esperaba {p.tipo_pedido})")
    _poner(ses, cab + "/ctxtMEPO_TOPLINE-SUPERFIELD", p.centro_suministrador)
    if _por_id(ses, ME_BTN_ABRIR_CAB) is not None:           # cabecera cerrada: el botón la abre (y SAP procesa el centro, como un Enter)
        _presionar(ses, ME_BTN_ABRIR_CAB, 8)
    else:
        ses.findById("wnd[0]").sendVKey(0)
        _esperar(ses, 8)
    err = _error_sap(ses)
    if err:
        res.mensaje = err
        return _cerrar(res)
    for campo, valor in (("EKORG", p.org_compras), ("EKGRP", p.grupo_compras), ("BUKRS", p.sociedad)):
        _poner(ses, f"{ME_ORG}/ctxtMEPO1222-{campo}", valor)
    res.paso(f"Cabecera: {p.tipo_pedido}, centro {p.centro_suministrador}, {p.org_compras}/{p.grupo_compras}/{p.sociedad}")
    if _por_id(ses, ME_BTN_CERRAR_CAB) is not None:          # se vuelve a cerrar: sin la cabecera la tabla de posiciones muestra muchas más filas
        _presionar(ses, ME_BTN_CERRAR_CAB, 8)
    else:
        ses.findById("wnd[0]").sendVKey(29)
        _esperar(ses, 8)

    tabla = _por_id(ses, ME_TABLA)
    if tabla is None:
        res.mensaje = "ME21N no mostró la tabla de posiciones."
        return _cerrar(res)
    cols = _columnas_de(ses, ME_TABLA, CAMPOS_ME, "MEPO1211-")
    faltan = [CAMPOS_ME[d] for d in OBLIGATORIOS_ME if d not in cols]
    if faltan:
        res.mensaje = (f"En tu layout de ME21N no aparece la columna {', '.join(faltan)}. Agrégala en el layout de la tabla "
                       f"de posiciones y vuelve a intentar.")
        return _cerrar(res)
    for d, campo in CAMPOS_ME.items():
        if d not in cols and any(getattr(ln, d) for ln in p.lineas):
            anotar(f"En tu layout de ME21N no está la columna {campo} ({d}): ese dato no se escribió")
    res.paso("Columnas de la tabla: " + ", ".join(f"{CAMPOS_ME[d]}[{c}]" for d, (c, _) in cols.items()))

    visibles = _filas_visibles(tabla)
    escritas = 0
    pos = 0
    while escritas < len(p.lineas):
        tabla = _por_id(ses, ME_TABLA)
        if tabla is None:
            res.mensaje = "ME21N perdió la tabla de posiciones a mitad del ingreso."
            return _cerrar(res)
        if escritas:
            # Scrollear en ME21N es un viaje a SAP (como un Enter: trae lo que falta de las filas). Y SAP solo deja bajar hasta donde hay
            # filas, así que se baja lo más que deja y se sigue en la primera fila libre de lo que quedó en pantalla.
            pos = _mover(ses, tabla, escritas, pos)
        primera = escritas - pos                                     # fila de la pantalla donde va la siguiente línea
        if not 0 <= primera < visibles:
            res.mensaje = (f"SAP no dejó avanzar la tabla de posiciones (siguiente línea: {escritas + 1}; la tabla quedó en la fila "
                           f"{pos + 1}). Se detuvo sin grabar nada.")
            return _cerrar(res)
        lote = p.lineas[escritas:escritas + (visibles - primera)]
        for k, ln in enumerate(lote):
            fila = primera + k
            for dato, (col, pref) in cols.items():
                valor = _valor_linea(ln, dato)
                if not valor:
                    continue
                if not _poner(ses, f"{ME_TABLA}/{pref}MEPO1211-{CAMPOS_ME[dato]}[{col},{fila}]", valor, foco=False) \
                        and dato in OBLIGATORIOS_ME:
                    res.mensaje = (f"No se pudo escribir {CAMPOS_ME[dato]} de la línea {escritas + k + 1} (SKU {ln.sku}). "
                                   f"Se detuvo sin grabar nada.")
                    return _cerrar(res)
        ses.findById("wnd[0]").sendVKey(0)
        _esperar(ses, 8)
        err = _error_sap(ses)
        if err:
            res.mensaje = f"SAP rechazó las líneas {escritas + 1} a {escritas + len(lote)}: {err}"
            return _cerrar(res)
        # Antes de seguir (y mucho antes de grabar) se lee lo que quedó: un pedido grabado con líneas en blanco no se puede deshacer.
        # El SKU manda; si esa celda no se deja leer, vale la cantidad de la misma fila (que no se escribe en cualquier lado).
        for k, ln in enumerate(lote):
            sku_leido, vistos = _leer_celda_me(ses, "sku", cols, primera + k)
            if sku_leido.lstrip("0") == str(ln.sku).strip().lstrip("0"):
                continue
            qty_leida, _ = _leer_celda_me(ses, "qty", cols, primera + k)
            if not sku_leido and qty_leida and _numero_sap(qty_leida) == float(ln.qty):
                anotar(f"La línea {escritas + k + 1}: la celda del SKU no se pudo leer ({', '.join(vistos)}); se dio por buena porque la cantidad quedó bien")
                continue
            res.mensaje = (f"La línea {escritas + k + 1} no quedó escrita en ME21N: se esperaba el SKU {ln.sku} y se leyó «{sku_leido}» "
                           f"(cantidad leída «{qty_leida}»; se miró {', '.join(vistos)}, fila {primera + k}). Se detuvo sin grabar nada.")
            return _cerrar(res)
        escritas += len(lote)
        _aceptar_popups(ses)
    res.paso(f"Líneas escritas: {escritas}")

    if ensayo:
        _presionar(ses, "wnd[0]/tbar[0]/btn[3]", 5)
        for _ in range(3):
            if _por_id(ses, "wnd[1]") is None:
                break
            _salir_de_aviso(ses)
            _esperar(ses, 3)
        res.ok = True
        res.mensaje = (f"Ensayo listo: el pedido de traslado con {escritas} líneas quedó cargado en ME21N y se salió sin grabar.")
        res.paso("Salida sin guardar")
        return _cerrar(res)

    ses.findById("wnd[0]").sendVKey(11)                       # grabar
    _esperar(ses, 15)
    _aceptar_popups(ses)
    err = _error_sap(ses)
    if err:
        res.mensaje = err
        return _cerrar(res)
    res.pedido_sap = _numero_pedido(ses)
    if not res.pedido_sap:
        res.mensaje = f"SAP no devolvió el número del pedido. Dice: {_mensaje_sap(ses)}"
        return _cerrar(res)
    res.ok = True
    res.mensaje = f"Pedido de traslado {res.pedido_sap} creado con {escritas} líneas."
    res.paso(f"Grabado: {res.pedido_sap}")
    return _cerrar(res)


def _numero_sap(txt: str) -> float:
    """«1.234,5» -> 1234.5 (lo que muestra SAP en una cantidad)."""
    t = str(txt).strip().replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return float("nan")


def _valor_linea(ln: LineaFF, dato: str) -> str:
    if dato == "qty":
        q = float(ln.qty)
        return str(int(q)) if q.is_integer() else str(q).replace(".", ",")
    return str(getattr(ln, dato) or "")


# ----------------------------------------------------------------------------------------------------------------------
# 2) Entrega del pedido (VL10B)
# ----------------------------------------------------------------------------------------------------------------------
def _entregas_de_la_grilla(ses, pedido: str) -> list[str]:
    """Los números de entrega que muestra la lista (columna VBELN), sin repetir y sin el propio pedido."""
    grilla = _por_id(ses, VL10B_GRILLA)
    if grilla is None:
        return []
    try:
        n = int(grilla.RowCount)
    except Exception:  # noqa: BLE001
        return []
    vistos: list[str] = []
    for i in range(n):
        try:
            v = str(grilla.GetCellValue(i, "VBELN")).strip()
        except Exception:  # noqa: BLE001
            continue
        if re.fullmatch(r"\d{10}", v) and v != pedido and v not in vistos:
            vistos.append(v)
    return vistos


@desde_el_inicio
def crear_entrega_de_pedido(pedido_sap: str, ensayo: bool = False, ses=None) -> ResultadoFF:
    """Crea la entrega del pedido de traslado en VL10B y devuelve su número."""
    res = ResultadoFF(ensayo=ensayo, etapa="entrega", pedido_sap=str(pedido_sap or "").strip())
    limpiar_incidencias()
    if not res.pedido_sap:
        res.mensaje = "Falta el número del pedido de traslado."
        return _cerrar(res)
    ses = ses or conectar()
    _texto_cmd(ses, "/nVL10B")
    _aceptar_popups(ses)
    for campo in ("wnd[0]/usr/ctxtST_LEDAT-LOW", "wnd[0]/usr/ctxtST_LEDAT-HIGH"):        # sin filtro de fecha
        o = _por_id(ses, campo)
        if o is not None:
            o.Text = ""
    pest = _por_id(ses, VL10B_PESTANA)
    if pest is not None:
        try:
            pest.Select()
        except Exception as e:  # noqa: BLE001
            anotar("No se pudo abrir la pestaña de documentos de compras de VL10B", e)
    _esperar(ses, 3)
    if _por_id(ses, VL10B_MULTI_PEDIDOS) is None:
        res.mensaje = "VL10B no mostró la selección de pedidos de compra."
        return _cerrar(res)
    res.paso("VL10B abierto")
    _presionar(ses, VL10B_MULTI_PEDIDOS, 8)
    _presionar(ses, "wnd[1]/tbar[0]/btn[16]", 5, opcional=True)               # borra lo que haya quedado de antes
    if not _poner(ses, VL10B_FILA_PEDIDO.format(0), res.pedido_sap):
        res.mensaje = "VL10B no abrió la ventana para ingresar el pedido."
        return _cerrar(res)
    _presionar(ses, "wnd[1]/tbar[0]/btn[8]", 5)
    _presionar(ses, "wnd[0]/tbar[1]/btn[8]", 60)                              # ejecutar la lista
    err = _error_sap(ses)
    if err:
        res.mensaje = err
        return _cerrar(res)
    grilla = _por_id(ses, VL10B_GRILLA)
    if grilla is None:
        res.mensaje = (f"VL10B no mostró la lista del pedido {res.pedido_sap}: puede no estar liberado o ya tener entrega. "
                       f"SAP dice: {_mensaje_sap(ses)}")
        return _cerrar(res)
    try:
        n = int(grilla.RowCount)
    except Exception:  # noqa: BLE001
        n = 0
    if n <= 0:
        res.mensaje = f"VL10B no encontró líneas por entregar del pedido {res.pedido_sap}."
        return _cerrar(res)
    res.paso(f"Lista de VL10B: {n} fila(s)")
    try:
        grilla.SelectedRows = f"0-{n - 1}" if n > 1 else "0"
    except Exception as e:  # noqa: BLE001
        anotar("No se pudieron seleccionar las filas de la lista de VL10B", e)
    if ensayo:
        res.ok = True
        res.mensaje = f"Ensayo listo: VL10B listó {n} fila(s) del pedido {res.pedido_sap} y se salió sin crear la entrega."
        return _cerrar(res)
    _presionar(ses, "wnd[0]/tbar[1]/btn[19]", 60)                              # crear la entrega
    _presionar(ses, "wnd[1]/usr/btnBUTTON_2", 10, opcional=True)
    _aceptar_popups(ses)
    err = _error_sap(ses)
    if err:
        res.mensaje = err
        return _cerrar(res)
    entregas = _entregas_de_la_grilla(ses, res.pedido_sap)
    if not entregas:                                                           # la barra de estado también la dice
        m = re.search(r"\b(8\d{9})\b", _mensaje_sap(ses))
        entregas = [m.group(1)] if m else []
    if not entregas:
        res.mensaje = f"SAP no devolvió el número de la entrega. Dice: {_mensaje_sap(ses)}"
        return _cerrar(res)
    res.entrega = entregas[0]
    if len(entregas) > 1:
        anotar(f"VL10B creó {len(entregas)} entregas ({', '.join(entregas)}); se sigue con la primera")
    res.ok = True
    res.mensaje = f"Entrega {res.entrega} creada del pedido {res.pedido_sap}."
    res.paso(f"Entrega: {res.entrega}")
    return _cerrar(res)


# ----------------------------------------------------------------------------------------------------------------------
# 3) Interlocutor de la entrega (VL02N)
# ----------------------------------------------------------------------------------------------------------------------
def _clave_funcion(o) -> str:
    """La función de interlocutor de una fila (AG, SP...): lo que dice la lista, por clave o por texto."""
    for atributo in ("Key", "Text"):
        try:
            v = str(getattr(o, atributo)).strip()
        except Exception:  # noqa: BLE001
            continue
        if v:
            return v.split()[0].upper() if atributo == "Text" else v.upper()
    return ""


@desde_el_inicio
def asignar_interlocutor(entrega: str, funcion: str, codigo: str, ensayo: bool = False, ses=None) -> ResultadoFF:
    """Deja el interlocutor `codigo` en la función `funcion` (AG, SP...) de la entrega, en VL02N."""
    res = ResultadoFF(ensayo=ensayo, etapa="interlocutor", entrega=str(entrega or "").strip())
    limpiar_incidencias()
    funcion, codigo = str(funcion or "").strip().upper(), str(codigo or "").strip()
    if not res.entrega or not funcion or not codigo:
        res.mensaje = "Faltan la entrega, la función o el código del interlocutor."
        return _cerrar(res)
    ses = ses or conectar()
    _texto_cmd(ses, "/nVL02N")
    _aceptar_popups(ses)
    if not _poner(ses, "wnd[0]/usr/ctxtLIKP-VBELN", res.entrega):
        res.mensaje = "VL02N no mostró el campo de entrega."
        return _cerrar(res)
    ses.findById("wnd[0]").sendVKey(0)
    _esperar(ses, 8)
    _presionar(ses, "wnd[0]/tbar[1]/btn[8]", 8)                                # cabecera
    err = _error_sap(ses)
    if err:
        res.mensaje = err
        return _cerrar(res)
    pest = _por_id(ses, VL02N_PESTANA)
    if pest is not None:
        try:
            pest.Select()
        except Exception as e:  # noqa: BLE001
            anotar("No se pudo abrir la pestaña de interlocutores", e)
    _esperar(ses, 5)
    tabla = _por_id(ses, VL02N_TABLA)
    if tabla is None:
        res.mensaje = f"VL02N no mostró los interlocutores de la entrega {res.entrega}."
        return _cerrar(res)
    cols = _columnas_de(ses, VL02N_TABLA, {"funcion": CAMPO_FUNCION, "codigo": CAMPO_INTERLOCUTOR}, "")
    if "funcion" not in cols or "codigo" not in cols:
        res.mensaje = "No encontré las columnas de función e interlocutor en la tabla de VL02N."
        return _cerrar(res)
    (cf, pf), (cc, pc) = cols["funcion"], cols["codigo"]
    fila_ok, fila_vacia = None, None
    for fila in range(_filas_visibles(tabla)):
        o = _por_id(ses, f"{VL02N_TABLA}/{pf}{CAMPO_FUNCION}[{cf},{fila}]")
        if o is None:
            break
        actual = _clave_funcion(o)
        if actual == funcion:
            fila_ok = fila
            break
        if not actual and fila_vacia is None:
            fila_vacia = fila
    fila = fila_ok if fila_ok is not None else fila_vacia
    if fila is None:
        res.mensaje = f"No encontré la función {funcion} ni una fila libre en los interlocutores de la entrega."
        return _cerrar(res)
    if fila_ok is None and not _poner(ses, f"{VL02N_TABLA}/{pf}{CAMPO_FUNCION}[{cf},{fila}]", funcion, clave=(pf == "cmb")):
        res.mensaje = f"No se pudo escribir la función {funcion} en la fila libre."
        return _cerrar(res)
    if not _poner(ses, f"{VL02N_TABLA}/{pc}{CAMPO_INTERLOCUTOR}[{cc},{fila}]", codigo):
        res.mensaje = "No se pudo escribir el código del interlocutor."
        return _cerrar(res)
    res.paso(f"{funcion} = {codigo} (fila {fila + 1})")
    ses.findById("wnd[0]").sendVKey(0)
    _esperar(ses, 8)
    err = _error_sap(ses)
    if err:
        res.mensaje = err
        return _cerrar(res)
    if ensayo:
        _presionar(ses, "wnd[0]/tbar[0]/btn[3]", 5)
        for _ in range(3):
            if _por_id(ses, "wnd[1]") is None:
                break
            _salir_de_aviso(ses)
            _esperar(ses, 3)
        res.ok = True
        res.mensaje = f"Ensayo listo: {funcion} = {codigo} quedó escrito en la entrega {res.entrega} y se salió sin grabar."
        return _cerrar(res)
    ses.findById("wnd[0]").sendVKey(11)
    _esperar(ses, 10)
    _aceptar_popups(ses)
    err = _error_sap(ses)
    if err:
        res.mensaje = err
        return _cerrar(res)
    res.ok = True
    res.mensaje = f"Entrega {res.entrega}: {funcion} = {codigo} grabado."
    res.paso("Grabado")
    return _cerrar(res)


# ----------------------------------------------------------------------------------------------------------------------
# Todo el proceso
# ----------------------------------------------------------------------------------------------------------------------
def procesar(p: PedidoFF, ensayo: bool = True, desde: str = "pedido", pedido_sap: str = "", entrega: str = "",
             ses=None, avance=None, al_avanzar=None) -> ResultadoFF:
    """Corre las etapas en orden y se detiene en la primera que falle.

    `desde` permite retomar (pedido, entrega, interlocutor, grupo) con los números que ya existen en SAP: así, si algo falla a la
    mitad, no se crea otro pedido. En ensayo solo se prueba la etapa pedido (sin grabar no hay números para seguir); para ensayar
    una etapa posterior se indica `desde` con un pedido o una entrega reales.

    `al_avanzar(total)` se llama apenas termina bien cada etapa: quien registra el historial guarda ahí el número que SAP acaba de dar,
    para que no se pierda si la etapa siguiente falla o se corta."""
    if desde not in ETAPAS:
        raise ValueError(f"Etapa desconocida: {desde}. Debe ser una de: {', '.join(ETAPAS)}.")
    avisa = avance or (lambda _t: None)
    total = ResultadoFF(ensayo=ensayo, pedido_sap=str(pedido_sap or "").strip(), entrega=str(entrega or "").strip())
    ses = ses or conectar()
    etapas = list(ETAPAS[ETAPAS.index(desde):])
    for etapa in etapas:
        avisa(f"{'Ensayo de ' if ensayo else ''}{etapa}")
        if etapa == "pedido":
            r = crear_pedido_traslado(p, ensayo=ensayo, ses=ses)
            total.pedido_sap = r.pedido_sap or total.pedido_sap
        elif etapa == "entrega":
            if not total.pedido_sap:
                r = ResultadoFF(etapa=etapa, mensaje="Falta el número del pedido de traslado para crear la entrega.")
            else:
                r = crear_entrega_de_pedido(total.pedido_sap, ensayo=ensayo, ses=ses)
                total.entrega = r.entrega or total.entrega
        elif etapa == "interlocutor":
            if not total.entrega:
                r = ResultadoFF(etapa=etapa, mensaje="Falta el número de la entrega para cambiar el interlocutor.")
            elif not p.interlocutor_codigo:
                r = ResultadoFF(ok=True, etapa=etapa, mensaje="Sin interlocutor en la plantilla: se deja el que trae la entrega.")
            else:
                r = asignar_interlocutor(total.entrega, p.interlocutor_funcion, p.interlocutor_codigo, ensayo=ensayo, ses=ses)
        else:
            if not total.entrega:
                r = ResultadoFF(etapa=etapa, mensaje="Falta el número de la entrega para crear el grupo.")
            else:
                g = crear_grupo([total.entrega], referencia=p.descripcion, ensayo=ensayo, ses=ses, cliente="", camion="1")
                r = ResultadoFF(ok=g.ok, etapa=etapa, grupo=g.grupo, mensaje=g.mensaje, pasos=g.pasos, incidencias=g.incidencias)
                total.grupo = g.grupo or total.grupo
        total.etapa = etapa
        total.pasos += [f"[{etapa}] {x}" for x in r.pasos]
        total.incidencias += [f"[{etapa}] {x}" for x in r.incidencias]
        total.mensaje = r.mensaje
        if not r.ok:
            total.ok = False
            return total
        if al_avanzar is not None and not ensayo:
            al_avanzar(total)
        if ensayo and etapa in ("pedido", "entrega") and etapa != etapas[-1]:
            total.ok = True                                             # sin grabar no hay número para seguir
            total.mensaje += (" Las etapas siguientes se ensayan con un número real: usa «desde» con el pedido o la entrega que ya existe."
                              if etapa == "pedido" else " Las etapas siguientes necesitan la entrega real: usa «desde» con ese número.")
            return total
    total.ok = True
    total.mensaje = ("Ensayo completo: no se grabó nada." if ensayo else
                     f"Listo: pedido {total.pedido_sap}, entrega {total.entrega}" + (f", grupo {total.grupo}." if total.grupo else "."))
    return total
