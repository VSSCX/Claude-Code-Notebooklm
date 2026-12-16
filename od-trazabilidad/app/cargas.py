"""Lectura de cargas masivas: la plantilla de la plataforma y los archivos de los clientes.

Cada cliente manda su predistribuido con otro formato (Paris trae una fila por bulto, con el
código del cliente y el de Electrolux lado a lado). De todos hace falta lo mismo: producto,
unidades y sucursal. Aquí se ubican esas tres cosas por el nombre de la columna, se elige la
columna de SKU que coincide con la Base de Medidas y se suman las filas repetidas.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field

from . import domain

EXTENSIONES = (".xlsx", ".xlsm", ".xls", ".csv")

# Los alias van normalizados (sin tildes, minúsculas, sin puntos ni paréntesis).
ALIAS = {
    # nombre de la sucursal: lo que lee una persona
    "sucursal": ["sucursal", "suc", "tienda", "local", "nombre local", "nombre sucursal", "nombre tienda",
                 "punto de venta", "pdv", "sala", "destino", "nombre destino", "bodega destino", "bodega"],
    # código de la sucursal: solo sirve cuando el archivo no trae el nombre
    "sucursal_cod": ["codigo local", "cod local", "n local", "numero local", "cod sucursal",
                     "codigo sucursal", "cod tienda", "codigo tienda", "centro", "cdigo local", "cd local"],
    # varios candidatos: gana el que coincide con la Base de Medidas. En empate, este orden.
    "sku": ["material", "codigo sap", "cod sap", "cdigo sap", "cod prov", "cd prov", "codigo proveedor", "cdigo proveedor", "cod proveedor", "sku", "codigo", "codigo material",
            "cod material", "codigo producto", "cod producto", "articulo", "item",
            "cdigo",       # "Cód." mal codificado (�) llega sin la vocal
            "sku cliente", "sku del cliente", "material cliente", "codigo producto cliente", "cod producto cliente"],   # el código del cliente: se cruza con la maestra
    "unidades": ["unidades", "cantidad", "qty", "unid", "cant", "unidades pedidas", "cantidad pedida",
                 "cantidad a despachar", "unidades a despachar", "un"],
    "bulto": ["unidades por bulto", "por bulto", "bulto", "un por bulto"],
    # grupos de carga: el 1 va al fondo del camión y cada grupo empieza donde terminó el anterior
    "grupo": ["grupo", "grupo de carga", "n grupo", "numero de grupo", "orden de carga", "bloque"],
    "descripcion": ["descripcion", "desc", "producto", "nombre producto", "descripcion producto"],
    # zona geográfica de la línea (VeV): la entrega el cliente (Z1, Z2, Z3, Z4, Z4P...)
    "zona": ["zona", "zonas", "zona de entrega", "zona entrega", "zona geografica", "z"],
}
NOMBRE_CAMPO = {"sucursal": "Sucursal", "sku": "SKU", "unidades": "Unidades"}
ENCABEZADO_PLANTILLA = ["sku", "unidades", "sucursal"]


@dataclass
class Fila:
    n: int
    sku: str
    qty: float
    sucursal: str = ""
    bulto: int = 0
    grupo: int = 0                    # 0 = sin grupo
    zona: str = ""                    # VeV: «Z1», «Z4P»... ("" = sin zona)


@dataclass
class Lectura:
    filas: list[Fila] = field(default_factory=list)          # ya sumadas por sucursal y SKU
    errores: list[str] = field(default_factory=list)
    hoja: str = ""
    columnas: dict = field(default_factory=dict)             # campo -> nombre de la columna leída
    leidas: int = 0                                          # filas del archivo con datos
    homologados: dict = field(default_factory=dict)          # código del cliente -> código Electrolux, cruzados con la maestra
    notas: list[str] = field(default_factory=list)

    @property
    def con_sucursal(self) -> bool:
        return any(f.sucursal for f in self.filas)

    def resumen(self) -> dict:
        return {"hoja": self.hoja, "columnas": self.columnas, "filas_leidas": self.leidas,
                "filas": len(self.filas), "unidades": sum(f.qty for f in self.filas),
                "sucursales": len({f.sucursal for f in self.filas if f.sucursal}), "notas": self.notas}


def norm_col(x) -> str:
    t = unicodedata.normalize("NFKD", str(x if x is not None else "")).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"\(.*?\)|[.:_/-]", " ", t).split())


def _vacio(x) -> bool:
    return x is None or str(x).strip() == ""


def _hojas(contenido: bytes, nombre: str) -> list[tuple[str, list[list]]]:
    """[(hoja, filas)] de cualquier formato. Las filas son listas de valores."""
    ext = ("." + nombre.rsplit(".", 1)[-1].lower()) if "." in nombre else ""
    if ext not in EXTENSIONES:
        raise ValueError("El archivo debe ser Excel (.xlsx, .xlsm, .xls) o .csv")
    try:
        if ext == ".csv":
            for enc in ("utf-8-sig", "latin-1"):
                try:
                    texto = contenido.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            muestra = texto[:4096]
            delim = max(";,\t|", key=muestra.count)
            return [("CSV", [list(f) for f in csv.reader(io.StringIO(texto), delimiter=delim)])]
        if ext == ".xls":
            try:
                import xlrd
            except ImportError as e:
                raise ValueError("Para leer .xls hace falta el paquete xlrd (pip install xlrd). "
                                 "Mientras tanto, guarda el archivo como .xlsx.") from e
            libro = xlrd.open_workbook(file_contents=contenido)
            return [(h.name, [h.row_values(i) for i in range(h.nrows)]) for h in libro.sheets()]
        from openpyxl import load_workbook
        libro = load_workbook(io.BytesIO(contenido), read_only=True, data_only=True)
        return [(h.title, [list(f) for f in h.iter_rows(values_only=True)]) for h in libro.worksheets]
    except ValueError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"No se pudo leer el archivo: {str(e)[:150]}") from e


def _ubicar(fila: list) -> dict[str, list[int]]:
    """Columnas de una fila de encabezado: campo -> índices (en orden de aparición)."""
    cols: dict[str, list[int]] = {}
    for j, x in enumerate(fila):
        n = norm_col(x)
        if not n:
            continue
        for campo, alias in ALIAS.items():
            if n in alias:
                cols.setdefault(campo, []).append(j)
                break
    return cols


def _puntaje(cols: dict) -> int:
    # unidades y SKU pesan más: una fila con solo "Descripción" no es el encabezado
    return sum(3 if c in ("unidades", "sku") else 1 for c in cols)


def _elegir_hoja(hojas, preferidas=("carga", "predistribuido")):
    for pref in preferidas:
        for h in hojas:
            if norm_col(h[0]) == pref and h[1]:
                return h
    mejor, puntaje = None, -1
    for h in hojas:
        p = max((_puntaje(_ubicar(f)) for f in h[1][:20]), default=0)
        if p > puntaje and h[1]:
            mejor, puntaje = h, p
    return mejor


def norm_zona(v) -> str:
    """«z1», «Z 1», «1», «4p» -> Z1, Z1, Z1, Z4P. Un texto que no parece una zona numerada (p. ej. «NORTE») queda en mayúsculas."""
    t = re.sub(r"\s+", "", str(v if v is not None else "")).upper()
    if t.endswith(".0") and t[:-2].isdigit():
        t = t[:-2]
    if re.fullmatch(r"\d+[A-Z]?", t):
        t = "Z" + t
    return t


def _cantidad(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip().replace(" ", "")
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", t):         # 1.250 / 1.250,5
        t = t.replace(".", "").replace(",", ".")
    else:
        t = t.replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _texto_sku(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)                                           # .xls entrega 240097509.0
    return domain.norm_sku(v)


def cruzar_codigo(sku: str, homologacion: dict | None, conocidos: set[str] | None, registro: dict | None = None) -> str:
    """Cambia un código del cliente por el Electrolux de la maestra de homologación. Un código que ya es un producto de la
    Base de Medidas no se toca. `registro` guarda cuáles se cambiaron."""
    if not homologacion:
        return sku
    clave = sku.lower()
    if conocidos and clave in conocidos:
        return sku
    elux = homologacion.get(clave)
    if not elux:
        return sku
    if registro is not None:
        registro[sku] = elux
    return elux


def leer_carga(contenido: bytes, nombre: str, conocidos: set[str] | None = None,
               obligatorios: tuple = ("sku", "unidades"), hojas_preferidas=("carga", "predistribuido"),
               orden_plantilla: tuple = tuple(ENCABEZADO_PLANTILLA), homologacion: dict | None = None, con_zona: bool = False,
               por_fila: bool = False) -> Lectura:
    """Lee una carga desde un archivo de cualquier cliente. `conocidos`: SKU (en minúsculas) de la
    Base de Medidas, para elegir entre varias columnas de código. `homologacion`: código del cliente (minúsculas) ->
    código Electrolux (maestra de homologación): lo que no es un producto conocido se cruza con ella.
    Con `con_zona` lee también la columna Zona (VeV) y no suma entre zonas. Con `por_fila` cada fila del archivo es una línea (una entrega): no se suman. Lanza ValueError si no se puede."""
    hojas = _hojas(contenido, nombre)
    hoja = _elegir_hoja(hojas, hojas_preferidas)
    if hoja is None or not any(any(not _vacio(x) for x in f) for f in hoja[1]):
        raise ValueError("El archivo está vacío.")
    nombre_hoja, filas = hoja
    lec = Lectura(hoja=nombre_hoja)

    # encabezado: la fila con más columnas reconocidas entre las primeras 20 (los clientes ponen títulos arriba)
    mejor, fila_enc = {}, -1
    for i, f in enumerate(filas[:20]):
        cols = _ubicar(f)
        if _puntaje(cols) > _puntaje(mejor):
            mejor, fila_enc = cols, i
    if mejor:
        cols, nombres = mejor, filas[fila_enc]
        datos = list(enumerate(filas[fila_enc + 1:], start=fila_enc + 2))
    else:                                                    # sin encabezado: orden de la plantilla
        cols = {c: [j] for j, c in enumerate(orden_plantilla)}
        nombres = [NOMBRE_CAMPO.get(c, c.capitalize()) for c in orden_plantilla]
        datos = list(enumerate(filas, start=1))
        lec.notas.append("El archivo no trae encabezado: se leyó en el orden " + ", ".join(NOMBRE_CAMPO.get(c, c) for c in orden_plantilla) + ".")

    faltan = [NOMBRE_CAMPO[c] for c in obligatorios if c not in cols]
    if faltan:
        raise ValueError("Falta la columna " + " y ".join(faltan) + " en el encabezado.")

    def etiqueta(j):
        if j >= len(nombres) or _vacio(nombres[j]):
            return f"columna {j + 1}"
        return str(nombres[j]).strip().replace("C\ufffdd", "Cód").replace("\ufffd", "")   # tildes que el cliente exportó mal

    # SKU: de varios candidatos, el que más productos reconoce en la Base de Medidas
    j_sku = cols["sku"][0]
    if len(cols["sku"]) > 1:
        def aciertos(j):
            vistos = {_texto_sku(f[j]).lower() for _, f in datos if j < len(f) and not _vacio(f[j])}
            return (len(vistos & conocidos) if conocidos else 0) + (len({v for v in vistos if v in homologacion and v not in (conocidos or ())}) if homologacion else 0)
        puntajes = {j: aciertos(j) for j in cols["sku"]}
        def prioridad(j):                                    # en empate, el orden de ALIAS["sku"]
            n = norm_col(nombres[j])
            return len(ALIAS["sku"]) - ALIAS["sku"].index(n) if n in ALIAS["sku"] else 0
        j_sku = max(cols["sku"], key=lambda j: (puntajes[j], prioridad(j)))
        otros = [etiqueta(j) for j in cols["sku"] if j != j_sku]
        if conocidos and puntajes[j_sku]:
            lec.notas.append(f"Código de producto: «{etiqueta(j_sku)}» (coincide con tu Base de Medidas; "
                             f"se ignoró {', '.join('«' + o + '»' for o in otros)}).")
        else:
            lec.notas.append(f"El archivo trae varias columnas de código ({etiqueta(j_sku)}, {', '.join(otros)}) y "
                             "ninguna coincide con tu Base de Medidas: se usó «" + etiqueta(j_sku) + "». Revisa que sea el código Electrolux.")
    j_suc = (cols.get("sucursal") or [None])[0]
    j_suc_cod = (cols.get("sucursal_cod") or [None])[0]
    j_qty = cols["unidades"][0] if "unidades" in cols else 1
    j_bulto = (cols.get("bulto") or [None])[0]
    j_grupo = (cols.get("grupo") or [None])[0]
    j_zona = (cols.get("zona") or [None])[0] if con_zona else None       # la zona solo la usa el VeV

    lec.columnas = {"sku": etiqueta(j_sku), "unidades": etiqueta(j_qty)}
    if j_suc is not None:
        lec.columnas["sucursal"] = etiqueta(j_suc)
    elif j_suc_cod is not None:
        lec.columnas["sucursal"] = etiqueta(j_suc_cod)
        lec.notas.append("El archivo trae el código de la sucursal pero no su nombre.")

    if j_grupo is not None:
        lec.columnas["grupo"] = etiqueta(j_grupo)
    if j_zona is not None:
        lec.columnas["zona"] = etiqueta(j_zona)

    def celda(f, j):
        return f[j] if j is not None and j < len(f) else None

    suma: dict[tuple, Fila] = {}
    grupo_invalido = False
    for n, f in datos:
        sku_v, qty_v = celda(f, j_sku), celda(f, j_qty)
        suc = celda(f, j_suc)
        if _vacio(suc):
            suc = celda(f, j_suc_cod)
        if all(_vacio(x) for x in (sku_v, qty_v, suc)):
            continue
        lec.leidas += 1
        sku = _texto_sku(sku_v)
        if not sku:
            lec.errores.append(f"fila {n}: falta el SKU")
            continue
        sku = cruzar_codigo(sku, homologacion, conocidos, lec.homologados)
        qty = _cantidad(qty_v) if not _vacio(qty_v) else 0.0
        if qty is None:
            lec.errores.append(f"fila {n}: '{qty_v}' no es una cantidad")
            continue
        if qty <= 0:
            continue
        suc = str(suc if not _vacio(suc) else "").strip().upper()
        if isinstance(celda(f, j_suc), float) and not _vacio(suc):
            suc = re.sub(r"\.0$", "", suc)
        if "sucursal" in obligatorios and not suc:
            lec.errores.append(f"fila {n}: faltan datos (sucursal, SKU y unidades)")
            continue
        bulto = 0
        if j_bulto is not None and not _vacio(celda(f, j_bulto)):
            b = _cantidad(celda(f, j_bulto))
            if b is None:
                lec.errores.append(f"fila {n}: '{celda(f, j_bulto)}' no es una cantidad por bulto")
                continue
            bulto = max(0, int(b))
        grupo = 0
        if j_grupo is not None and not _vacio(celda(f, j_grupo)):
            crudo = str(celda(f, j_grupo)).strip()
            m = re.fullmatch(r"(?i)(?:grupo|gr|g)\s*0*(\d{1,3})", crudo)       # «Grupo 2», «G2»
            g = float(m.group(1)) if m else _cantidad(celda(f, j_grupo))
            if g is None or g < 0 or g != int(g):
                grupo_invalido = True                 # no es una columna de grupos de carga (p. ej. un lote en texto)
            else:
                grupo = int(g)
        zona = norm_zona(celda(f, j_zona)) if j_zona is not None else ""
        clave = (suc, sku.lower(), grupo, zona, n if por_fila else 0)
        if clave in suma:
            suma[clave].qty += qty
        else:
            suma[clave] = Fila(n=n, sku=sku, qty=qty, sucursal=suc, bulto=bulto, grupo=grupo, zona=zona)
    lec.filas = list(suma.values())
    # un solo grupo (o la columna "Grupo" de un cliente que numera su pedido) no ordena nada: se ignora
    if grupo_invalido:
        lec.notas.append(f"La columna «{lec.columnas.get('grupo')}» no trae números de grupo: se ignoró.")
    if grupo_invalido or len({f.grupo for f in lec.filas}) <= 1:
        for f in lec.filas:
            f.grupo = 0
        lec.columnas.pop("grupo", None)
    elif j_grupo is not None:
        lec.notas.append(f"Grupos de carga: {len({f.grupo for f in lec.filas})}. El grupo 1 va al fondo y cada grupo empieza donde terminó el anterior.")
    if j_zona is not None:
        zonas = sorted({f.zona for f in lec.filas if f.zona}, key=lambda z: (not re.fullmatch(r"Z\d+[A-Z]?", z), z))
        if zonas:
            lec.notas.append("Zonas: " + ", ".join(zonas) + ". Se cargan una tras otra y la zona nueva aprovecha los huecos de la anterior.")
            if any(not f.zona for f in lec.filas):
                lec.notas.append("Hay filas sin zona: se cargan al final.")
        else:
            lec.columnas.pop("zona", None)
    if lec.homologados:
        lec.notas.append(f"{len(lec.homologados)} código{'s' if len(lec.homologados) != 1 else ''} del cliente se cruzaron con la maestra "
                         "de homologación y se cambiaron por el código Electrolux.")
    if lec.leidas > len(lec.filas) and lec.filas and not lec.errores:
        lec.notas.append(f"{lec.leidas} filas del archivo se sumaron en {len(lec.filas)} (misma sucursal y producto).")
    return lec
