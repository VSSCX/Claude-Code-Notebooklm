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
                           "zona": norm_zona(x.get("zona"))})
    orden = [norm_zona(z) for z in (body.get("orden_zonas") or []) if str(z or "").strip()]
    return cubicar_carga({"lineas": lineas, "vista": body.get("vista") or "rampla", "orden_zonas": orden}, s, "vev")


@router.post("/cubicaje-vev/leer")
def leer_vev(file: UploadFile = File(...), s: Session = Depends(get_session)):
    """Lee un Excel de SAP (SKU y unidades; cualquier archivo con esas columnas) y devuelve sus productos sumados. No cubica:
    cada plantilla es un grupo, y los grupos los arma y los cubica la pantalla."""
    from ... import cargas
    try:
        lec = cargas.leer_carga(file.file.read(), file.filename or "", _conocidos(s), homologacion=maestra.homologacion(""), con_zona=True)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    por_sku: dict[tuple[str, str], float] = {}                  # (SKU, zona): el mismo producto en dos zonas son dos líneas
    for f in lec.filas:
        por_sku[(f.sku, f.zona)] = por_sku.get((f.sku, f.zona), 0) + float(f.qty or 0)
    if not por_sku:
        raise HTTPException(422, "No encontré productos con unidades en el archivo.")
    return {"lineas": [{"sku": k, "qty": v, **({"zona": z} if z else {})} for (k, z), v in por_sku.items()],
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
        ["2. Cada archivo que subes es un grupo (un camión): va completo y no se mezcla con otro grupo."],
        ["3. Zona: Z1, Z2, Z3 ... ZN (también Z4P). La entrega el cliente. También se acepta solo el número (1, 2, 3)."],
        ["4. La carga va zona por zona: la primera va al fondo del camión y cada zona nueva aprovecha los huecos de la anterior."],
        ["   El orden de las zonas se cambia en la plataforma («Orden de carga de las zonas»)."],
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
