"""Cubicador VeV (venta en verde): muchos productos distintos con pocas unidades cada uno.

Cada producto va junto, en un bloque, y los bloques se acomodan unos al lado de otros para no gastar camión en huecos. Cada plantilla de SAP
es un grupo: un bloque que no se parte entre camiones ni se mezcla con otro. Tiene su propia carga guardada, aparte del cubicador libre."""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from ...db import get_session
from ... import cargas as _cargas
from ...integrations import maestra
from .libre import carga_guardada, cubicar_carga
from .predistribuido import _conocidos

router = APIRouter()
norm_zona = _cargas.norm_zona


@router.get("/cubicaje-vev")
def get_cubicaje_vev(s: Session = Depends(get_session)):
    return carga_guardada(s, "vev")


@router.post("/cubicaje-vev")
def cubicar_vev(body: dict, s: Session = Depends(get_session)):
    """Cubica la carga VeV. Solo lleva productos, unidades y el camión (rampla o camión 50)."""
    lineas = []
    for x in body.get("lineas") or []:
        sku = str(x.get("sku", "")).strip()
        if sku:
            lineas.append({"sku": sku, "qty": max(float(x.get("qty") or 0), 0), "grupo": str(x.get("grupo") or "").strip(),
                           "zona": norm_zona(x.get("zona")), **({"fila": int(x["fila"])} if str(x.get("fila") or "").isdigit() else {}),
                           **({"origen": str(x["origen"])[:120]} if x.get("origen") else {})})
    orden = [norm_zona(z) for z in (body.get("orden_zonas") or []) if str(z or "").strip()]
    return cubicar_carga({"lineas": lineas, "vista": body.get("vista") or "rampla", "orden_zonas": orden}, s, "vev")


@router.post("/cubicaje-vev/leer")
def leer_vev(file: UploadFile = File(...), s: Session = Depends(get_session)):
    """Lee un Excel de SAP (SKU y unidades; cualquier archivo con esas columnas) y devuelve sus productos sumados. No cubica:
    cada plantilla es un grupo, y los grupos los arma y los cubica la pantalla."""
    from ... import cargas
    try:
        lec = cargas.leer_carga(file.file.read(), file.filename or "", _conocidos(s), homologacion=maestra.homologacion(""), con_zona=True, por_fila=True)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    if not lec.filas:
        raise HTTPException(422, "No encontré productos con unidades en el archivo.")
    if "zona" in lec.columnas:
        # con zonas, una línea por fila del archivo: cada fila es una entrega y hay que saber a qué equipo (camión) fue
        lineas = [{"sku": f.sku, "qty": float(f.qty or 0), "fila": f.n, **({"zona": f.zona} if f.zona else {})} for f in lec.filas]
    else:                                                       # sin zonas, las filas repetidas de un producto se suman
        por_sku: dict[str, dict] = {}
        for f in lec.filas:
            if f.sku in por_sku:
                por_sku[f.sku]["qty"] += float(f.qty or 0)
            else:
                por_sku[f.sku] = {"sku": f.sku, "qty": float(f.qty or 0)}
        lineas = list(por_sku.values())
    return {"lineas": lineas,
            "lectura": {"hoja": lec.hoja, "leidas": lec.leidas, "columnas": lec.columnas, "errores": lec.errores[:10], "notas": lec.notas}}


PLANTILLA_VEV_COLS = ["Código SAP", "Cantidad", "Zona"]


@router.get("/cubicaje-vev/plantilla")
def plantilla_vev(s: Session = Depends(get_session)):
    """Excel del VeV: Código SAP, Cantidad y Zona (Z1, Z2, ... ZN). Cada archivo que se sube es un grupo."""
    from io import BytesIO

    from fastapi.responses import StreamingResponse
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    from ...integrations import medidas as med_mod
    wb = Workbook()
    ws = wb.active
    ws.title = "Carga"
    ws.append(PLANTILLA_VEV_COLS)
    ejemplos = [f[0] for f in med_mod.filas_para_cubicaje(s)[:6]]
    ejemplos += [x for x in ("900081624", "900276671", "900276672", "900277020") if x not in ejemplos][:max(0, 4 - len(ejemplos))]
    zonas_ejemplo = ["Z1", "Z1", "Z2", "Z2", "Z3", "Z3"]            # el ejemplo ya muestra cómo se reparten las zonas
    for i, sku in enumerate(ejemplos):
        ws.append([sku, 5, zonas_ejemplo[i % len(zonas_ejemplo)]])
    for celda in ws[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = PatternFill("solid", fgColor="1A2B4A")
        celda.alignment = Alignment(horizontal="center", vertical="center")
    ws["C1"].comment = Comment("Zona geográfica de la línea: Z1, Z2, Z3 ... ZN (también Z4P).\nLa carga va zona por zona: la primera al fondo "
                               "y cada zona nueva aprovecha los huecos de la anterior.\nSi la dejas vacía en todas las filas, no se trabaja por zonas.", "Order Desk")
    for col, ancho in zip("ABC", (18, 12, 12)):
        ws.column_dimensions[col].width = ancho
    for fila in ws.iter_rows(min_row=2, max_row=ws.max_row):
        for celda in fila:
            celda.border = Border(bottom=Side(style="thin", color="CBD1D7"))
        fila[2].alignment = Alignment(horizontal="center")
    val_z = DataValidation(type="custom", formula1='AND(LEFT(UPPER(C2),1)="Z",ISNUMBER(VALUE(MID(C2,2,1))))', allow_blank=True,
                           errorStyle="warning", errorTitle="Zona", error="La zona se escribe Z1, Z2, Z3 ... ZN (también Z4P).", showErrorMessage=True)
    val_u = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0", allow_blank=True,
                           errorTitle="Cantidad", error="Escribe un número de unidades (0 o más).", showErrorMessage=True)
    ws.add_data_validation(val_z)
    ws.add_data_validation(val_u)
    val_z.add("C2:C2000")
    val_u.add("B2:B2000")
    ws.freeze_panes = "A2"

    ayuda = wb.create_sheet("Cómo se usa")
    for linea in [
        ["Plantilla del cubicador VeV"],
        [""],
        ["1. Un producto por fila en la hoja «Carga»: Código SAP, Cantidad y Zona."],
        ["2. Cada fila es una entrega. No hay que numerar grupos: el sistema arma los camiones (equipos) y después se crea un grupo por equipo."],
        ["3. Zona: Z1, Z2, Z3 ... ZN (también Z4P). La entrega el cliente. También se acepta solo el número (1, 2, 3)."],
        ["4. Cada zona es un bloque que no se parte: va entera en un solo camión. El sistema decide qué zonas pueden ir juntas en un mismo camión"],
        ["   y usa los menos camiones posibles. Dentro del camión se carga una zona tras otra (la primera al fondo); el orden se cambia en la plataforma."],
        ["5. Cada zona sale con su propio color y sus letras desde la A; el color es lo que distingue una zona de otra, incluso impreso en blanco y negro."],
        ["6. Un mismo producto puede ir en dos zonas: una fila por zona."],
        ["7. Los productos tienen que estar en la Base de Medidas. Los que no estén se avisan y no se cubican."],
    ]:
        ayuda.append(linea)
    ayuda.column_dimensions["A"].width = 120
    ayuda["A1"].font = Font(bold=True, size=13)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="plantilla_vev.xlsx"'})


@router.get("/cubicaje-vev/excel")
def excel_vev(s: Session = Depends(get_session)):
    """Resumen de la carga VeV en Excel (por camión y detalle)."""
    import json as _json

    from ...models import Config
    from .excel import _excel_cubicaje
    c = s.get(Config, "cubicaje_vev")
    if c is None:
        raise HTTPException(404, "Todavía no hay una carga VeV cubicada.")
    return _excel_cubicaje(_json.loads(c.valor), "cubicaje_vev")


@router.get("/cubicaje-vev/asignacion.xlsx")
def asignacion_vev(s: Session = Depends(get_session)):
    """Qué entrega (cada fila de la plantilla) va en qué equipo y camión: lo que se necesita para crear las entregas en SAP y armar un grupo por equipo."""
    import json as _json
    from io import BytesIO

    from fastapi.responses import StreamingResponse
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    from ...models import Config
    c = s.get(Config, "cubicaje_vev")
    doc = _json.loads(c.valor) if c else {}
    equipos = doc.get("equipos") or []
    if not equipos:
        raise HTTPException(404, "Todavía no hay equipos: sube la plantilla con la columna Zona y se arman solos.")
    de_fila = {f: e for e in equipos for f in e.get("filas") or []}
    wb = Workbook()
    ws = wb.active
    ws.title = "Entregas por equipo"
    ws.append(["Equipo", "Camión", "Zona", "Código SAP", "Cantidad", "Fila en la plantilla", "Archivo"])
    orden = {e["equipo"]: i for i, e in enumerate(equipos)}
    for l in sorted(doc.get("lineas") or [], key=lambda x: (orden.get(de_fila.get(int(x.get("fila") or 0), {}).get("equipo"), 10 ** 6), str(x.get("zona") or ""), int(x.get("fila") or 0))):
        e = de_fila.get(int(l.get("fila") or 0))
        archivo, _sep, fila_orig = str(l.get("origen") or "").partition("|")
        ws.append([f"Equipo {e['equipo']}" if e else "Sin cargar", ", ".join(str(x) for x in (e or {}).get("camiones") or []), l.get("zona") or "",
                   l.get("sku"), l.get("qty"), int(fila_orig) if fila_orig.isdigit() else l.get("fila"), archivo])
    r = wb.create_sheet("Equipos")
    r.append(["Equipo", "Camión", "Zonas", "Entregas", "Unidades"])
    for e in equipos:
        r.append([f"Equipo {e['equipo']}", ", ".join(str(x) for x in e.get("camiones") or []), " + ".join(e.get("zonas") or []), e.get("entregas"), e.get("unidades")])
    for hoja in wb.worksheets:
        for celda in hoja[1]:
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = PatternFill("solid", fgColor="1A2B4A")
        for col in hoja.columns:
            hoja.column_dimensions[col[0].column_letter].width = min(max(len(str(x.value or "")) for x in col) + 2, 40)
        hoja.freeze_panes = "A2"
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": 'attachment; filename="vev_asignacion_equipos.xlsx"'})


@router.get("/cubicaje-vev/faltantes.xlsx")
def faltantes_vev(s: Session = Depends(get_session)):
    """Plantilla con los productos de la carga que no tienen medidas."""
    import json as _json

    from ...integrations import medidas as med_mod
    from ...models import Config
    from ._comun import _faltantes_de, _xlsx_faltantes
    c = s.get(Config, "cubicaje_vev")
    lineas = (_json.loads(c.valor).get("lineas") if c else None) or []
    conocidos = {m[0].lower() for m in med_mod.filas_para_cubicaje(s)}
    faltantes = _faltantes_de(lineas, lambda sku: sku.lower() in conocidos)
    if not faltantes:
        raise HTTPException(404, "Todos los productos de la carga tienen medidas.")
    return _xlsx_faltantes(faltantes, "medidas_faltantes.xlsx")
