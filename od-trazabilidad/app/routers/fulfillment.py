"""Pedidos Fulfillment: leer la plantilla y crear en SAP el pedido de traslado, su entrega, el interlocutor y el grupo."""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from .. import fulfillment
from ..db import get_session
from ..integrations import acciones
from ..models import Config
from .cubicaje._comun import _commit
from .cubicaje.libre import cubicar_carga, espacio_de

router = APIRouter()


@router.get("/fulfillment/plantilla")
def plantilla_fulfillment():
    """Excel para cargar un pedido Fulfillment (hoja «Pedido» con los datos y hoja «Líneas» con los productos)."""
    import io
    return StreamingResponse(
        io.BytesIO(fulfillment.plantilla_excel()),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="plantilla_pedidos_fulfillment.xlsx"'})


@router.post("/fulfillment/leer")
def leer_fulfillment(file: UploadFile = File(...)):
    """Lee la plantilla por encabezado (sin celdas fijas) y devuelve el pedido listo para crear, con lo que no cuadró."""
    lec = fulfillment.leer_plantilla(file.file.read(), file.filename or "plantilla.xlsx")
    return {"pedido": lec.pedido.a_dict(), "errores": lec.errores, "avisos": lec.avisos, "lectura": lec.resumen(),
            "pedido_sap": lec.pedido_sap, "entrega": lec.entrega}


@router.post("/fulfillment/cubicaje")
def cubicaje_fulfillment(body: dict, s: Session = Depends(get_session)):
    """Cubica UN pedido Fulfillment (a piso, MDA) en su propio espacio: cada pedido tiene su cubicaje y su 3D, sin tocar el cubicador libre.
    `vista` elige el vehículo: rampla (ramplas y un camión 50 para lo que sobre) o camion50."""
    ident = str(body.get("id") or "").strip()
    lineas = [{"sku": str(x.get("sku", "")).strip(), "qty": x.get("qty") or 0} for x in (body.get("lineas") or []) if str(x.get("sku", "")).strip()]
    if not ident or not lineas:
        raise HTTPException(422, "Falta el pedido o sus productos.")
    vista = "camion50" if str(body.get("vista") or "").lower() == "camion50" else "rampla"
    return cubicar_carga({"lineas": lineas, "modo": "MDA", "vista": vista, "pedido": f"FF {ident}"}, s, f"ff:{ident}")


@router.delete("/fulfillment/cubicaje/{ident}", status_code=204)
def olvidar_cubicaje_fulfillment(ident: str, s: Session = Depends(get_session)):
    """El pedido se quitó de la pantalla: se borran su cubicaje guardado y sus archivos del visor."""
    from pathlib import Path

    from ..config import settings
    clave, nombre = espacio_de(f"ff:{ident}")
    for k in (clave, f"{clave}_completo"):
        c = s.get(Config, k)
        if c is not None:
            s.delete(c)
    _commit(s)
    for f in Path(settings.visores_dir).glob(f"{nombre}_*"):
        f.unlink(missing_ok=True)


@router.post("/sap/fulfillment", status_code=202)
def sap_fulfillment(body: dict):
    """Crea en SAP el pedido de traslado (ME21N), su entrega (VL10B), el interlocutor (VL02N) y el grupo (VL06).

    `ensayo` (por defecto sí) recorre las pantallas sin grabar. `desde` retoma en una etapa (pedido, entrega, interlocutor, grupo)
    con los números que ya existen (`pedido_sap`, `entrega`), para no crear dos veces lo que ya se creó."""
    from ..integrations import sap_fulfillment
    try:
        p = fulfillment.PedidoFF.de_dict(body.get("pedido") or {}).completar()
    except TypeError as e:
        raise HTTPException(422, f"El pedido no tiene el formato esperado: {e}") from e
    ensayo = bool(body.get("ensayo", True))
    desde = str(body.get("desde") or "pedido").strip().lower()
    if desde not in sap_fulfillment.ETAPAS:
        raise HTTPException(422, f"«desde» debe ser una de: {', '.join(sap_fulfillment.ETAPAS)}.")
    pedido_sap = str(body.get("pedido_sap") or "").strip()
    entrega = str(body.get("entrega") or "").strip()
    errores = fulfillment.validar(p, para_sap=True) if desde == "pedido" else []
    if desde == "grupo" and not p.descripcion.strip():
        errores.append("Falta la referencia del pedido (es el texto del grupo).")
    if errores:
        raise HTTPException(422, " ".join(errores))
    if desde == "entrega" and not pedido_sap:
        raise HTTPException(422, "Para retomar desde la entrega falta el número del pedido de traslado.")
    if desde in ("interlocutor", "grupo") and not entrega:
        raise HTTPException(422, "Para retomar desde esta etapa falta el número de la entrega.")

    def correr(avance):
        r = sap_fulfillment.procesar(p, ensayo=ensayo, desde=desde, pedido_sap=pedido_sap, entrega=entrega, avance=avance)
        datos = {"ok": r.ok, "ensayo": ensayo, "etapa": r.etapa, "pedido_sap": r.pedido_sap, "entrega": r.entrega, "grupo": r.grupo,
                 "mensaje": r.mensaje, "pasos": r.pasos, "incidencias": r.incidencias}
        if not r.ok:
            hecho = []
            if r.pedido_sap and not ensayo:
                hecho.append(f"pedido {r.pedido_sap}")
            if r.entrega and not ensayo:
                hecho.append(f"entrega {r.entrega}")
            extra = (f" Ya existe en SAP: {', '.join(hecho)}. Retoma con «desde» para no crearlo de nuevo."
                     if hecho and r.etapa != "pedido" else "")
            raise RuntimeError(f"{r.mensaje}{extra}")
        return datos

    etiqueta = f"{'Ensayo de ' if ensayo else ''}Pedido Fulfillment ({len(p.lineas)} líneas)"
    try:
        return acciones.lanzar_python("fulfillment", etiqueta, [pedido_sap or entrega or p.descripcion or "pedido"], correr)
    except RuntimeError as e:
        raise HTTPException(409, str(e)) from e
