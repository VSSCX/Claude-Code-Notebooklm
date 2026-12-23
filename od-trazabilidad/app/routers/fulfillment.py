"""Pedidos Fulfillment: leer la plantilla y crear en SAP el pedido de traslado, su entrega, el interlocutor y el grupo."""
import json

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import fulfillment, registro
from ..db import SessionLocal, get_session
from ..integrations import acciones
from ..models import Config, PedidoFulfillment, ahora
from .cubicaje._comun import _commit
from .cubicaje.ajustes import ajustar_carga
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


@router.post("/fulfillment/cubicaje/{ident}/ajustes")
def ajustar_cubicaje_fulfillment(ident: str, body: dict, s: Session = Depends(get_session)):
    """Guarda lo que se movió, giró o rotó a mano en el 3D de un pedido y rehace lo que lleva cada camión (y por tanto el PDF)."""
    return ajustar_carga(body, s, f"ff:{ident}")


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


def _fila_historial(h: PedidoFulfillment) -> dict:
    return {"id": h.id, "cliente": h.cliente, "archivo": h.archivo, "referencia": h.referencia, "fecha": h.fecha, "vehiculo": h.vehiculo,
            "cubicaje": h.cubicaje, "productos": h.productos, "unidades": h.unidades, "pedido_sap": h.pedido_sap, "entrega": h.entrega,
            "grupo": h.grupo, "etapa": h.etapa, "estado": h.estado, "mensaje": h.mensaje, "usuario": h.usuario,
            "creado": h.creado.isoformat(timespec="seconds"), "actualizado": h.actualizado.isoformat(timespec="seconds")}


@router.get("/fulfillment/historial")
def historial_fulfillment(limite: int = 100, s: Session = Depends(get_session)):
    """Los últimos pedidos Fulfillment creados en SAP (el más nuevo primero), con los números de cada etapa."""
    filas = s.scalars(select(PedidoFulfillment).order_by(PedidoFulfillment.id.desc()).limit(min(max(limite, 1), 300))).all()
    return [_fila_historial(h) for h in filas]


@router.get("/fulfillment/historial/{hid}")
def historial_fulfillment_detalle(hid: int, s: Session = Depends(get_session)):
    """Un pedido del historial con su pedido completo, para retomarlo en la pantalla."""
    h = s.get(PedidoFulfillment, hid)
    if h is None:
        raise HTTPException(404, "Ese pedido no está en el historial.")
    try:
        datos = json.loads(h.datos or "{}")
    except ValueError:
        datos = {}
    return {**_fila_historial(h), "pedido": datos}


@router.delete("/fulfillment/historial/{hid}", status_code=204)
def historial_fulfillment_quitar(hid: int, s: Session = Depends(get_session)):
    """Quita del historial un pedido que quedó a medias (por ejemplo, porque se borró a mano en SAP). Lo ya completado no se quita."""
    h = s.get(PedidoFulfillment, hid)
    if h is None:
        return
    if h.estado == "completo":
        raise HTTPException(409, "Un pedido completo queda en el historial: es el registro de lo que se creó en SAP.")
    s.delete(h)
    _commit(s)


def _guardar_historial(hid: int, **campos) -> None:
    """Actualiza el historial desde el hilo del trabajo (que no tiene la sesión de la petición)."""
    with SessionLocal() as ses:
        h = ses.get(PedidoFulfillment, hid)
        if h is not None:
            for k, v in campos.items():
                setattr(h, k, v[:400] if k == "mensaje" else v)
            h.actualizado = ahora()
            ses.commit()


def _cerrar_historial(hid: int, ok: bool, mensaje: str) -> None:
    """Al terminar: completo, o parcial con lo que ya existe en SAP. Si no se alcanzó a crear nada en SAP, no hay nada que recordar."""
    with SessionLocal() as ses:
        h = ses.get(PedidoFulfillment, hid)
        if h is None:
            return
        if not ok and not (h.pedido_sap or h.entrega or h.grupo):
            ses.delete(h)
        else:
            h.estado, h.mensaje, h.actualizado = ("completo" if ok else "parcial"), mensaje[:400], ahora()
        ses.commit()


@router.post("/sap/fulfillment", status_code=202)
def sap_fulfillment(body: dict, s: Session = Depends(get_session)):
    """Crea en SAP el pedido de traslado (ME21N), su entrega (VL10B), el interlocutor (VL02N) y el grupo (VL06).

    `ensayo` (por defecto sí) recorre las pantallas sin grabar. `desde` retoma en una etapa (pedido, entrega, interlocutor, grupo)
    con los números que ya existen (`pedido_sap`, `entrega`), para no crear dos veces lo que ya se creó.

    Lo que se crea de verdad queda en el historial (`historial_id` en la respuesta; al retomar se manda el mismo para seguir el mismo
    registro). Cada número se guarda apenas SAP lo da: aunque la etapa siguiente falle, no se pierde."""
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

    hid = nuevo = None
    if not ensayo:                                   # solo lo que de verdad se crea en SAP queda en el historial
        h = s.get(PedidoFulfillment, int(body["historial_id"])) if str(body.get("historial_id") or "").isdigit() else None
        nuevo = h is None
        if nuevo:
            h = PedidoFulfillment(usuario=(registro.quien().get("usuario") or "")[:60])
            s.add(h)
        h.archivo, h.referencia, h.fecha = str(body.get("archivo") or "")[:120], p.descripcion.strip()[:80], p.fecha
        h.vehiculo, h.cubicaje = str(body.get("vehiculo") or "")[:20], str(body.get("cubicaje") or "")[:200]
        h.productos, h.unidades = len(p.lineas), round(sum(x.qty for x in p.lineas))
        h.pedido_sap, h.entrega, h.estado, h.mensaje = pedido_sap or h.pedido_sap, entrega or h.entrega, "en_curso", ""
        h.datos = json.dumps(p.a_dict(), ensure_ascii=False)
        s.flush()
        hid = h.id
        _commit(s)

    def correr(avance):
        def al_avanzar(total):
            _guardar_historial(hid, pedido_sap=total.pedido_sap, entrega=total.entrega, grupo=total.grupo, etapa=total.etapa,
                               mensaje=total.mensaje)
        try:
            r = sap_fulfillment.procesar(p, ensayo=ensayo, desde=desde, pedido_sap=pedido_sap, entrega=entrega, avance=avance,
                                         al_avanzar=al_avanzar if hid else None)
        except Exception as e:
            if hid:
                _cerrar_historial(hid, False, str(e))
            raise
        if hid:
            _cerrar_historial(hid, r.ok, r.mensaje)
        datos = {"ok": r.ok, "ensayo": ensayo, "etapa": r.etapa, "pedido_sap": r.pedido_sap, "entrega": r.entrega, "grupo": r.grupo,
                 "mensaje": r.mensaje, "pasos": r.pasos, "incidencias": r.incidencias, "historial_id": hid}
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

    etiqueta = f"{'Ensayo de ' if ensayo else ''}Pedido DTC ({len(p.lineas)} líneas)"
    try:
        job = acciones.lanzar_python("fulfillment", etiqueta, [pedido_sap or entrega or p.descripcion or "pedido"], correr)
    except RuntimeError as e:
        if hid and nuevo:                            # no arrancó: no queda un registro de algo que no pasó
            _cerrar_historial(hid, False, str(e))
        raise HTTPException(409, str(e)) from e
    return {**job, "historial_id": hid}
