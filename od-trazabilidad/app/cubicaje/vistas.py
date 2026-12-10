"""Vistas de una misma carga: el camión completo, o un solo pallet aislado sobre su tarima.

La carga completa (todos los camiones y pallets, con los ajustes a mano que haya) es lo que manda. «Ver un pallet» es solo una
manera de mirarla: se toman las cajas de ese pallet y se llevan al origen de su tarima. Lo que se mueve dentro de ese pallet se
vuelve a poner en su lugar del camión (`fusionar_pallet`), así los cambios no se pierden al pasar de una vista a otra y no hace
falta cubicar de nuevo."""
from __future__ import annotations

import copy
import json

from .sda import TARIMA

SEP = (",", ":")


def _json(d: dict) -> str:
    return json.dumps(d, separators=SEP, ensure_ascii=False)


def recalcular_camion(c: dict, meta: dict[str, dict]) -> None:
    """Rehace la lista de productos, el volumen, el peso y la ocupación de un camión a partir de sus cajas."""
    cnt: dict[str, int] = {}
    vol = peso = 0.0
    for b in c.get("cajas") or []:
        cnt[b["cod"]] = cnt.get(b["cod"], 0) + 1
        vol += b["dx"] * b["dy"] * b["dz"] / 1_000_000.0
        peso += float((meta.get(b["cod"]) or {}).get("pesoU") or 0.0)
    orden = [i["cod"] for i in c.get("items") or [] if i["cod"] in cnt] + [k for k in cnt if k not in {i["cod"] for i in c.get("items") or []}]
    c["items"] = [{**(meta.get(cod) or {"cod": cod, "desc": cod, "m": 1, "pesoU": 0, "L": 0, "W": 0, "H": 0, "letra": "?", "color": "#888888"}),
                   "n": cnt[cod]} for cod in orden]
    cap = c["L"] * c["W"] * c["H"] / 1_000_000.0
    c["volTot"] = round(vol, 2)
    c["volCap"] = round(cap, 2)
    c["ocupVol"] = round(vol / cap * 100, 1) if cap > 0 else 0.0
    c["pesoTot"] = round(peso, 1)


def _meta(full: dict) -> dict[str, dict]:
    meta: dict[str, dict] = {}
    for c in full.get("camiones") or []:
        for it in c.get("items") or []:
            meta.setdefault(it["cod"], it)
    return meta


def pallets_con_cajas(full: dict) -> list[int]:
    return sorted({int(b["pal"]) for c in full.get("camiones") or [] for b in c.get("cajas") or [] if b.get("pal")})


def _donde_va(full: dict, n_pal: int):
    for c in full.get("camiones") or []:
        for p in c.get("pallets") or []:
            if int(p.get("idx") or 0) == n_pal:
                return c, p
    return None, None


def aislar_pallet(full: dict, n_pal: int, pallet: list[float]) -> dict:
    """El pallet `n_pal` solo, con sus cajas en el origen de su tarima (la altura se conserva: apoyadas sobre la tarima)."""
    cam, p = _donde_va(full, n_pal)
    if cam is None:
        raise ValueError(f"No encuentro el pallet {n_pal}.")
    px, py = float(p.get("x") or 0.0), float(p.get("y") or 0.0)
    cajas = [{**b, "x": round(b["x"] - px, 1), "y": round(b["y"] - py, 1)} for b in cam.get("cajas") or [] if int(b.get("pal") or 0) == n_pal]
    solo = {"idx": 1, "tipo": f"Pallet {n_pal}", "L": pallet[1], "W": pallet[0], "H": pallet[2] + TARIMA, "cajas": cajas,
            "items": [i for i in cam.get("items") or []],
            "pallets": [{**p, "x": 0.0, "y": 0.0, "dl": pallet[1], "dw": pallet[0]}]}
    recalcular_camion(solo, _meta(full))
    return {**{k: v for k, v in full.items() if k != "camiones"}, "camiones": [solo]}


def fusionar_pallet(full: dict, solo: dict, n_pal: int) -> dict:
    """Devuelve la carga completa con las cajas de ese pallet reemplazadas por las del pallet aislado (ya movidas, giradas o quitadas)."""
    cam, p = _donde_va(full, n_pal)
    if cam is None:
        raise ValueError(f"No encuentro el pallet {n_pal} en la carga.")
    if not solo.get("camiones"):
        raise ValueError("No hay un pallet que guardar.")
    px, py = float(p.get("x") or 0.0), float(p.get("y") or 0.0)
    nuevo = copy.deepcopy(full)
    cam, _ = _donde_va(nuevo, n_pal)
    cam["cajas"] = [b for b in cam.get("cajas") or [] if int(b.get("pal") or 0) != n_pal] + [
        {**b, "x": round(b["x"] + px, 1), "y": round(b["y"] + py, 1), "pal": n_pal} for b in solo["camiones"][0].get("cajas") or []]
    meta = _meta(full)
    for it in solo["camiones"][0].get("items") or []:
        meta.setdefault(it["cod"], it)
    recalcular_camion(cam, meta)
    return nuevo


def presentar(completo_doc: dict, full_json: str, vista: str, n_pal: int = 0, pallet_camion: bool = False) -> tuple[dict, str]:
    """Cómo se ve la carga completa en la vista pedida: (documento para la pantalla, JSON del visor).

    En la vista «pallet» se añade cuál pallet se ve y los de la carga; si se ve solo ese pallet, el documento y el visor
    son los de ese pallet. En las demás vistas el documento es el de toda la carga."""
    doc = copy.deepcopy(completo_doc)
    full = json.loads(full_json)
    doc["vista"] = vista
    for k in ("pallet_visto", "pallets_disponibles", "pallet_camion", "pallet_vehiculo", "pallet_resumen"):
        doc.pop(k, None)
    if vista != "pallet":
        return doc, full_json
    pallet = list(doc.get("pallet") or [120.0, 100.0, 140.0])
    todos = pallets_con_cajas(full)
    n = n_pal if n_pal in todos else (todos[0] if todos else 0)
    geo = next((x for x in doc.get("pallets_detalle") or [] if int(x.get("numero") or 0) == n), None)
    doc["pallet_visto"], doc["pallets_disponibles"], doc["pallet_camion"] = n, todos, bool(pallet_camion)
    doc["pallet_vehiculo"] = (geo or {}).get("vehiculo", 0)
    doc["pallet_resumen"] = next(({"unidades": pp.get("unidades", 0), "bultos": pp.get("bultos", 0), "kilos": pp.get("kilos", 0)}
                                  for cc in doc.get("carga_por_camion") or [] for pp in cc.get("pallets") or []
                                  if pp.get("pallet") == n), None)
    if pallet_camion or not n:
        return doc, full_json
    solo = aislar_pallet(full, n, pallet)
    vol = pallet[0] * pallet[1] * pallet[2] / 1_000_000 or 1
    usado = sum(b["dx"] * b["dy"] * b["dz"] for b in solo["camiones"][0]["cajas"]) / 1_000_000.0
    doc["camiones"] = [{"numero": n, "tipo": "Pallet", "L": pallet[1], "w": pallet[0], "h": pallet[2], "vol_m3": vol}]
    dentro = [f for f in doc.get("filas04") or [] if f.get("pallet") == n]
    doc["filas"] = [{**f, "camion": n, "tipo_camion": "Pallet", "cap_m3": round(vol, 2), "ocup_linea": usado / vol, "ocup_acum": usado / vol,
                     "libre_m3": 0, "pedido": "", "pedidos_camion": "", "tipo_carga": f.get("tipo", ""),
                     "descripcion": f["descripcion"], "sku": f["sku"], "unidades": f["unidades"], "fila_origen": 0,
                     "sucursal": f.get("sucursal", "")} for f in dentro]
    return doc, _json(solo)


def orden_carga(full: dict) -> list[dict]:
    """Para el operador (VeV): los bloques de cada camión en el orden en que se cargan, con dónde queda cada uno medido desde el fondo
    (junto a la cabina) hacia la puerta. La letra es la del visor y la del PDF. Con varios grupos, primero va todo un grupo y después el
    siguiente (cada uno en su tramo del camión), y cada fila dice a qué grupo pertenece."""
    filas = []
    for c in full.get("camiones") or []:
        cajas = c.get("cajas") or []
        propias_de: dict[tuple[str, str], list[dict]] = {}
        for b in cajas:
            propias_de.setdefault((b.get("ped") or "", b["cod"]), []).append(b)
        pos = {it["cod"]: n for n, it in enumerate(c.get("items") or [])}
        meta = {it["cod"]: it for it in c.get("items") or []}
        inicio_grupo: dict[str, float] = {}
        for (ped, _cod), bs in propias_de.items():
            inicio_grupo[ped] = min(inicio_grupo.get(ped, 1e18), min(b["x"] for b in bs))
        claves = sorted(propias_de, key=lambda k: (inicio_grupo[k[0]], pos.get(k[1], 10 ** 6), min(b["x"] for b in propias_de[k])))
        for n, (ped, cod) in enumerate(claves, start=1):
            propias, it = propias_de[(ped, cod)], meta.get(cod) or {"cod": cod}
            filas.append({"camion": int(c.get("idx") or 1), "orden": n, "grupo": ped, "zona": it.get("zona", ""), "letra": it.get("letra", ""), "color": it.get("color", ""),
                          "sku": str(cod).split("@", 1)[0],
                          "descripcion": it.get("desc", ""), "unidades": len(propias) * max(int(it.get("m") or 1), 1), "bultos": len(propias),
                          "desde": round(min(b["x"] for b in propias), 1), "hasta": round(max(b["x"] + b["dx"] for b in propias), 1)})
    return filas


def grupos_carga(full: dict) -> list[dict]:
    """Dónde quedó cada grupo en los camiones (VeV por grupos): de qué punto a cuál, medido desde el fondo, y cuánto lleva."""
    filas = []
    for c in full.get("camiones") or []:
        por: dict[str, list[dict]] = {}
        meta = {it["cod"]: it for it in c.get("items") or []}
        for b in c.get("cajas") or []:
            por.setdefault(b.get("ped") or "", []).append(b)
        for ped, bs in por.items():
            filas.append({"grupo": ped, "camion": int(c.get("idx") or 1), "desde": round(min(b["x"] for b in bs), 1),
                          "hasta": round(max(b["x"] + b["dx"] for b in bs), 1),
                          "unidades": sum(max(int((meta.get(b["cod"]) or {}).get("m") or 1), 1) for b in bs),
                          "productos": len({b["cod"] for b in bs})})
    filas.sort(key=lambda f: (f["camion"], f["desde"]))
    return filas
