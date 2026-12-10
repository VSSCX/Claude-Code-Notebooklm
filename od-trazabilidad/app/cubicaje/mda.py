"""Port de Cubicaje_MDA (Cubicación.bas): carga a piso, pedido tras pedido.

Entrada equivalente a las hojas del Excel:
  posiciones -> 02_Posiciones (col C override CM, D SKU, E descripción, F carga, I pedido)
  pedidos    -> 01_Entrada A2:A27 (orden del operador)
  medidas    -> Base medidas
  camiones   -> Config

Salida equivalente a 03_PedidoCubicado, más las colocaciones para el visor 3D.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .core import Box, Item, Placement, Restric
from .datos import Dims, get_dims_for
from .vb import clng, vb_round

NO_ENCONTRADO = "Producto no Encontrado"

# VeV con zonas: el código interno de un producto con zona es «SKU@Z1», así el mismo SKU en dos zonas son dos productos distintos (letra, color
# y bloque propios) en todo lo que se arma después. Hacia afuera (filas, Excel, pantalla) siempre se muestra el SKU solo.
ZSEP = "@"


def cod_zona(sku: str, zona: str) -> str:
    return f"{sku}{ZSEP}{zona}" if zona else str(sku)


def sku_de_cod(cod: str) -> str:
    return str(cod).split(ZSEP, 1)[0]


def zona_de_cod(cod: str) -> str:
    return str(cod).split(ZSEP, 1)[1] if ZSEP in str(cod) else ""


def clave_zona(z: str) -> tuple:
    """Orden natural de las zonas: Z1, Z2, ..., Z10; con letra al final va después de la misma zona sin letra (Z4 antes que Z4P)."""
    import re
    m = re.fullmatch(r"(?i)z\s*0*(\d+)\s*(.*)", str(z or "").strip())
    return (0, int(m.group(1)), m.group(2).upper()) if m else (1, 0, str(z).upper())


def orden_de_zonas(zonas, orden: list[str] | None = None) -> list[str]:
    """Las zonas que hay, en el orden en que se cargan (la primera va al fondo): primero las que indica `orden`, el resto en orden natural."""
    vistas = [z for z in dict.fromkeys(str(z or "").strip().upper() for z in zonas) if z]
    pedido = [z for z in dict.fromkeys(str(z or "").strip().upper() for z in (orden or [])) if z in vistas]
    return pedido + sorted((z for z in vistas if z not in pedido), key=clave_zona)


@dataclass
class Posicion:
    sku: str
    desc: str
    carga: float
    pedido: str
    fila: int = 0
    cm_override: str = ""
    zona: str = ""                 # VeV con zonas


@dataclass
class Camion:
    numero: int
    tipo: str
    L: float
    w: float
    h: float

    @property
    def vol_m3(self) -> float:
        return self.L * self.w * self.h / 1_000_000.0


@dataclass
class Fila03:
    """Una fila de 03_PedidoCubicado."""
    camion: int
    tipo_camion: str
    cap_m3: float
    sku: str
    descripcion: str
    unidades: int
    ocup_linea: float
    ocup_acum: float
    libre_m3: float
    fila_origen: int
    tipo_carga: str
    pedido: str
    pedidos_camion: str
    sucursal: str = ""          # modos predistribuidos
    ocup_camion: float = 0.0    # ocupación total del camión (lo que muestra la hoja 03 predist)
    zona: str = ""              # VeV con zonas


@dataclass
class Resultado:
    modo: str
    camiones: list[Camion] = field(default_factory=list)
    filas03: list[Fila03] = field(default_factory=list)
    placed: list[Placement] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    sin_medidas: list[str] = field(default_factory=list)
    no_encontrados: list[str] = field(default_factory=list)
    sin_ubicar: dict = field(default_factory=dict)
    filas04: list = field(default_factory=list)      # detalle por pallet (modos SDA)
    pallets: list = field(default_factory=list)      # geometría de los pallets para el visor
    por_caja: dict = field(default_factory=dict)     # código de caja master -> unidades que trae cada caja (el visor y los ajustes a mano lo usan)
    grupos: list = field(default_factory=list)       # VeV con varios grupos: dónde quedó cada uno (o por qué no cupo)

    @property
    def unidades(self) -> int:
        return sum(f.unidades for f in self.filas03)


def restricciones_mda(por_producto: bool = False) -> Restric:
    """Las mismas banderas que fija Cubicaje_MDA. `por_producto` (marcador de prueba) carga producto tras producto:
    cada uno es un bloque que solo puede invadir el espacio del anterior, así el siguiente no se cuela en todos los huecos."""
    return Restric(usaPeso=True, usaApilable=True, permiteRotar=False, permiteInclinar=False,
                   usaTopes=False, topeUnidades=0, ordenarPorVolumen=True, cargarDesdeFondo=True,
                   respetarOrden=True,        # pedido tras pedido, sin reordenar global
                   completarBloque=False,     # greedy: el voluminoso arranca desde el fondo
                   motorBestFit=True,         # best-fit por columna (replica EasyCargo)
                   bloquePorProducto=por_producto)


# VeV (venta en verde): muchos productos distintos con pocas unidades cada uno. Cada producto va junto, en un bloque, y los bloques se acomodan
# unos al lado de otros para que el camión no se gaste en huecos. Cuántos bloques anteriores puede invadir el siguiente es lo que cambia entre
# «un bloque tras otro» (0, como «por producto», que no se prueba porque gasta mucho camión) y «todo mezclado»: se prueban varias ventanas y se queda la más ordenada que no alargue la carga.
VEV_VENTANAS = (1, 2, 3, 5, 8, 14)
VEV_HOLGURA_CM = 150          # cuánto más largo puede quedar el camión, como mínimo, a cambio de bloques más ordenados
VEV_HOLGURA_REL = 0.25        # o este porcentaje del largo mínimo, si es mayor


# Con zonas el camión importa más que el orden fino de los bloques: se elige el más corto salvo una holgura chica
VEV_HOLGURA_ZONAS_CM = 10
VEV_HOLGURA_ZONAS_REL = 0.01


def restricciones_vev(ventana: int, ventana_zona: int = -1) -> Restric:
    r = restricciones_mda(False)
    r.ventanaVeV = ventana
    r.ventanaZona = ventana_zona
    return r


def _tope(p: Placement) -> float:
    return p.z + p.n * p.oH


def _solapan(a0: float, a1: float, b0: float, b1: float) -> bool:
    return a0 < b1 - 0.01 and b0 < a1 - 0.01


def _en_planta(p: Placement, q: Placement) -> bool:
    return _solapan(p.x, p.x + p.oL, q.x, q.x + q.oL) and _solapan(p.y, p.y + p.oW, q.y, q.y + q.oW)


def _grupo_que_se_mueve(ps: list[Placement], p: Placement) -> list[Placement] | None:
    """`p` más todo lo que descansa sobre él; None si algo de arriba también se apoya en otra cosa (no se puede empujar solo)."""
    grupo = [p]
    ids = {id(p)}
    i = 0
    while i < len(grupo):
        m = grupo[i]
        i += 1
        for q in ps:
            if id(q) in ids or abs(q.z - _tope(m)) >= 0.5 or not _en_planta(m, q):
                continue
            ids.add(id(q))
            grupo.append(q)
    for q in grupo[1:]:
        if any(id(r) not in ids and abs(_tope(r) - q.z) < 0.5 and _en_planta(r, q) for r in ps):
            return None
    return grupo


def _mover_pegando(ps: list[Placement], p: Placement, eje: str) -> bool:
    """Desliza `p` (con lo que lleva encima) hacia el fondo (eje x) o hacia la pared (eje y) hasta tocar lo que tenga delante."""
    grupo = _grupo_que_se_mueve(ps, p)
    if grupo is None:
        return False
    ids = {id(m) for m in grupo}
    d = min(m.x - m.x_piso if eje == "x" else m.y for m in grupo)        # x_piso: con zonas, una caja no se corre más atrás de donde puede entrar su zona
    for m in grupo:
        mc = m.x if eje == "x" else m.y
        for b in ps:
            if id(b) in ids or not _solapan(m.z, _tope(m), b.z, _tope(b)):
                continue
            if eje == "x":
                if _solapan(m.y, m.y + m.oW, b.y, b.y + b.oW) and b.x + b.oL <= mc + 0.01:
                    d = min(d, mc - (b.x + b.oL))
            elif _solapan(m.x, m.x + m.oL, b.x, b.x + b.oL) and b.y + b.oW <= mc + 0.01:
                d = min(d, mc - (b.y + b.oW))
    if d < 0.05:
        return False
    if p.z > 0.5:
        # una caja de arriba solo se corre mientras siga apoyada en lo mismo que la sostenía (al menos 97 % de su base)
        antes = [r for r in ps if abs(_tope(r) - p.z) < 0.5 and _en_planta(r, p)]
        area = p.oL * p.oW

        def apoyo() -> float:
            return sum(max(0.0, min(p.x + p.oL, r.x + r.oL) - max(p.x, r.x)) * max(0.0, min(p.y + p.oW, r.y + r.oW) - max(p.y, r.y)) for r in antes) / area
        while d >= 0.5:
            for m in grupo:
                if eje == "x":
                    m.x -= d
                else:
                    m.y -= d
            if apoyo() >= 0.97 and all(r in antes for r in ps if abs(_tope(r) - p.z) < 0.5 and _en_planta(r, p)):
                return True
            for m in grupo:
                if eje == "x":
                    m.x += d
                else:
                    m.y += d
            d /= 2
        return False
    for m in grupo:
        if eje == "x":
            m.x = round(m.x - d, 2)
        else:
            m.y = round(m.y - d, 2)
    return True


def compactar_vev(pl: list[Placement]) -> None:
    """Pega las cajas de verdad: la grilla del cálculo redondea cada caja hacia arriba y entre una y otra queda hasta una celda de aire.
    Aquí cada caja se corre en centímetros exactos hacia el fondo y hacia la pared hasta tocar a la vecina, como se acomoda una carga real."""
    for c in sorted({p.container for p in pl}):
        ps = [p for p in pl if p.container == c]
        for _ in range(6):
            cambio = False
            for eje in ("x", "y"):
                for p in sorted(ps, key=lambda q: (q.z, q.x, q.y)):
                    cambio |= _mover_pegando(ps, p, eje)
            if not cambio:
                break


def cascada_vev(items: list[Item], lineas_kit, cache, boxes, placed: list[Placement]):
    """Cascada de camiones en modo VeV. Devuelve lo mismo que `cascada_con_kits` y la ventana elegida.

    Se arma la carga con varias ventanas y se elige: primero la que ubica todo en menos camiones; entre las que quedan, la de ventana más
    chica (bloques más separados) cuyo largo usado no pase del mínimo por más de una holgura."""
    import copy

    from .kits import cascada_con_kits
    con_zonas = any(i.zona for i in items) or any(ln.zona for ln in lineas_kit)
    # Con zonas se prueba, además, que la zona nueva NO entre en la anterior (ventana de zona 0): así nunca queda peor que cargar zona tras zona
    pruebas = [(k, kz) for k in VEV_VENTANAS for kz in ((-1, 0) if con_zonas else (-1,))]
    holgura_cm, holgura_rel = (VEV_HOLGURA_ZONAS_CM, VEV_HOLGURA_ZONAS_REL) if con_zonas else (VEV_HOLGURA_CM, VEV_HOLGURA_REL)
    intentos = []
    for k, kz in pruebas:
        its = copy.deepcopy(items)
        pl: list[Placement] = []
        n, cb, av, sm = cascada_con_kits(its, lineas_kit, cache, boxes, restricciones_vev(k, kz), pl)
        sin_ubicar = sum(i.qty for i in its)
        largo = 0.0
        for c in range(1, n + 1):
            largo += max((p.x + p.oL for p in pl if p.container == c), default=0.0)
        intentos.append((sin_ubicar, n, largo, k, its, pl, cb, av, sm))
    mejor = min((a[0], a[1]) for a in intentos)
    validos = [a for a in intentos if (a[0], a[1]) == mejor]
    corto = min(a[2] for a in validos)
    elegido = next(a for a in validos if a[2] <= corto + max(holgura_cm, holgura_rel * corto))
    _, n, _, k, its, pl, cb, av, sm = elegido
    for orig, nuevo in zip(items, its):
        orig.qty = nuevo.qty
    compactar_vev(pl)
    placed.extend(pl)
    return n, cb, av, sm, k


def cascada_vev_grupos(items: list[Item], lineas_kit, cache, boxes, placed: list[Placement], grupos: list[str]):
    """VeV con varios grupos (cada plantilla de SAP es un grupo): cada grupo es un bloque que no se parte ni se mezcla con otro.

    Cada grupo se cubica solo, como un VeV de su propio camión. El que no cabe entero en un camión no se carga (hay que partirlo a mano
    o usar otro camión): nunca queda una parte en un camión y otra parte en otro. Los grupos que sí caben se reparten entre camiones por largo
    (primero los más largos) y dentro de un camión cada grupo ocupa su tramo, del fondo a la puerta, sin entrar en el del vecino.
    Devuelve lo mismo que `cascada_vev` y la lista de grupos con su resultado."""
    import copy

    cabidos: list[dict] = []
    info: list[dict] = []
    avisos: list[str] = []
    sin_medidas: list[str] = []
    for g in grupos:
        its = [i for i in items if i.ped == g]
        lk = [ln for ln in lineas_kit if ln.pedido == g]
        if not its and not lk:
            continue
        qty0 = [i.qty for i in its]
        pl: list[Placement] = []
        n, cb, av, sm, _k = cascada_vev(its, lk, cache, boxes, pl)
        sin_medidas += [x for x in sm if x not in sin_medidas]
        avisos += av
        unid = sum(p.n for p in pl)
        if n > 1 or any(i.qty > 0 for i in its):
            for i, q in zip(its, qty0):                            # lo que no entra entero no se carga: vuelve a pendiente
                i.qty = q
            info.append({"grupo": g, "cabe": False, "camiones_necesarios": max(n, 1), "unidades": sum(int(i.qty) for i in its),
                         "productos": len({i.cod for i in its}), "camion": 0})
            continue
        if n == 0 or not pl:
            continue
        largo = max(p.x + p.oL for p in pl)
        cabidos.append({"grupo": g, "pl": pl, "largo": largo, "box": cb[1] if len(cb) > 1 else 0, "unidades": unid,
                        "productos": len({p.cod for p in pl})})

    camiones: list[dict] = []
    for r in sorted(cabidos, key=lambda x: -x["largo"]):                # primero los más largos: first-fit decreasing
        cap = boxes[r["box"]].L if 0 <= r["box"] < len(boxes) else boxes[-1].L
        for c in camiones:
            if c["usado"] + r["largo"] <= min(cap, c["cap"]) + 0.01:
                break
        else:
            c = {"usado": 0.0, "cap": cap, "box": r["box"], "grupos": []}
            camiones.append(c)
        c["grupos"].append(r)
        c["usado"] += r["largo"]
    cont_box = [0]
    for n, c in enumerate(camiones, start=1):
        cont_box.append(c["box"])
        desde = 0.0
        for r in c["grupos"]:
            for p in r["pl"]:
                p.container = n
                p.x = round(p.x + desde, 2)
                placed.append(p)
            info.append({"grupo": r["grupo"], "cabe": True, "camion": n, "desde": round(desde, 1), "hasta": round(desde + r["largo"], 1),
                         "unidades": r["unidades"], "productos": r["productos"]})
            desde += r["largo"]
    orden = {g: i for i, g in enumerate(grupos)}
    info.sort(key=lambda x: (x["camion"] == 0, x["camion"], x.get("desde", 0), orden.get(x["grupo"], 0)))
    for x in info:
        if not x["cabe"]:
            avisos.append(f"El grupo «{x['grupo']}» no cabe entero en un camión (necesita {x['camiones_necesarios']}): no se carga. "
                          "Un grupo no se parte entre camiones; sepáralo en dos plantillas o cámbialo de camión.")
    return len(camiones), cont_box, avisos, sin_medidas, info


def construir_items(posiciones: list[Posicion], pedidos: list[str], cache: dict[str, Dims],
                    pasa_filtro=None, orden_zonas: list[str] | None = None) -> tuple[list[Item], list[str], list[str], list[str]]:
    """Lee 02_Posiciones pedido por pedido y ordena por volumen DESC dentro de cada pedido. Si el pedido (grupo) trae zonas, se carga zona por
    zona en el orden de `orden_zonas` (la primera al fondo) y por volumen dentro de cada zona; lo que no tiene zona va al final."""
    items: list[Item] = []
    sin_medidas: list[str] = []
    no_encontrados: list[str] = []
    huerfanos: list[str] = []
    conocidos = set(pedidos)

    for ped in pedidos:
        desde = len(items)
        for p in posiciones:
            if str(p.pedido).strip() != ped:
                continue
            cod = str(p.sku).strip()
            if not cod:
                continue
            if pasa_filtro is not None and not pasa_filtro(cod):
                continue
            if str(p.desc).strip() == NO_ENCONTRADO:
                no_encontrados.append(cod)
                continue
            qty = clng(p.carga) if isinstance(p.carga, (int, float)) else 0
            if qty <= 0:
                continue
            d = get_dims_for(cache, cod)
            if d is None:
                if cod not in sin_medidas:
                    sin_medidas.append(cod)
                continue
            zona = str(getattr(p, "zona", "") or "").strip().upper()
            items.append(Item(cod=cod_zona(cod, zona), desc=p.desc, L=d.L, w=d.w, h=d.h, peso=d.peso,
                              apilable=d.apilable, inclinable=d.inclinable, rotable=d.rotable,
                              qty=qty, fila=p.fila, ped=ped, zona=zona))
        # voluminoso al fondo DENTRO del bloque del pedido (burbuja, volumen DESC)
        bloque = items[desde:]
        n = len(bloque)
        for a in range(n - 1):
            for b in range(n - 1 - a):
                v1 = bloque[b].L * bloque[b].w * bloque[b].h
                v2 = bloque[b + 1].L * bloque[b + 1].w * bloque[b + 1].h
                if v1 < v2:
                    bloque[b], bloque[b + 1] = bloque[b + 1], bloque[b]
        zonas = orden_de_zonas([i.zona for i in bloque], orden_zonas)
        if zonas:                                      # el grupo trabaja por zonas: una zona tras otra (orden estable: el volumen manda dentro de cada una)
            rango = {z: n for n, z in enumerate(zonas)}
            bloque.sort(key=lambda i: rango.get(i.zona, len(zonas)))
        items[desde:] = bloque

    for p in posiciones:                       # SKUs cuyo pedido no está en la lista
        cod = str(p.sku).strip()
        if not cod:
            continue
        ped = str(p.pedido).strip()
        if not ped:
            huerfanos.append(f"{cod} (fila {p.fila}, sin pedido)")
        elif ped not in conocidos:
            huerfanos.append(f"{cod} (fila {p.fila}, pedido {ped} fuera de la lista)")
    return items, sin_medidas, no_encontrados, huerfanos


def escribir_03(placed: list[Placement], n_cont: int, cont_box: list[int], boxes: list[Box],
                pedidos: list[str], cam_offset: int = 0) -> tuple[list[Fila03], list[Camion]]:
    """Escritura de 03_PedidoCubicado: agrega por (SKU, pedido) en orden de carga."""
    filas: list[Fila03] = []
    camiones: list[Camion] = []
    for c in range(1, n_cont + 1):
        bi = cont_box[c] if 1 <= c < len(cont_box) else len(boxes) - 1
        if bi < 0 or bi >= len(boxes):
            bi = len(boxes) - 1
        box = boxes[bi]
        vol_cam = box.vol_m3 or 1.0
        del_cam = [p for p in placed if p.container == c]

        ped_set = []
        for p in del_cam:
            if p.ped not in ped_set:
                ped_set.append(p.ped)
        ped_list = ", ".join(x for x in pedidos if x in ped_set)
        if len(ped_set) <= 1:
            tipo_carga = "Mono-pedido"
        else:
            tipo_carga = f"Multi-pedido (n={len(ped_set)})"

        agg: list[dict] = []
        for p in del_cam:
            fila = next((a for a in agg if a["cod"] == p.cod and a["ped"] == p.ped), None)
            if fila is None:
                fila = {"cod": p.cod, "desc": p.desc, "u": 0, "v": 0.0, "fila": p.fila, "ped": p.ped, "zona": p.zona}
                agg.append(fila)
            fila["u"] += p.n
            fila["v"] += p.volM3

        camiones.append(Camion(numero=c + cam_offset, tipo=box.tipo, L=box.L, w=box.w, h=box.h))
        acum = 0.0
        for a in agg:
            acum += a["v"]
            filas.append(Fila03(
                camion=c + cam_offset, tipo_camion=box.tipo, cap_m3=vb_round(box.vol_m3, 2),
                sku=sku_de_cod(a["cod"]), descripcion=a["desc"], unidades=a["u"], zona=a["zona"],
                ocup_linea=a["v"] / vol_cam, ocup_acum=acum / vol_cam,
                libre_m3=vb_round(box.vol_m3 - acum, 2), fila_origen=a["fila"],
                tipo_carga=tipo_carga, pedido=a["ped"], pedidos_camion=ped_list))
    return filas, camiones


def cubicaje_mda(posiciones: list[Posicion], pedidos: list[str], cache: dict[str, Dims],
                 boxes: list[Box], pasa_filtro=None, cam_offset: int = 0, kits: dict | None = None,
                 por_producto: bool = False, vev: bool = False, orden_zonas: list[str] | None = None) -> Resultado:
    """Cubicaje_MDA completo: items -> cascada de camiones -> filas de 03. Con `vev`, cada producto va en un bloque (ver cascada_vev)."""
    from .kits import cascada_con_kits, separar_kits
    res = Resultado(modo="MDA")
    posiciones, lineas_kit = separar_kits(posiciones, kits, pasa_filtro)
    if not boxes:
        res.avisos.append("No hay camiones configurados.")
        return res
    items, sin_med, no_enc, huerfanos = construir_items(posiciones, pedidos, cache, pasa_filtro, orden_zonas)
    res.sin_medidas, res.no_encontrados = sin_med, no_enc
    if huerfanos:
        res.avisos.append("SKUs ignorados (pedido fuera de la lista): " + "; ".join(huerfanos))
    if not items and not lineas_kit:
        res.avisos.append("Sin SKUs cubicables en MDA.")
        return res

    placed: list[Placement] = []
    if vev:
        grupos = [g for g in pedidos if any(i.ped == g for i in items) or any(ln.pedido == g for ln in lineas_kit)]
        if len(grupos) > 1:
            n_cont, cont_box, av_kit, sm_kit, res.grupos = cascada_vev_grupos(items, lineas_kit, cache, boxes, placed, grupos)
            res.avisos.append("VeV por grupos: cada grupo va completo en un camión, sin mezclar productos con otro grupo; dentro de cada grupo, "
                              "cada producto va junto en un bloque.")
        else:
            n_cont, cont_box, av_kit, sm_kit, _k = cascada_vev(items, lineas_kit, cache, boxes, placed)
            res.avisos.append("VeV: cada producto va junto, en un bloque, y los bloques se acomodan para ocupar el menor largo posible.")
    else:
        n_cont, cont_box, av_kit, sm_kit = cascada_con_kits(items, lineas_kit, cache, boxes, restricciones_mda(por_producto), placed)
    res.avisos += av_kit
    res.sin_medidas += [x for x in sm_kit if x not in res.sin_medidas]
    res.placed = placed
    res.filas03, res.camiones = escribir_03(placed, n_cont, cont_box, boxes, pedidos, cam_offset)

    # El VBA no avisa de lo que no alcanzó a colocar; aquí se informa sin alterar el cálculo
    restante = {(f"{sku_de_cod(it.cod)} ({it.zona})" if it.zona else it.cod): it.qty for it in items if it.qty > 0}
    if restante:
        res.sin_ubicar = restante
        res.avisos.append("Unidades que no se pudieron ubicar: " +
                          ", ".join(f"{k}: {v}" for k, v in restante.items()))
    return res
