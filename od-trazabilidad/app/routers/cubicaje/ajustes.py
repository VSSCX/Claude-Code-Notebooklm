"""Ajustes a mano del cubicaje: lo que el analista deja en el visor 3D se guarda y las cargas de cada camión se rehacen de ahí."""
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ... import domain
from ...cubicaje import ajustes_manuales, vistas
from ...db import get_session
from ...models import Config
from ..comun import _clave_cubicaje
from ._comun import _commit, _datos_visor, _escribir_visor
from .libre import espacio_de
from .pedido import _nombre_visor_pedido

router = APIRouter()


def _visor_valido(body: dict) -> str:
    visor = body.get("visor")
    if not isinstance(visor, str) or not visor.strip():
        raise HTTPException(422, "Falta el visor ajustado.")
    try:
        d = json.loads(visor)
    except ValueError as e:
        raise HTTPException(422, "El visor ajustado no es válido.") from e
    if not isinstance(d, dict) or not d.get("camiones"):
        raise HTTPException(422, "El visor ajustado no trae camiones.")
    return visor


@router.post("/cubicaje/{numero}/ajustes")
def ajustar_cubicaje_de_pedido(numero: str, body: dict, s: Session = Depends(get_session)):
    """Guarda el visor ajustado a mano de un pedido y rehace sus cargas por camión (lo que usan las entregas y los Excel)."""
    visor = _visor_valido(body)
    c = s.get(Config, _clave_cubicaje(numero))
    if c is None:
        raise HTTPException(404, "Este pedido todavía no está cubicado.")
    doc = json.loads(c.valor)
    if doc.get("conjunto"):
        raise HTTPException(422, "Un cubicaje conjunto todavía no se puede ajustar a mano: las cargas se reparten entre varios pedidos.")
    nombre = _nombre_visor_pedido(numero, int(doc.get("suministro") or 1))
    try:
        ajustes_manuales.aplicar(doc, _datos_visor(f"{nombre}_datos"), visor)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    _escribir_visor(nombre, visor, doc)
    domain.guardar_config(s, _clave_cubicaje(numero), doc)
    domain.anotar_flujo(s, numero, cubicaje=domain.resumen_cubicaje(doc))
    _commit(s)
    doc["visor_json"] = visor
    return doc


def _completo_libre(s: Session, espacio: str = "libre"):
    """La carga completa del cubicador (documento y JSON del visor), o None si no se guardó (cubicaje anterior a esta versión)."""
    clave, nombre = espacio_de(espacio)
    c = s.get(Config, f"{clave}_completo")
    full = _datos_visor(f"{nombre}_completo")
    return (json.loads(c.valor), full) if c is not None and full else (None, "")


def _guardar_libre(s: Session, completo: dict, full_json: str, vista: str, n_pal: int, pallet_camion: bool, visor_visto: str = "",
                   espacio: str = "libre") -> dict:
    """Guarda la carga completa y deja lista la vista pedida (la que se ve en pantalla)."""
    from ...config import settings
    from ...cubicaje.visor import guardar_datos_visor
    clave, nombre = espacio_de(espacio)
    guardar_datos_visor(settings.visores_dir, f"{nombre}_completo", full_json)
    domain.guardar_config(s, f"{clave}_completo", completo)
    doc, visor = vistas.presentar(completo, full_json, vista, n_pal, pallet_camion)
    _escribir_visor(nombre, visor, doc)
    domain.guardar_config(s, clave, doc)
    _commit(s)
    doc["visor_json"] = visor_visto or visor        # lo que el visor mandó, tal cual: así no se recarga (ni pierde la selección) al guardar
    return doc


def ajustar_carga(body: dict, s: Session, espacio: str = "libre") -> dict:
    """Guarda lo que el analista dejó en el 3D del cubicador. Si miraba un solo pallet, sus cambios se vuelven a poner en su lugar
    del camión: al cambiar de vista siguen ahí."""
    visor = _visor_valido(body)
    clave, _ = espacio_de(espacio)
    c = s.get(Config, clave)
    doc = json.loads(c.valor) if c else {}
    if not doc.get("camiones"):
        raise HTTPException(404, "No hay un cubicaje que ajustar.")
    completo, full_ant = _completo_libre(s, espacio)
    if completo is None:
        raise HTTPException(422, "Este cubicaje se calculó antes de poder ajustarlo a mano: vuelve a cubicar y podrás mover las cajas.")
    vista = str(doc.get("vista") or "rampla")
    n_pal, camion = int(doc.get("pallet_visto") or 0), bool(doc.get("pallet_camion"))
    try:
        if vista == "pallet" and not camion:
            nuevo = vistas.fusionar_pallet(json.loads(full_ant), json.loads(visor), n_pal)
            full_nuevo = json.dumps(nuevo, separators=(",", ":"), ensure_ascii=False)
        else:
            full_nuevo = visor
        ajustes_manuales.aplicar(completo, full_ant, full_nuevo)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    return _guardar_libre(s, completo, full_nuevo, vista, n_pal, camion, visor, espacio)


@router.post("/cubicaje-libre/ajustes")
def ajustar_cubicaje_libre(body: dict, s: Session = Depends(get_session)):
    return ajustar_carga(body, s, "libre")


@router.post("/cubicaje-vev/ajustes")
def ajustar_cubicaje_vev(body: dict, s: Session = Depends(get_session)):
    return ajustar_carga(body, s, "vev")


GRUPO_VISTA = {"rampla": "rampla", "pallet": "rampla", "camion50": "camion50"}


@router.post("/cubicaje-libre/vista")
def cambiar_vista_libre(body: dict, s: Session = Depends(get_session)):
    """Cambia la vista (camión, camión 50, un pallet, otro pallet) de una carga con ajustes a mano SIN volver a cubicar: se muestra
    la misma carga, tal como quedó. Si esa vista exige armar la carga de otra manera, lo dice y no toca nada."""
    completo, full = _completo_libre(s)
    if completo is None or not completo.get("ajustado"):
        raise HTTPException(409, "Esta carga no tiene ajustes a mano: la vista se arma cubicando.")
    vista = str(body.get("vista") or "rampla").strip().lower()
    if vista not in GRUPO_VISTA:
        raise HTTPException(422, "Vista no válida.")
    base = str(completo.get("vista_base") or "rampla")
    if GRUPO_VISTA[vista] != GRUPO_VISTA.get(base, "rampla"):
        raise HTTPException(422, "Esta carga tiene ajustes a mano y se armó para otro tipo de camión: para verla así hay que volver a la sugerencia "
                                 "(se pierden los ajustes).")
    if vista == "pallet" and not vistas.pallets_con_cajas(json.loads(full)):
        raise HTTPException(422, "Esta carga ajustada no tiene pallets (va a piso): para ver un pallet hay que volver a la sugerencia.")
    return _guardar_libre(s, completo, full, vista, int(body.get("pallet_n") or 0), bool(body.get("pallet_camion")))
