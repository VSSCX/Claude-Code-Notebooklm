"""Cubicador libre: carga armada a mano, sin pedido ni SAP."""
import copy
import json
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ... import domain
from ...db import get_session
from ...integrations import clientes as cli_mod
from ...integrations import kits as kits_mod
from ...integrations import medidas as med_mod
from ..comun import _aplicar_ajustes, _calefones_de, _clave_analisis, camiones_defecto, camiones_vista
from ...cubicaje import resumen as resumen_carga
from ...cubicaje import vistas
from ._comun import (
    _commit,
    caja_master_defecto,
    _datos_visor,
    _faltantes_de,
    _lineas_sin_kits,
    _visor_vivo,
    _xlsx_faltantes,
)

router = APIRouter()


@router.get("/cubicaje-libre/faltantes.xlsx")
def faltantes_libre(s: Session = Depends(get_session)):
    import json as _json

    from ...models import Config
    c = s.get(Config, "cubicaje_libre")
    lineas = (_json.loads(c.valor).get("lineas") if c else None) or []
    conocidos = {m[0].lower() for m in med_mod.filas_para_cubicaje(s)}
    faltantes = _faltantes_de(lineas, lambda sku: sku.lower() in conocidos)
    if not faltantes:
        raise HTTPException(404, "Todos los productos de la carga tienen medidas.")
    return _xlsx_faltantes(faltantes, "medidas_faltantes.xlsx")


@router.get("/cubicaje-libre")
def get_cubicaje_libre(s: Session = Depends(get_session)):
    return carga_guardada(s, "libre")


def carga_guardada(s: Session, espacio: str = "libre") -> dict:
    """La última carga cubicada de un espacio (cubicador libre o VeV), con su visor listo para abrirse."""
    import json as _json

    from ...models import Config
    clave_doc, nombre_visor = ESPACIOS[espacio]
    c = s.get(Config, clave_doc)
    doc = _json.loads(c.valor) if c else {"lineas": [], "cliente": "", "modo": "MDA", "vista": "rampla"}
    if doc.get("camiones") and "carga_por_camion" not in doc:
        resumen_carga.anotar(doc)             # cubicajes guardados antes de que existiera el resumen
    doc["visor_vivo"] = _visor_vivo()        # la página abre el visor antes del primer cálculo
    if doc["visor_vivo"] and doc.get("lineas"):
        doc["visor_json"] = _datos_visor(f"{nombre_visor}_datos")
        resumen_carga.completar_kilos(doc)
    return doc


@router.post("/cubicaje-libre/desde-pedido")
def cubicaje_desde_pedido(body: dict, s: Session = Depends(get_session)):
    """Trae al cubicador las líneas de un pedido ya analizado, para editarlas a mano."""
    import json as _json

    from ...models import Config
    numero = str(body.get("pedido", "")).strip()
    if not numero:
        raise HTTPException(422, "Falta el número de pedido.")
    ca = s.get(Config, _clave_analisis(numero))
    if ca is None:
        raise HTTPException(422, f"El pedido {numero} no está analizado. Analízalo en la pestaña "
                                 f"Pedidos y vuelve acá.")
    an = _json.loads(ca.valor)
    lineas = [{"sku": f["sku"], "qty": f["carga"]} for f in an["resultado"]["filas"]
              if (f.get("carga") or 0) > 0]
    if not lineas:
        raise HTTPException(422, "El análisis de ese pedido no tiene carga.")
    return cubicaje_libre({"lineas": lineas, "cliente": an.get("cliente", ""),
                           "modo": body.get("modo") or "MDA", "vista": body.get("vista") or "rampla",
                           "caja_master": body.get("caja_master") or "", "pedido": numero}, s)


def _olvidar_completo(s: Session, clave_doc: str = "cubicaje_libre") -> None:
    """Si la carga completa guardada ya no corresponde a lo calculado, se descarta."""
    from ...models import Config
    c = s.get(Config, f"{clave_doc}_completo")
    if c is not None:
        s.delete(c)


def _reubicar(p, dx: float, dy: float, dz: float):
    """Copia una colocación moviéndola al origen del pallet."""
    from dataclasses import replace
    return replace(p, container=1, x=p.x - dx, y=p.y - dy, z=max(p.z - dz, 0.0))


def _merge_resultados(partes: list, pallet: list) -> dict:
    """Une varios cubicajes (los fijados a un camión y el resto) renumerando camiones."""
    camiones, filas, filas04, pallets, placed, avisos = [], [], [], [], [], []
    sin_medidas, sin_ubicar = [], {}
    for r in partes:
        off_cam = len(camiones)
        off_pal = len(pallets)
        for c in r.camiones:
            camiones.append({"numero": c.numero + off_cam, "tipo": c.tipo, "L": c.L, "w": c.w,
                             "h": c.h, "vol_m3": c.vol_m3})
        for f in r.filas03:
            d = dict(f.__dict__)
            d["camion"] += off_cam
            filas.append(d)
        for f in r.filas04:
            d = dict(f.__dict__)
            d["vehiculo"] += off_cam
            d["pallet"] = d["pallet"] + off_pal if d["pallet"] else 0
            filas04.append(d)
        for pl in r.pallets:
            d = dict(pl)
            d["numero"] += off_pal
            d["vehiculo"] += off_cam
            pallets.append(d)
        for p in r.placed:
            p.container += off_cam
            if p.pallet:
                p.pallet += off_pal
            placed.append(p)
        avisos += r.avisos
        sin_medidas += r.sin_medidas
        sin_ubicar.update(r.sin_ubicar)
    return {"camiones": camiones, "filas": filas, "filas04": filas04, "pallets_detalle": pallets,
            "placed": placed, "avisos": avisos, "sin_medidas": sin_medidas,
            "sin_ubicar": sin_ubicar, "pallet": list(pallet),
            "unidades": sum(f["unidades"] for f in (filas04 or filas))}


def _reparto_por_grupos(grupos: list) -> list:
    """Cada grupo es un bloque, en orden numérico; lo que no trae grupo va al final."""
    from ...cubicaje.mda_predist import FilaPredist
    numeros = sorted({int(x.get("grupo") or 0) for x in grupos if int(x.get("grupo") or 0) > 0})
    ancho = len(str(numeros[-1])) if numeros else 1       # con ceros a la izquierda "GRUPO 02" ordena antes que "GRUPO 10"
    def etiqueta(g):
        return f"GRUPO {g:0{max(ancho, 2)}d}" if g else "SIN GRUPO"
    orden = sorted(grupos, key=lambda x: (int(x.get("grupo") or 0) or 10 ** 9))
    return [FilaPredist(sucursal=etiqueta(int(x.get("grupo") or 0)), sku=domain.norm_sku(x.get("sku")),
                        unidades=float(x.get("qty") or 0)) for x in orden]


def _avisos_reparto(lineas: list, pre: list) -> list[str]:
    """Reglas del predistribuido: la carga de cada SKU es el tope del reparto, y lo que no tiene sucursal no se carga."""
    carga: dict[str, float] = {}
    for l in lineas:
        sku = domain.norm_sku(l.get("sku"))
        carga[sku] = carga.get(sku, 0) + float(l.get("qty") or 0)
    repartido: dict[str, float] = {}
    for f in pre:
        repartido[f.sku] = repartido.get(f.sku, 0) + f.unidades
    sobran = {k: carga[k] - v for k, v in repartido.items() if k in carga and v < carga[k]}
    pasan = {k: v - carga.get(k, 0) for k, v in repartido.items() if v > carga.get(k, 0)}
    sin_reparto = {k: v for k, v in carga.items() if k not in repartido and v > 0}
    av = []
    if pasan:
        av.append("El reparto supera la carga en " + ", ".join(f"{k} (+{v:g})" for k, v in list(pasan.items())[:6])
                  + ": se recorta en el orden del archivo (las últimas sucursales quedan cortas).")
    if sobran or sin_reparto:
        resto = {**sobran, **sin_reparto}
        av.append("Sin sucursal asignada, no se cargan: " + ", ".join(f"{k} ({v:g} un.)" for k, v in list(resto.items())[:6])
                  + (" …" if len(resto) > 6 else ""))
    return av


ESPACIOS = {"libre": ("cubicaje_libre", "libre"), "vev": ("cubicaje_vev", "vev")}      # espacio -> (clave guardada, nombre de sus archivos del visor)


def espacio_de(espacio: str) -> tuple[str, str]:
    """(clave guardada, nombre de los archivos del visor) de un espacio. Cada pedido de Fulfillment («ff:<id>») tiene el suyo, así
    sus cubicajes no pisan el del cubicador libre ni se pisan entre sí."""
    if espacio.startswith("ff:"):
        ident = "".join(ch for ch in espacio[3:] if ch.isalnum())[:24] or "x"
        return f"cubicaje_ff_{ident}", f"ff_{ident}"
    return ESPACIOS[espacio]


@router.post("/cubicaje-libre")
def cubicaje_libre(body: dict, s: Session = Depends(get_session)):
    return cubicar_carga(body, s, "libre")


def cubicar_carga(body: dict, s: Session, espacio: str = "libre"):
    """Cubica una carga armada a mano: sin pedido, sin SAP. El cubicador libre y el cubicador VeV usan lo mismo, cada uno con su carga guardada.

    Con reparto por sucursal (predistribuido), las unidades por SKU son el tope de carga.
    """
    clave_doc, nombre_visor = espacio_de(espacio)
    es_vev = espacio == "vev"
    from datetime import date as _date

    from ...cubicaje.datos import cargar_cache_dims, leer_camiones
    from ...cubicaje.mda import Posicion
    from ...cubicaje.mda_predist import FilaPredist
    from ...cubicaje.motor import Entrada, ModoNoPortado, segmentar
    from ...cubicaje.visor import construir_json, restricciones_visor

    cliente = str(body.get("cliente") or "").strip().upper()
    from ...cubicaje.motor import resolver_destino
    piso_elegido = str(body.get("piso_pallet") or "")
    modo_elegido = str(body.get("modo") or "MDA").strip().upper()        # lo que eligió el usuario, antes de Destino y de la vista
    modo = resolver_destino(str(body.get("modo") or "MDA").strip().upper(), body.get("destino"))
    vista = str(body.get("vista") or "rampla").strip().lower()
    if es_vev:                                   # VeV: siempre MDA (a piso), en rampla o camión 50
        modo, modo_elegido, vista = "MDA", "MDA", ("camion50" if vista == "camion50" else "rampla")
        body = {**body, "modo": "MDA", "piso_pallet": "", "destino": "", "predistribuido": [], "grupos": [], "por_producto": False, "pedido": "VeV"}
        piso_elegido = ""
    lineas = [x for x in (body.get("lineas") or []) if str(x.get("sku", "")).strip()]

    ajustes = _aplicar_ajustes(s)
    regla = cli_mod.buscar(s, cliente) if cliente else None
    pallet = tuple(cli_mod.doc(regla)["pallet"]) if regla else (120.0, 100.0, 140.0)
    flujo = cli_mod.flujo_falabella(cliente, body.get("flujo"))
    if flujo == "OTRO":
        pallet = cli_mod.PALLET_OTRO_FALA
    mezcla = bool(body.get("mix")) and not (regla and regla.pallet_por_producto)       # Falabella y Easy no mezclan dentro del pallet
    med_filas = med_mod.filas_para_cubicaje(s)
    if not med_filas:
        raise HTTPException(422, "No hay Base de Medidas cargada: impórtala en SAP y archivos.")
    cache = cargar_cache_dims(med_filas)

    if vista == "pallet":
        # Un pallet solo: se cubica normal (en pallets) y después se muestra uno.
        # En MDA no existen pallets, así que para esta vista se usa el motor de pallets.
        body = {**body, "piso_pallet": ""}          # ver un pallet exige pallets: "a piso" no aplica
        if "SDA" not in modo:
            modo = "SDA PREDISTRIBUIDO" if "PREDISTRIBUIDO" in modo else "SDA STOCK"
            # los modos SDA exigen indicar caja master: si no viene, va con caja master (lo habitual en SDA)
            if not str(body.get("caja_master") or "").strip():
                body = {**body, "caja_master": "CON CAJA MASTER"}
        camiones = leer_camiones([list(camiones_vista(s)["rampla"])])
    elif vista == "camion50":
        camiones = leer_camiones([list(camiones_vista(s)["camion50"])])
    elif es_vev:                                 # VeV: el camión que se eligió, sin mezclar con otros tipos
        camiones = leer_camiones([list(camiones_vista(s)["rampla"])])
    else:
        # Con la rampla elegida se cubica como en un pedido: ramplas mientras haga falta y un camión 50 para lo que sobra
        camiones = leer_camiones(camiones_defecto(s))

    kits = kits_mod.definiciones(s)
    posiciones = []
    desconocidos = []

    def pedido_de(l: dict) -> str:
        """VeV: cada plantilla es un grupo y el grupo viaja como «pedido»; así el motor lo trata como un bloque. Sin grupo, todo es uno solo."""
        return (str(l.get("grupo") or "").strip() or "VeV") if es_vev else str(body.get("pedido") or "LIBRE")
    def fila_de(l: dict, i: int) -> int:
        """La fila de la plantilla (cada una es una entrega): así se sabe a qué equipo fue cada una. Sin fila propia, el orden en la lista."""
        try:
            return int(l.get("fila")) if l.get("fila") not in (None, "") else i + 1
        except (TypeError, ValueError):
            return i + 1

    def zona_de(l: dict) -> str:
        """VeV: la zona geográfica de la línea (Z1, Z4P...); en el resto de los cubicadores no existe."""
        return str(l.get("zona") or "").strip().upper() if es_vev else ""
    lineas_calc = lineas
    if es_vev and not any(str(l.get("zona") or "").strip() for l in lineas):
        # VeV sin zonas: las filas repetidas de un producto se suman (un solo bloque por producto); con zonas cada fila viaja con su entrega
        suma: dict = {}
        for l in lineas:
            k = (domain.norm_sku(l.get("sku")).lower(), str(l.get("grupo") or ""))
            if k in suma:
                suma[k] = {**suma[k], "qty": float(suma[k].get("qty") or 0) + float(l.get("qty") or 0)}
            else:
                suma[k] = dict(l)
        lineas_calc = list(suma.values())
    for i, l in enumerate(lineas_calc):
        sku = domain.norm_sku(l.get("sku"))
        d = cache.get(sku.lower())
        if d is None and sku in kits:                       # un kit se cubica con las medidas de sus componentes
            faltan_k = [c for c, _ in kits[sku].componentes if cache.get(c.lower()) is None]
            if faltan_k:
                desconocidos += [c for c in faltan_k if c not in desconocidos]
            else:
                posiciones.append(Posicion(sku=sku, desc=kits[sku].desc or sku, carga=float(l.get("qty") or 0),
                                           pedido=pedido_de(l), fila=fila_de(l, i), zona=zona_de(l)))
            continue
        if d is None:
            desconocidos.append(sku)
            continue
        posiciones.append(
            Posicion(sku=sku, desc=d.desc or sku, carga=float(l.get("qty") or 0),
                     pedido=pedido_de(l), fila=fila_de(l, i), zona=zona_de(l)))

    pre = [FilaPredist(sucursal=str(x.get("sucursal", "")).strip().upper(),
                       sku=domain.norm_sku(x.get("sku")), unidades=float(x.get("qty") or 0))
           for x in (body.get("predistribuido") or [])
           if cache.get(domain.norm_sku(x.get("sku")).lower()) is not None
           or domain.norm_sku(x.get("sku")) in kits]      # sin medidas no se reparte

    # Grupos de carga: el 1 va al fondo y cada grupo empieza donde terminó el anterior. Es el mismo mecanismo
    # de bloques de un predistribuido, con el grupo en lugar de la sucursal.
    grupos = [x for x in (body.get("grupos") or []) if cache.get(domain.norm_sku(x.get("sku")).lower()) is not None
              or domain.norm_sku(x.get("sku")) in kits]
    por_grupos = bool(grupos) and not pre and str(body.get("destino") or "").upper() != "STOCK"
    if por_grupos:
        pre = _reparto_por_grupos(grupos)
        if "PREDISTRIBUIDO" not in modo:
            modo = "SDA PREDISTRIBUIDO" if "SDA" in modo else "MDA PREDISTRIBUIDO"

    caja_efectiva = caja_master_defecto(body, regla, modo)
    partes = []
    if posiciones:
        entrada = Entrada(cliente=cliente or "SIN CLIENTE", modo=modo, posiciones=posiciones,
                          pedidos=(list(dict.fromkeys(p.pedido for p in posiciones)) if es_vev else [str(body.get("pedido") or "LIBRE")]), medidas=cache,
                          camiones=camiones,
                          # SDA va con caja master salvo que se indique lo contrario
                          caja_master=caja_efectiva,
                          piso_pallet=str(body.get("piso_pallet") or ""),
                          mezclar_pallets=mezcla,
                          mda_por_producto=bool(body.get("por_producto")), vev=es_vev,
                          calefones=_calefones_de(cliente, s), predistribuido=pre, pallet=pallet,
                          hibrido=regla.hibrido if regla else None,
                          pallet_por_producto=bool(regla.pallet_por_producto) if regla else False,
                          orientacion_pallet=ajustes["orientacion_pallet"],
                          capacidad_pallet=ajustes.get("capacidad_pallet", "geometria"),
                          kits=kits, kits_mezclar=bool(ajustes.get("kits_mezclar")),
                          orden_zonas=[str(z) for z in (body.get("orden_zonas") or [])] if es_vev else [])
        try:
            r = segmentar(entrada)
            if vista == "rampla" and r.camiones and not any("rampla" in c.tipo.lower() for c in r.camiones):
                # una carga que cabe en un camión 50 con «Rampla 53» elegida va en una rampla, como se pidió; el camión 50 es solo para lo que sobra
                entrada.camiones = leer_camiones([list(camiones_vista(s)["rampla"])])
                r = segmentar(entrada)
            partes.append(r)
        except (ModoNoPortado, ValueError) as e:
            raise HTTPException(422, str(e)) from e

    grupos_vev = [g for r in partes for g in r.grupos]
    equipos_vev = [e for r in partes for e in r.equipos]
    base = _merge_resultados(partes, list(pallet)) if partes else {
        "camiones": [], "filas": [], "filas04": [], "pallets_detalle": [], "placed": [],
        "avisos": [], "sin_medidas": [], "sin_ubicar": {}, "pallet": list(pallet), "unidades": 0}
    placed = base.pop("placed")
    from ...cubicaje.mda import cod_zona
    from ...cubicaje.visor import PALETA, asignar_letras, color_de_zona, orden_de_carga
    from ...cubicaje.visor import letra as _letra
    # La letra y el color son los mismos que dibuja el visor: se asignan por orden de carga
    orden, n = {}, 0
    skus_carga = {domain.norm_sku(x.get("sku")) for x in lineas}
    if es_vev and any(pl.zona for pl in placed):
        # con zonas: el código de cada línea es «SKU@zona», y las letras arrancan en la A dentro de cada zona (las del primer camión en que va)
        for (_c, cod), v in sorted(asignar_letras(placed, True).items()):
            orden.setdefault(cod, v)
    else:
        for c in sorted({pl.container for pl in placed}):
            for cod0 in orden_de_carga(placed, c, es_vev):          # camión por camión, lo que se carga primero lleva la A
                # la caja master (C + sku) se muestra con la letra de su producto
                cod = cod0[1:] if cod0.startswith("C") and cod0[1:] in skus_carga else cod0
                if cod not in orden:
                    orden[cod] = (_letra(n), PALETA[n % len(PALETA)])
                    n += 1
    detalle = {}
    siguiente = len(orden)          # los productos sin colocar siguen la serie: no repiten letra ni color
    for l in lineas:
        sku = domain.norm_sku(l.get("sku"))
        zona_l = zona_de(l)
        clave = cod_zona(sku, zona_l)         # con zonas, la misma línea en otra zona es otro producto (letra y color propios)
        d = cache.get(sku.lower())
        if d is None and sku in kits:
            # un kit se muestra con sus cajas: cada componente con su letra y su color, los mismos que dibuja el visor
            comps = []
            for c, q in kits[sku].componentes:
                cc = cod_zona(c, zona_l)
                if cc not in orden:
                    orden[cc] = (_letra(siguiente), color_de_zona(zona_l) if zona_l else PALETA[siguiente % len(PALETA)])
                    siguiente += 1
                dc = cache.get(c.lower())
                comps.append({"sku": c, "cantidad": q, "descripcion": (dc.desc if dc else "") or c,
                              "medidas": f"{dc.L:g} × {dc.w:g} × {dc.h:g} cm" if dc else "",
                              "largo": dc.L if dc else 0, "ancho": dc.w if dc else 0, "alto": dc.h if dc else 0,
                              "peso": dc.peso if dc else 0, "apilable": dc.apilable if dc else None,
                              "letra": orden[cc][0], "color": orden[cc][1]})
            n = sum(x["cantidad"] for x in comps)
            detalle[clave] = {"kit": True, "componentes": comps, "piezas": 1, "master": False, "caja": 0,
                            "descripcion": kits[sku].desc or sku, "medidas": f"Kit de {n} caja{'s' if n != 1 else ''}",
                            "peso": sum((x["peso"] or 0) * x["cantidad"] for x in comps),
                            "letra": comps[0]["letra"] if comps else "", "color": comps[0]["color"] if comps else ""}
            continue
        if clave not in orden:
            orden[clave] = (_letra(siguiente), color_de_zona(zona_l) if zona_l else PALETA[siguiente % len(PALETA)])
            siguiente += 1
        letra, color = orden[clave]
        if d is not None:
            dc = cache.get(("c" + sku).lower())
            # caja master: C + el SKU del producto suelto (o una "C…" con varias piezas)
            es_master = sku[:1] in ("C", "c") and (cache.get(sku[1:].lower()) is not None or int(d.piezas or 1) > 1)
            detalle[clave] = {"piezas": int(d.piezas or 1), "master": es_master,
                            "caja": int(dc.piezas or 1) if dc is not None else 0,
                            "descripcion": d.desc or sku,
                            "medidas": f"{d.L:g} × {d.w:g} × {d.h:g} cm",
                            "largo": d.L, "ancho": d.w, "alto": d.h,
                            "apilable": d.apilable, "peso": d.peso,
                            "letra": letra, "color": color}
    doc = {**base, "vev": es_vev, "cliente": cliente, "modo": modo_elegido, "vista": vista, "lineas": lineas,
           "orden_zonas": [str(z) for z in (body.get("orden_zonas") or [])] if es_vev else [],
           "detalle_lineas": detalle,
           "caja_master": caja_efectiva, "piso_pallet": piso_elegido, "mezclar_pallets": mezcla, "mda_por_producto": bool(body.get("por_producto")),
           "flujo": flujo,
           "predistribuido": body.get("predistribuido") or [], "pedido": body.get("pedido") or "",
           "destino": str(body.get("destino") or ""),
           "generado": _date.today().isoformat(), "ajustes": ajustes,
           "desconocidos": desconocidos, "modo_usado": modo,
           "faltantes": _faltantes_de(_lineas_sin_kits([(x.get("sku"), x.get("qty") or 0) for x in lineas], kits),
                                      lambda sku: cache.get(sku.lower()) is not None)}

    # Las cajas master cuentan como un bulto con varias unidades: 10 cajas de 4 = 40 unidades en 10 bultos.
    # El motor coloca cajas; aquí las unidades de cada fila y el total se llevan a unidades de producto.
    por_caja = {k: v["piezas"] for k, v in detalle.items() if v.get("master") and v["piezas"] > 1}
    if por_caja:
        for lista in (doc.get("filas") or [], doc.get("filas04") or []):
            for f in lista:
                m = por_caja.get(str(f.get("sku")))
                if m:
                    f["bultos"] = f.get("bultos") or f["unidades"]
                    f["unidades"] = f["unidades"] * m
        doc["unidades"] = sum(f["unidades"] for f in (doc.get("filas04") or doc.get("filas") or []))
    doc["por_caja_master"] = por_caja
    doc["equipos"] = equipos_vev                                 # VeV por zonas: cada camión con sus zonas y las filas de la plantilla que lleva
    doc["grupos_vev"] = grupos_vev                               # VeV con varios grupos: dónde quedó cada uno, o por qué no cupo
    resumen_carga.anotar(doc, placed)                            # unidades, bultos y kilos por camión y por pallet
    if "PREDISTRIBUIDO" in modo and pre:
        doc["avisos"] = list(doc.get("avisos") or []) + _avisos_reparto(lineas, pre)
    if por_grupos:
        n_grupos = len({x.sucursal for x in pre})
        doc["avisos"] = [f"Cubicado en {n_grupos} grupos: el primero va al fondo y cada grupo empieza donde terminó el anterior."
                         + (" En pallets, cada grupo arma sus pallets." if "SDA" in modo and not piso_elegido == "PISO" else ""),
                         *(doc.get("avisos") or [])]
    doc["grupos"] = body.get("grupos") or []

    try:
        from pathlib import Path as _Path

        from ...config import settings as _st
        from ...cubicaje.mda import Camion as _Cam
        from ...cubicaje.sda import TARIMA
        from ...cubicaje.visor import (
            asegurar_visor_vivo,
            guardar_datos_visor,
            html_visor,
            preparar_carpeta,
        )
        carpeta = Path(_st.visores_dir)
        preparar_carpeta(carpeta, _st.visor_assets)
        pallets_visor = doc["pallets_detalle"]
        if vista == "pallet":
            todos = sorted({p.pallet for p in placed if p.pallet})
            n_pal = int(body.get("pallet_n") or (todos[0] if todos else 0))
            if n_pal not in todos:
                n_pal = todos[0] if todos else 0
            geo = next((x for x in doc["pallets_detalle"] if x["numero"] == n_pal), None)
            doc["pallet_visto"] = n_pal
            doc["pallets_disponibles"] = todos
            doc["pallet_camion"] = bool(body.get("pallet_camion"))
            doc["pallet_vehiculo"] = (geo or {}).get("vehiculo", 0)       # camión donde va el pallet elegido
            doc["pallet_resumen"] = next(({"unidades": pp.get("unidades", 0), "bultos": pp.get("bultos", 0), "kilos": pp.get("kilos", 0)}
                                          for cc in doc.get("carga_por_camion") or [] for pp in cc.get("pallets") or []
                                          if pp.get("pallet") == n_pal), None)      # lo que lleva ESE pallet, no toda la carga
        # La carga completa (camiones y pallets) se guarda aparte: es la que manda, y la vista de un pallet es solo una forma de mirarla.
        cams_full = [_Cam(numero=c["numero"], tipo=c["tipo"], L=c["L"], w=c["w"], h=c["h"]) for c in doc["camiones"]]
        if not cams_full:
            b0 = max(camiones, key=lambda b: b.vol_m3)
            cams_full = [_Cam(numero=1, tipo=b0.tipo, L=b0.L, w=b0.w, h=b0.h)]
        por_caja_visor = {**{k: v for x in partes for k, v in x.por_caja.items()}, **por_caja}
        json_completo = construir_json(placed, cams_full, es_sda=bool(pallets_visor), pallets=pallets_visor, modo=modo, por_caja=por_caja_visor,
                                       secuencia=es_vev, restricciones=restricciones_visor(placed, cache))
        if es_vev:                                           # la indicación para el operador: qué bloque va al fondo y cuál a la puerta
            completo = json.loads(json_completo)
            doc["orden_carga"] = vistas.orden_carga(completo)
            doc["grupos_carga"] = vistas.grupos_carga(completo)
        doc_completo = copy.deepcopy(doc)
        doc_completo["vista_base"] = vista
        if vista == "pallet" and not body.get("pallet_camion"):
            # Se aísla el pallet elegido: sus cajas se mueven al origen y se dibuja su tarima
            dx = geo["x"] if geo else 0.0
            dy = geo["y"] if geo else 0.0
            # Se mueven al origen en X e Y, pero la altura se conserva: las cajas van
            # apoyadas sobre la tarima, no atravesándola.
            placed = [_reubicar(p, dx, dy, 0.0) for p in placed if p.pallet == n_pal]
            cams = [_Cam(numero=1, tipo=f"Pallet {n_pal}", L=pallet[1], w=pallet[0],
                         h=pallet[2] + TARIMA)]
            pallets_visor = [{"numero": n_pal, "vehiculo": 1, "x": 0.0, "y": 0.0,
                              "dl": pallet[1], "dw": pallet[0],
                              "tipo": (geo or {}).get("tipo", ""),
                              "sucursal": (geo or {}).get("sucursal", "")}]
            if n_pal:
                doc["camiones"] = [{"numero": n_pal, "tipo": "Pallet", "L": pallet[1],
                                    "w": pallet[0], "h": pallet[2],
                                    "vol_m3": pallet[0] * pallet[1] * pallet[2] / 1_000_000}]
                dentro = [f for f in doc["filas04"] if f.get("pallet") == n_pal]
                vol = pallet[0] * pallet[1] * pallet[2] / 1_000_000 or 1
                usado = sum(p.volM3 for p in placed)      # lo que ocupan sus cajas
                doc["filas"] = [{**f, "camion": n_pal, "tipo_camion": "Pallet",
                                 "cap_m3": round(vol, 2), "ocup_linea": usado / vol,
                                 "ocup_acum": usado / vol,
                                 "libre_m3": 0, "pedido": "", "pedidos_camion": "",
                                 "tipo_carga": f.get("tipo", ""), "descripcion": f["descripcion"],
                                 "sku": f["sku"], "unidades": f["unidades"],
                                 "fila_origen": 0, "sucursal": f.get("sucursal", "")}
                                for f in dentro]
        else:
            base_cam = max(camiones, key=lambda b: b.vol_m3)           # sin carga se muestra el vehículo más grande de la vista
            cams = ([_Cam(numero=c["numero"], tipo=c["tipo"], L=c["L"], w=c["w"], h=c["h"])
                     for c in doc["camiones"]] or
                    [_Cam(numero=1, tipo=base_cam.tipo, L=base_cam.L, w=base_cam.w, h=base_cam.h)])
        plantilla = _Path(_st.plantilla_visor).read_text(encoding="utf-8")
        datos_visor = construir_json(placed, cams, es_sda=bool(pallets_visor), pallets=pallets_visor, modo=modo,
                                    por_caja=por_caja_visor, secuencia=es_vev, restricciones=restricciones_visor(placed, cache))
        html = html_visor(plantilla, datos_visor)
        for viejo in carpeta.glob(f"{nombre_visor}_*.html"):
            viejo.unlink(missing_ok=True)
        nombre_fs = f"{nombre_visor}_{uuid.uuid4().hex[:8]}.html"
        (carpeta / nombre_fs).write_text(html, encoding="utf-8")
        doc["visor"] = f"/visor/{nombre_fs}"
        doc["visor_vivo"] = asegurar_visor_vivo(carpeta, plantilla)
        guardar_datos_visor(carpeta, f"{nombre_visor}_datos", datos_visor)
        guardar_datos_visor(carpeta, f"{nombre_visor}_completo", json_completo)
        domain.guardar_config(s, f"{clave_doc}_completo", doc_completo)
    except Exception as e:  # noqa: BLE001
        _olvidar_completo(s, clave_doc)
        doc["visor"] = ""
        doc["avisos"] = list(doc["avisos"]) + [f"No se pudo generar el visor: {str(e)[:150]}"]

    domain.guardar_config(s, clave_doc, doc)                    # sin visor_json: va en su archivo
    _commit(s)
    if doc.get("visor_vivo"):
        doc["visor_json"] = datos_visor
    return doc
