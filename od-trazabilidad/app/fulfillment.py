"""Pedidos Fulfillment: la plantilla (sin celdas fijas) y los datos del pedido de traslado.

El Excel de siempre dependía de que cada dato estuviera en una celda exacta (C6, G2, H8...): con cambiar una columna de lugar
se caía. Aquí cada dato se busca por el NOMBRE de su encabezado, esté donde esté:

- Los datos fijos del cliente (PARIS MKP: lote, almacenes, centro, interlocutor...) están en PERFIL_PARIS_MKP y ya vienen puestos; si
  la planilla trae alguno como par «nombre / valor» (la celda de la derecha o, si está vacía, la de abajo), manda la planilla.
- La fecha y la referencia del pedido las ingresa quien lo carga en el módulo, una por pedido.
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
# Lo que es igual en todos los pedidos de PARIS MKP: lo que antes se repetía en cada Excel.
PERFIL_PARIS_MKP = {"tipo_pedido": "ZUB", "centro_suministrador": "CE02", "org_compras": "CCT1", "grupo_compras": "TAE", "sociedad": "TC04",
                    "centro_destino": "CE02", "almacen_origen": "EC01", "almacen_destino": "MKPA", "lote": "LOTE1",
                    "interlocutor_funcion": "AG", "interlocutor_codigo": "PTC02", "almacen_grupo": "CD3"}
ENCABEZADO_LINEAS = ["SKU", "Cantidad"]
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
    tipo_pedido: str = PERFIL_PARIS_MKP["tipo_pedido"]
    centro_suministrador: str = PERFIL_PARIS_MKP["centro_suministrador"]
    org_compras: str = PERFIL_PARIS_MKP["org_compras"]
    grupo_compras: str = PERFIL_PARIS_MKP["grupo_compras"]
    sociedad: str = PERFIL_PARIS_MKP["sociedad"]
    centro_destino: str = PERFIL_PARIS_MKP["centro_destino"]
    almacen_origen: str = PERFIL_PARIS_MKP["almacen_origen"]
    almacen_destino: str = PERFIL_PARIS_MKP["almacen_destino"]
    lote: str = PERFIL_PARIS_MKP["lote"]
    interlocutor_funcion: str = PERFIL_PARIS_MKP["interlocutor_funcion"]
    interlocutor_codigo: str = PERFIL_PARIS_MKP["interlocutor_codigo"]
    almacen_grupo: str = PERFIL_PARIS_MKP["almacen_grupo"]
    fecha: str = ""                    # la del pedido (la ingresa quien lo carga): dd.mm.aaaa, o aaaa-mm-dd del campo de fecha
    descripcion: str = ""              # la referencia del grupo (también la ingresa quien lo carga)
    lineas: list[LineaFF] = field(default_factory=list)

    def completar(self) -> PedidoFF:
        """Cada línea toma lo del pedido que no trae propio (lote, fecha, almacenes y centro): así SAP recibe todo en cada línea."""
        self.fecha = _fecha(self.fecha) if str(self.fecha or "").strip() else ""
        for ln in self.lineas:
            ln.lote = ln.lote or self.lote
            ln.fecha = ln.fecha or self.fecha
            ln.almacen_origen = ln.almacen_origen or self.almacen_origen
            ln.centro = ln.centro or self.centro_destino
            ln.almacen_destino = ln.almacen_destino or self.almacen_destino
        return self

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
    p.completar()
    errores = validar(p)
    lec.errores += [e for e in errores if e not in lec.errores]
    return lec


def validar(p: PedidoFF, para_sap: bool = False) -> list[str]:
    """Lo mínimo para que SAP acepte el pedido: sin esto el script se detendría a la mitad.

    Al leer la planilla solo se revisan los productos; con `para_sap` (justo antes de crear) también la fecha y la referencia,
    que las ingresa quien carga el pedido."""
    errores = []
    nombres = {"tipo_pedido": "Tipo pedido", "centro_suministrador": "Centro suministrador", "org_compras": "Org. compras",
               "grupo_compras": "Grupo compras", "sociedad": "Sociedad"}
    for campo in REQUERIDOS:
        if not str(getattr(p, campo) or "").strip():
            errores.append(f"Falta «{nombres[campo]}».")
    if not p.lineas:
        errores.append("El pedido no tiene líneas con SKU y cantidad.")
    for i, ln in enumerate(p.lineas, 1):
        for campo, nombre in (("centro", "Centro"), ("almacen_destino", "Almacén destino")):
            if not getattr(ln, campo):
                errores.append(f"La línea {i} (SKU {ln.sku}) no tiene «{nombre}».")
                break
    if para_sap:
        if not re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", p.fecha or ""):
            errores.append("Falta la fecha del pedido.")
        if not str(p.descripcion or "").strip():
            errores.append("Falta la referencia del pedido.")
    return errores[:20]


def plantilla_excel() -> bytes:
    """La planilla de la plataforma: una hoja con SKU y Cantidad (lo demás es fijo para PARIS MKP o lo ingresa quien carga el pedido)."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Productos"
    ws.append(ENCABEZADO_LINEAS)
    ws.append(["240087725", 5])
    ws.append(["240081722", 5])
    for celda in ws[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1A2B4A")
        celda.alignment = Alignment(horizontal="center")
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 12
    ws.freeze_panes = "A2"
    ayuda = wb.create_sheet("Cómo se usa")
    fijos = PERFIL_PARIS_MKP
    for linea in [
        "Pedidos Fulfillment (PARIS MKP)",
        "",
        "1. Una fila por producto en la hoja «Productos»: SKU y Cantidad. Las columnas se buscan por su nombre: se pueden mover o agregar otras.",
        (f"2. Ya vienen fijos: lote {fijos['lote']}, almacén de procedencia {fijos['almacen_origen']}, almacén de destino "
         f"{fijos['almacen_destino']}, centro {fijos['centro_destino']}, interlocutor {fijos['interlocutor_funcion']} {fijos['interlocutor_codigo']}."),
        "3. La fecha y la referencia del pedido se ingresan en el módulo, una por cada pedido que subas.",
        "4. Cada pedido se cubica al subirlo, para ver cuántas ramplas o camiones lleva y cómo queda cargado.",
        "5. Primero se hace un ENSAYO (llena el pedido en SAP y sale sin grabar); recién después se crea de verdad.",
        "",
        "Qué hace al crear: pedido de traslado (ME21N) → entrega (VL10B) → interlocutor de la entrega (VL02N) → grupo de transporte (VL06).",
    ]:
        ayuda.append([linea])
    ayuda.column_dimensions["A"].width = 130
    ayuda["A1"].font = Font(bold=True, size=13)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
