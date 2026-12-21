"""Pedidos Fulfillment: la plantilla (sin celdas fijas) y los datos del pedido de traslado.

El Excel de siempre dependía de que cada dato estuviera en una celda exacta (C6, G2, H8...): con cambiar una columna de lugar
se caía. Aquí cada dato se busca por el NOMBRE de su encabezado, esté donde esté:

- Los datos del pedido (tipo, centro, organización de compras, interlocutor, descripción del grupo...) son pares «nombre / valor»:
  el valor es la celda de la derecha o, si está vacía, la de abajo.
- Las líneas son una tabla cuya fila de encabezados se ubica sola (la fila que trae «SKU» y la cantidad); las columnas pueden
  venir en cualquier orden y con otros nombres parecidos, y las que sobran se ignoran.
"""
from __future__ import annotations

import io
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from .cargas import norm_col

# --- datos del pedido (cabecera): nombre normalizado -> campo ---
ALIAS_CABECERA = {
    "tipo_pedido": ["tipo pedido", "tipo de pedido", "clase de pedido", "clase pedido", "tipo documento"],
    "centro_suministrador": ["centro suministrador", "centro origen", "centro de origen", "centro emision", "centro de emision",
                             "centro que despacha", "centro proveedor"],
    "org_compras": ["org compras", "organizacion de compras", "organizacion compras", "org de compras"],
    "grupo_compras": ["grupo compras", "grupo de compras", "gr compras"],
    "sociedad": ["sociedad", "empresa"],
    "centro_destino": ["centro destino", "centro de destino", "centro receptor", "centro que recibe", "ce destino"],
    "almacen_origen": ["almacen origen", "almacen de origen", "almacen suministrador", "alm origen"],
    "almacen_destino": ["almacen destino", "almacen de destino", "alm destino", "almacen receptor"],
    "interlocutor_funcion": ["funcion interlocutor", "funcion de interlocutor", "interlocutor funcion", "info1", "funcion"],
    "interlocutor_codigo": ["interlocutor", "codigo interlocutor", "cod interlocutor", "interlocutor codigo", "info2", "codigo de interlocutor"],
    "descripcion": ["descripcion", "descripcion grupo", "descripcion del grupo", "referencia grupo", "referencia del grupo", "texto grupo",
                    "texto del grupo", "referencia"],
    "almacen_grupo": ["almacen grupo", "almacen del grupo", "almacen de picking", "n almacen", "almacen picking"],
    "pedido_sap": ["pedido sap", "n pedido sap", "numero de pedido sap", "pedido de traslado"],
    "entrega": ["entrega sap", "n entrega", "numero de entrega"],
}
# --- columnas de la tabla de líneas ---
ALIAS_LINEA = {
    "sku": ["sku", "material", "codigo sap", "cod sap", "cdigo sap", "codigo", "cod material", "codigo material"],
    "qty": ["qty", "cantidad", "unidades", "cant", "un", "cantidad pedida"],
    "lote": ["lote", "batch"],
    "fecha": ["fecha", "fecha entrega", "fecha de entrega", "fecha pedido"],
    "almacen_origen": ["almacen origen", "almacen de origen", "origen", "alm origen", "almacen suministrador"],
    "centro": ["centro", "ce", "centro destino", "centro de destino"],
    "almacen_destino": ["almacen destino", "almacen de destino", "destino", "alm destino"],
}
DEFECTOS = {"tipo_pedido": "ZUB", "org_compras": "CCT1", "grupo_compras": "TAE", "sociedad": "TC04",
            "interlocutor_funcion": "AG", "almacen_grupo": "CD3"}
ETIQUETAS = [   # (campo, nombre en la plantilla, ejemplo, ayuda)
    ("tipo_pedido", "Tipo pedido", "ZUB", "Clase del pedido de traslado (ZUB)."),
    ("centro_suministrador", "Centro suministrador", "CE02", "Centro que despacha."),
    ("org_compras", "Org. compras", "CCT1", ""),
    ("grupo_compras", "Grupo compras", "TAE", ""),
    ("sociedad", "Sociedad", "TC04", ""),
    ("centro_destino", "Centro destino", "CE02", "Se usa en las líneas que no traen su propio centro."),
    ("almacen_origen", "Almacén origen", "EC01", "Se usa en las líneas que no traen su propio almacén de origen."),
    ("almacen_destino", "Almacén destino", "MKPA", "Se usa en las líneas que no traen su propio almacén de destino."),
    ("interlocutor_funcion", "Función interlocutor", "AG", "Función que se cambia en la entrega (AG, SP...)."),
    ("interlocutor_codigo", "Interlocutor", "PTC02", "Código del interlocutor que queda en la entrega."),
    ("descripcion", "Descripción grupo", "PFULL MKP00004633 23.12 14:30", "Texto (referencia) del grupo de transporte."),
    ("almacen_grupo", "Almacén grupo", "CD3", "Número de almacén del grupo de transporte."),
]
ENCABEZADO_LINEAS = ["SKU", "Cantidad", "Lote", "Fecha", "Almacén origen", "Centro", "Almacén destino"]
REQUERIDOS = ("tipo_pedido", "centro_suministrador", "org_compras", "grupo_compras", "sociedad")


@dataclass
class LineaFF:
    sku: str
    qty: float
    lote: str = ""
    fecha: str = ""               # dd.mm.aaaa
    almacen_origen: str = ""
    centro: str = ""
    almacen_destino: str = ""


@dataclass
class PedidoFF:
    tipo_pedido: str = "ZUB"
    centro_suministrador: str = ""
    org_compras: str = "CCT1"
    grupo_compras: str = "TAE"
    sociedad: str = "TC04"
    interlocutor_funcion: str = "AG"
    interlocutor_codigo: str = ""
    descripcion: str = ""
    almacen_grupo: str = "CD3"
    lineas: list[LineaFF] = field(default_factory=list)

    def a_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def de_dict(d: dict) -> PedidoFF:
        d = dict(d or {})
        lineas = [LineaFF(**{k: v for k, v in x.items() if k in LineaFF.__dataclass_fields__}) for x in (d.pop("lineas", None) or [])]
        base = {k: v for k, v in d.items() if k in PedidoFF.__dataclass_fields__}
        return PedidoFF(**base, lineas=lineas)


@dataclass
class LecturaFF:
    pedido: PedidoFF
    errores: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    hoja: str = ""
    columnas: dict = field(default_factory=dict)           # campo -> nombre de la columna leída
    cabecera: dict = field(default_factory=dict)           # campo -> valor leído
    pedido_sap: str = ""
    entrega: str = ""

    def resumen(self) -> dict:
        p = self.pedido
        return {"hoja": self.hoja, "columnas": self.columnas, "cabecera": self.cabecera,
                "lineas": len(p.lineas), "unidades": sum(x.qty for x in p.lineas), "avisos": self.avisos}


def _texto(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.strftime("%d.%m.%Y")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _numero(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v or "").strip().replace(" ", "")
    if not t:
        return None
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", t) or re.search(r",\d{1,3}$", t):
        t = t.replace(".", "").replace(",", ".")                 # 1.500 y 1.234,5 son formato chileno
    else:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _fecha(v) -> str:
    if isinstance(v, (datetime, date)):
        return v.strftime("%d.%m.%Y")
    t = _texto(v)
    m = re.match(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{4})$", t)
    if m:
        return f"{int(m.group(1)):02d}.{int(m.group(2)):02d}.{m.group(3)}"
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", t)
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}" if m else t


def _alias_inverso(tabla: dict) -> dict[str, str]:
    return {a: campo for campo, lst in tabla.items() for a in lst}


def _hojas(contenido: bytes, nombre: str):
    """[(nombre de la hoja, filas)] con los valores (no las fórmulas) de cada hoja visible."""
    if nombre.lower().endswith(".csv"):
        import csv
        txt = contenido.decode("utf-8-sig", errors="replace")
        sep = ";" if txt.count(";") >= txt.count(",") else ","
        return [("csv", [list(r) for r in csv.reader(io.StringIO(txt), delimiter=sep)])]
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(contenido), data_only=True, read_only=True)
    return [(ws.title, [list(r) for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets if ws.sheet_state == "visible"]


def _fila_encabezados(filas: list[list]) -> tuple[int, dict[int, str]] | None:
    """La fila de la tabla de líneas: la primera que trae una columna de SKU y una de cantidad."""
    inv = _alias_inverso(ALIAS_LINEA)
    for i, fila in enumerate(filas):
        cols: dict[int, str] = {}
        usados: set[str] = set()
        for j, c in enumerate(fila):
            campo = inv.get(norm_col(c))
            if campo and campo not in usados:
                cols[j] = campo
                usados.add(campo)
        if "sku" in usados and "qty" in usados:
            return i, cols
    return None


def _cabecera(filas: list[list], hasta: int) -> dict[str, str]:
    """Pares «nombre / valor» de las filas de arriba de la tabla (valor a la derecha o, si no hay, debajo)."""
    inv = _alias_inverso(ALIAS_CABECERA)
    etiquetas = set(inv) | set(_alias_inverso(ALIAS_LINEA))
    hallados: dict[str, str] = {}
    for i in range(min(hasta, len(filas))):
        for j, c in enumerate(filas[i]):
            campo = inv.get(norm_col(c))
            if not campo or campo in hallados:
                continue
            candidatos = []
            if j + 1 < len(filas[i]):
                candidatos.append(filas[i][j + 1])
            if i + 1 < len(filas) and j < len(filas[i + 1]):
                candidatos.append(filas[i + 1][j])
            for v in candidatos:
                t = _texto(v)
                if t and norm_col(t) not in etiquetas:        # una etiqueta vecina no es el valor
                    hallados[campo] = t
                    break
    return hallados


def leer_plantilla(contenido: bytes, nombre: str = "plantilla.xlsx") -> LecturaFF:
    """Lee el pedido desde la plantilla (o desde el Excel de siempre). Nunca lanza por el formato: lo que no cuadra va a `errores`."""
    lec = LecturaFF(pedido=PedidoFF())
    try:
        hojas = _hojas(contenido, nombre)
    except Exception as e:  # noqa: BLE001
        lec.errores.append(f"No se pudo abrir el archivo: {str(e)[:120]}")
        return lec
    elegida = None
    for titulo, filas in hojas:
        enc = _fila_encabezados(filas)
        if enc:
            elegida = (titulo, filas, enc)
            break
    if elegida is None:
        lec.errores.append("No encontré la tabla de líneas: tiene que haber una fila de encabezados con «SKU» y «Cantidad» (o «Qty»).")
        return lec
    titulo, filas, (fila_enc, cols) = elegida
    lec.hoja = titulo
    lec.columnas = {campo: _texto(filas[fila_enc][j]) for j, campo in cols.items()}

    # La cabecera puede estar en la misma hoja (arriba de la tabla) o en otra hoja de la plantilla.
    cab = _cabecera(filas, fila_enc)
    for t2, f2 in hojas:
        if t2 == titulo:
            continue
        for k, v in _cabecera(f2, len(f2)).items():
            cab.setdefault(k, v)
    # La plantilla trae también «bloques» al lado de la tabla; si algo quedó debajo de la tabla no se confunde con líneas.
    p = lec.pedido
    for campo, valor in cab.items():
        if campo in ("pedido_sap", "entrega"):
            setattr(lec, campo, valor)
        elif campo in PedidoFF.__dataclass_fields__:
            setattr(p, campo, valor.upper() if campo != "descripcion" else valor)
    lec.cabecera = dict(cab)

    for i in range(fila_enc + 1, len(filas)):
        fila = filas[i]
        vals = {campo: (fila[j] if j < len(fila) else None) for j, campo in cols.items()}
        sku = _texto(vals.get("sku"))
        if not sku:
            continue
        qty = _numero(vals.get("qty"))
        if qty is None or qty <= 0:
            if _texto(vals.get("qty")) not in ("", "0"):
                lec.errores.append(f"Fila {i + 1}: «{_texto(vals.get('qty'))}» no es una cantidad.")
            continue
        sku = re.sub(r"\.0$", "", sku)
        ln = LineaFF(sku=sku, qty=qty, lote=_texto(vals.get("lote")), fecha=_fecha(vals.get("fecha")),
                     almacen_origen=_texto(vals.get("almacen_origen")).upper(), centro=_texto(vals.get("centro")).upper(),
                     almacen_destino=_texto(vals.get("almacen_destino")).upper())
        if not ln.centro and cab.get("centro_destino"):
            ln.centro = cab["centro_destino"].upper()
        if not ln.almacen_origen and cab.get("almacen_origen"):
            ln.almacen_origen = cab["almacen_origen"].upper()
        if not ln.almacen_destino and cab.get("almacen_destino"):
            ln.almacen_destino = cab["almacen_destino"].upper()
        p.lineas.append(ln)
    # Las líneas del mismo SKU, lote, fecha y destinos se juntan: SAP las ve como una sola posición
    unidas: dict[tuple, LineaFF] = {}
    for ln in p.lineas:
        k = (ln.sku, ln.lote, ln.fecha, ln.almacen_origen, ln.centro, ln.almacen_destino)
        if k in unidas:
            unidas[k].qty += ln.qty
            lec.avisos.append(f"El SKU {ln.sku} venía repetido: se sumaron las cantidades.")
        else:
            unidas[k] = ln
    p.lineas = list(unidas.values())
    lec.avisos = list(dict.fromkeys(lec.avisos))
    errores = validar(p)
    lec.errores += [e for e in errores if e not in lec.errores]
    return lec


def validar(p: PedidoFF) -> list[str]:
    """Lo mínimo para que SAP acepte el pedido: sin esto el script se detendría a la mitad."""
    errores = []
    nombres = {"tipo_pedido": "Tipo pedido", "centro_suministrador": "Centro suministrador", "org_compras": "Org. compras",
               "grupo_compras": "Grupo compras", "sociedad": "Sociedad"}
    for campo in REQUERIDOS:
        if not str(getattr(p, campo) or "").strip():
            errores.append(f"Falta «{nombres[campo]}» en la plantilla.")
    if not p.lineas:
        errores.append("El pedido no tiene líneas con SKU y cantidad.")
    for i, ln in enumerate(p.lineas, 1):
        for campo, nombre in (("centro", "Centro"), ("almacen_destino", "Almacén destino")):
            if not getattr(ln, campo):
                errores.append(f"La línea {i} (SKU {ln.sku}) no tiene «{nombre}» (ni línea ni valor general en la plantilla).")
                break
    return errores[:20]


def plantilla_excel() -> bytes:
    """La plantilla de la plataforma: hoja «Pedido» (datos) y hoja «Líneas» (tabla)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Pedido"
    ws.append(["Dato", "Valor", "Qué es"])
    for _campo, nombre, ejemplo, ayuda in ETIQUETAS:
        ws.append([nombre, ejemplo, ayuda])
    ln = wb.create_sheet("Líneas")
    ln.append(ENCABEZADO_LINEAS)
    ln.append(["240087725", 5, "LOTE1", "23.12.2026", "EC01", "CE02", "MKPA"])
    ln.append(["240081722", 5, "LOTE1", "23.12.2026", "EC01", "CE02", "MKPA"])
    for hoja, ancho in ((ws, (24, 34, 70)), (ln, (14, 11, 10, 13, 16, 10, 16))):
        for celda in hoja[1]:
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = PatternFill("solid", fgColor="1A2B4A")
            celda.alignment = Alignment(horizontal="center")
        for i, a in enumerate(ancho):
            hoja.column_dimensions["ABCDEFG"[i]].width = a
        hoja.freeze_panes = "A2"
    ayuda = wb.create_sheet("Cómo se usa")
    for linea in [
        "Pedidos Fulfillment",
        "",
        "1. En la hoja «Pedido» van los datos generales (uno por fila: nombre y valor). Pueden estar en cualquier orden.",
        "2. En la hoja «Líneas» va una fila por producto: SKU y Cantidad son obligatorios; Lote y Fecha, si SAP los pide.",
        "3. Centro, Almacén origen y Almacén destino pueden ir en cada línea o una sola vez en la hoja «Pedido».",
        "4. Las columnas se buscan por su nombre: se pueden mover, agregar otras o cambiar el orden sin que se caiga.",
        "5. La Fecha va como dd.mm.aaaa (o como fecha de Excel).",
        "6. Primero se hace un ENSAYO (llena el pedido en SAP y sale sin grabar); recién después se crea de verdad.",
        "",
        "Qué hace al crear: pedido de traslado (ME21N) → entrega (VL10B) → interlocutor de la entrega (VL02N) → grupo de transporte (VL06).",
    ]:
        ayuda.append([linea])
    ayuda.column_dimensions["A"].width = 120
    ayuda["A1"].font = Font(bold=True, size=13)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
