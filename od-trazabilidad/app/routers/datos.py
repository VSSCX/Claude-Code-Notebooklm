"""Clientes, sesión, respaldos y estado del sistema."""
import json as _json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import domain
from ..config import settings
from ..db import get_session
from ..integrations import bases, clientes as cli_mod, maestra, medidas as med_mod
from .comun import _commit







router = APIRouter()

@router.get("/salud")
def salud(s: Session = Depends(get_session)):
    from ..integrations import base_medidas
    return {"ok": True, "maestra": maestra.estado(), "base_medidas": base_medidas.estado(),
            "medidas_cargadas": med_mod.estado(s)}


@router.get("/bases-red/estado")
def estado_bases_de_la_red(s: Session = Depends(get_session)):
    """Cómo van la Base de Medidas y la maestra que se leen de la red."""
    from ..integrations import actualizador
    return {**actualizador.estado(), "productos_medidas": med_mod.estado(s)["productos"]}


@router.post("/bases-red/actualizar")
def actualizar_bases_de_la_red(s: Session = Depends(get_session)):
    """Lee ahora las dos bases de la red, sin esperar la revisión automática."""
    from ..integrations import actualizador
    actualizador.actualizar(forzar=True)
    return {**actualizador.estado(), "productos_medidas": med_mod.estado(s)["productos"]}


@router.get("/version")
def version(s: Session = Depends(get_session)):
    return {"version": domain.version(s)}


@router.put("/config/{clave}")
def put_config(clave: str, body: dict, s: Session = Depends(get_session)):
    domain.guardar_config(s, clave, body)
    _commit(s)
    return body


@router.get("/conexion")
def get_conexion(s: Session = Depends(get_session)):
    """Datos de conexión a SQL Server de esta instalación. La clave nunca se devuelve."""
    from ..integrations import bases
    from ..models import Config
    c = s.get(Config, bases.CLAVE_CONFIG)
    d = _json.loads(c.valor) if c else {}
    desde_env = not d.get("url") and bool(settings.bases_url)
    return {"url": d.get("url") or (settings.bases_url if desde_env else ""),
            "usuario": d.get("usuario") or (settings.bases_usuario if desde_env else ""),
            "tiene_clave": bool(d.get("clave") or (settings.bases_clave if desde_env else "")),
            "desde_env": desde_env}


@router.put("/conexion")
def put_conexion(body: dict, s: Session = Depends(get_session)):
    """Guarda servidor, usuario y clave. Queda solo en la base local de este equipo."""
    from ..integrations import bases
    from ..models import Config
    c = s.get(Config, bases.CLAVE_CONFIG)
    antes = _json.loads(c.valor) if c else {}
    datos = {"url": str(body.get("url", "")).strip(),
             "usuario": str(body.get("usuario", "")).strip(),
             # si el campo va vacío se conserva la clave anterior: no se borra sin querer
             "clave": str(body.get("clave", "")) or antes.get("clave", "")}
    if not datos["usuario"]:
        datos["clave"] = ""                     # con cuenta de Windows no hace falta clave
    domain.guardar_config(s, bases.CLAVE_CONFIG, datos)
    _commit(s)
    bases.usar_conexion(datos)
    return {"ok": True, "tiene_clave": bool(datos["clave"])}


@router.post("/conexion/probar")
def probar_conexion():
    """Intenta conectarse y dice si las credenciales sirven."""
    from ..integrations import bases
    return bases.probar()


@router.get("/respaldos")
def get_respaldos():
    from ..respaldo import listar
    return {"copias": listar()}


@router.post("/respaldos")
def hacer_respaldo():
    from ..respaldo import copiar
    r = copiar("manual")
    if not r.get("ok"):
        raise HTTPException(422, r.get("motivo", "No se pudo respaldar."))
    return r


@router.get("/clientes")
def get_clientes(s: Session = Depends(get_session)):
    filas = [cli_mod.doc(c) for c in cli_mod.todos(s)]
    _commit(s)
    return {"filas": filas}


@router.put("/clientes/{nombre}")
def put_cliente(nombre: str, body: dict, s: Session = Depends(get_session)):
    try:
        c = cli_mod.guardar(s, {**body, "nombre": nombre})
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    _commit(s)
    return cli_mod.doc(c)


@router.post("/bases/actualizar")
def actualizar_bases():
    """Vuelve a consultar el plan de ventas y los saldos en SQL Server (lo que hacía "Actualizar bases" en Excel)."""
    bases.limpiar_cache()
    try:
        bases.disponibilidad()
        return {"ok": True, "mensaje": "Bases actualizadas."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "mensaje": str(e)[:300]}
