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
