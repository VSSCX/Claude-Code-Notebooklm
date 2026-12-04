"""Mantiene al día, sin que nadie cargue nada, la Base de Medidas y la maestra de homologación que viven en la red.

Cada `ACTUALIZAR_BASES_MIN` minutos (10 por defecto) un proceso de fondo mira la fecha de los dos archivos y, solo si cambiaron,
los vuelve a leer:

* Base de Medidas: se importa a la plataforma igual que una carga manual (agrega los productos nuevos y actualiza los que
  cambiaron; no borra nada). El archivo manda: si un producto del archivo cambia, queda como dice el archivo.
* Maestra de homologación: se vuelve a leer completa.

Si la red no responde o el archivo no se puede leer, la plataforma sigue con lo último que tenía y deja el motivo a la vista.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from ..config import settings

log = logging.getLogger("plataforma")
_candado = threading.Lock()
_iniciado = False
_estado: dict = {
    "medidas": {"mtime": None, "revisada": "", "leida": "", "nuevos": 0, "actualizados": 0, "ignorados": 0, "ejemplos_ignorados": [], "error": ""},
    "maestra": {"revisada": "", "error": ""},
}


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sincronizar_medidas(forzar: bool = False) -> dict:
    """Lee la Base de Medidas de la red si cambió desde la última vez (o si se fuerza) y la importa. Devuelve el estado."""
    from ..db import SessionLocal
    from . import medidas as med_mod
    st = _estado["medidas"]
    st["revisada"] = _ahora()
    ruta = Path(settings.base_medidas) if settings.base_medidas else None
    if ruta is None:
        st["error"] = "No hay una ruta configurada para la Base de Medidas."
        return st
    try:
        mtime = ruta.stat().st_mtime
    except OSError as e:
        st["error"] = f"No se puede abrir la Base de Medidas en la red: {str(e)[:160]}"
        return st
    if not forzar and mtime == st["mtime"]:
        st["error"] = ""
        return st
    try:
        filas = med_mod.leer_archivo(ruta)
        if not filas:
            raise ValueError("no encontré la hoja «Base para carga» con sus encabezados")
        with SessionLocal() as s:
            r = med_mod.importar(s, filas)
            s.commit()
    except Exception as e:  # noqa: BLE001 - se sigue con lo último que había
        st["error"] = f"No se pudo leer la Base de Medidas: {str(e)[:160]}"
        log.warning(st["error"])
        return st
    st.update(mtime=mtime, leida=_ahora(), error="", nuevos=r.nuevos, actualizados=r.actualizados, ignorados=r.ignorados,
              ejemplos_ignorados=list(r.ejemplos_ignorados or []))
    if r.nuevos or r.actualizados:
        log.info("Base de Medidas al día desde la red: %s nuevos, %s actualizados", r.nuevos, r.actualizados)
    return st


def sincronizar_maestra(forzar: bool = False) -> dict:
    from . import maestra
    st = _estado["maestra"]
    st["revisada"] = _ahora()
    if forzar:
        maestra._estado["mtime"] = None             # se vuelve a leer aunque la fecha del archivo sea la misma
    info = maestra.refrescar()
    err = info.get("error", "")
    st["error"] = f"No se pudo leer la maestra de homologación en la red: {err}" if err else ""
    st["productos"] = info.get("productos", 0)
    return st


def actualizar(forzar: bool = False) -> dict:
    """Revisa las dos bases. Si ya hay una revisión en curso, no empieza otra y devuelve el estado."""
    if not _candado.acquire(blocking=False):
        return estado()
    try:
        sincronizar_medidas(forzar)
        sincronizar_maestra(forzar)
    finally:
        _candado.release()
    return estado()


def estado() -> dict:
    from . import maestra
    return {"cada_min": settings.actualizar_bases_min, "medidas": {**_estado["medidas"], "ruta": settings.base_medidas},
            "maestra": {**_estado["maestra"], "ruta": settings.maestra_homologacion, "productos": maestra.estado().get("productos", 0)}}


def _bucle():
    time.sleep(5)                                    # primero que abra la plataforma
    while True:
        try:
            actualizar()
        except Exception as e:  # noqa: BLE001
            log.warning("Falló la actualización de las bases: %s", e)
        time.sleep(max(settings.actualizar_bases_min, 1) * 60)


def iniciar() -> bool:
    """Arranca el proceso de fondo (una sola vez). No hace nada si el intervalo es 0."""
    global _iniciado
    if _iniciado or settings.actualizar_bases_min <= 0:
        return False
    _iniciado = True
    threading.Thread(target=_bucle, name="actualizar-bases", daemon=True).start()
    return True
