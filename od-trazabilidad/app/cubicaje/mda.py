"""Port de Cubicaje_MDA (Cubicación.bas): carga a piso, pedido tras pedido.

Entrada equivalente a las hojas del Excel:
  posiciones -> 02_Posiciones (col C override CM, D SKU, E descripción, F carga, I pedido)
  pedidos    -> 01_Entrada A2:A27 (orden del operador)
  medidas    -> Base medidas
  camiones   -> Config

Salida equivalente a 03_PedidoCubicado, más las colocaciones para el visor 3D.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace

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


# El cliente descarga Z1, Z2, Z4, Z4P y Z3, en ese orden (la Z1 primero, por eso va en la cola, junto a las puertas). Se carga al revés: la Z3 primero,
# al fondo, junto a la cabina. Las zonas que no estén en esa lista se cargan antes (al fondo) en su orden natural.
DESCARGA_ZONAS = ("Z1", "Z2", "Z4", "Z4P", "Z3")


def orden_de_zonas(zonas, orden: list[str] | None = None) -> list[str]:
    """Las zonas que hay, en el orden en que se cargan (la primera va al fondo): primero las que indica `orden`; el resto, el del cliente."""
    vistas = [z for z in dict.fromkeys(str(z or "").strip().upper() for z in zonas) if z]
    pedido = [z for z in dict.fromkeys(str(z or "").strip().upper() for z in (orden or [])) if z in vistas]
    resto = [z for z in vistas if z not in pedido]
    otras = sorted((z for z in resto if z not in DESCARGA_ZONAS), key=clave_zona)
    return pedido + otras + [z for z in reversed(DESCARGA_ZONAS) if z in resto]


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
    equipos: list = field(default_factory=list)      # VeV por zonas: cada camión («equipo») con sus zonas y las filas de la plantilla que lleva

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


def restricciones_zonas() -> Restric:
    """VeV por zonas: el acomodo del cubicador manual (cada producto donde encuentra espacio, denso), una zona tras otra."""
    r = restricciones_mda(False)
    r.pisoPorZona = True
    r.soporteMin = 0.999      # una caja montada sobre otra va apoyada en toda su base: nada queda en el aire ni sobresale
    return r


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
        # una caja de arriba solo se corre mientras siga apoyada en lo mismo que la sostenía (toda su base)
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
            if apoyo() >= 0.995 and all(r in antes for r in ps if abs(_tope(r) - p.z) < 0.5 and _en_planta(r, p)):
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
        afinar_apoyo(ps)


def _apoyo_exacto(ps: list[Placement], p: Placement, x: float | None = None, y: float | None = None) -> float:
    """Fracción de la base de `p` (en centímetros exactos) que descansa sobre lo que tiene debajo; 1 si va en el piso."""
    if p.z < 0.5:
        return 1.0
    px, py = (p.x if x is None else x), (p.y if y is None else y)
    area = p.oL * p.oW
    suma = 0.0
    for q in ps:
        if q is p or abs(_tope(q) - p.z) > 0.5:
            continue
        w = min(px + p.oL, q.x + q.oL) - max(px, q.x)
        h = min(py + p.oW, q.y + q.oW) - max(py, q.y)
        if w > 0 and h > 0:
            suma += w * h
    return suma / area if area > 0 else 1.0


def afinar_apoyo(ps: list[Placement]) -> None:
    """Una caja montada sobre otra tiene que apoyar entera. La grilla del cálculo redondea las cajas hacia arriba y puede dejar una de arriba
    corrida un par de centímetros de lo que la sostiene: aquí cada una se mueve esos centímetros (con lo que lleva encima) hasta quedar apoyada
    en toda su base, siempre que ahí no choque con otra y respete su piso de zona."""
    pasos = [d / 2 for d in range(-8, 9)]                                   # de -4 a 4 cm, de a medio centímetro
    for _ in range(3):
        cambio = False
        for p in sorted(ps, key=lambda q: (q.z, q.x, q.y)):
            if p.z < 0.5 or _apoyo_exacto(ps, p) >= 0.999:
                continue
            grupo = _grupo_que_se_mueve(ps, p)
            if grupo is None:
                continue
            ids = {id(m) for m in grupo}
            mejor = (_apoyo_exacto(ps, p), 0.0, 0.0)
            for dx in pasos:
                for dy in pasos:
                    if (dx == 0 and dy == 0) or any(m.x + dx < max(m.x_piso, 0.0) - 1e-6 or m.y + dy < -1e-6 for m in grupo):
                        continue
                    libre = True
                    for m in grupo:
                        for b in ps:
                            if id(b) in ids or not _solapan(m.z, _tope(m), b.z, _tope(b)):
                                continue
                            if _solapan(m.x + dx, m.x + dx + m.oL, b.x, b.x + b.oL) and _solapan(m.y + dy, m.y + dy + m.oW, b.y, b.y + b.oW):
                                libre = False
                                break
                        if not libre:
                            break
                    if not libre:
                        continue
                    a = _apoyo_exacto(ps, p, p.x + dx, p.y + dy)
                    if a > mejor[0] + 1e-6 or (abs(a - mejor[0]) < 1e-6 and a > _apoyo_exacto(ps, p) and abs(dx) + abs(dy) < abs(mejor[1]) + abs(mejor[2])):
                        mejor = (a, dx, dy)
            if mejor[0] > _apoyo_exacto(ps, p) + 1e-6:
                for m in grupo:
                    m.x = round(m.x + mejor[1], 2)
                    m.y = round(m.y + mejor[2], 2)
                cambio = True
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


VENTANAS_PRUEBA = (3, 8, 14)        # ventanas con las que el planificador de zonas prueba si algo cabe en un camión
MAX_ZONAS_EXACTO = 12               # hasta aquí se prueban todas las combinaciones de zonas; con más se arma primero-que-cabe


def cascada_vev_zonas(posiciones: list[Posicion], lineas_kit, cache: dict[str, Dims], boxes: list[Box], placed: list[Placement],
                      orden_zonas: list[str] | None = None, pasa_filtro=None):
    """VeV por equipos: las zonas son bloques que NO se parten; el juego es qué zonas pueden ir juntas en un camión.

    Se averigua, con el mismo motor que arma el camión, qué combinaciones de zonas caben en un camión y se elige el reparto de zonas en
    la menor cantidad de camiones (a igual cantidad, el que junta zonas más cercanas en el orden y usa menos largo). Cada camión es un equipo:
    después se crea un grupo con todas sus entregas. Cada fila de la plantilla es una entrega. Una zona que no cabe ni sola en un camión no
    se carga (no se parte): se avisa cuántos camiones necesitaría.
    Devuelve (camiones, caja de cada uno, avisos, SKU sin medidas, equipos, filas sin cargar); `equipos` incluye también, con `cabe=False`,
    las zonas que no caben solas."""
    from . import core as _core
    # Probar muchas combinaciones de zonas con la grilla fina (1 cm) tarda medio minuto con una plantilla de 500 filas: el planificador trabaja con
    # celdas de 2 cm (las cajas se redondean hacia arriba, así que nunca se superponen) y el ajuste fino en centímetros exactos lo hace después
    # `compactar_vev`.
    celda_antes = _core.CELL
    _core.usar_celda(max(celda_antes, 2.0))
    try:
        return _cascada_vev_zonas(posiciones, lineas_kit, cache, boxes, placed, orden_zonas, pasa_filtro)
    finally:
        _core.usar_celda(celda_antes)


def _cascada_vev_zonas(posiciones, lineas_kit, cache, boxes, placed, orden_zonas, pasa_filtro):
    import copy

    from .core import cascada
    from .kits import LineaKit, _dims_de
    caja = boxes[-1]                                           # el VeV usa un solo tipo de camión (el elegido)
    avisos: list[str] = []
    sin_medidas: list[str] = []
    filas: list = []
    for f in list(posiciones) + list(lineas_kit):
        if isinstance(f, LineaKit):
            _d, faltan = _dims_de(f, cache)
            if faltan:
                sin_medidas += [c for c in faltan if c not in sin_medidas]
                aviso = f"Kit {f.kit.sku} sin cubicar: faltan las medidas de {', '.join(faltan)}."
                if aviso not in avisos:
                    avisos.append(aviso)
                continue
        elif get_dims_for(cache, str(f.sku).strip()) is None:
            if str(f.sku).strip() not in sin_medidas:
                sin_medidas.append(str(f.sku).strip())
            continue
        filas.append(f)

    def volumen(f) -> float:
        if isinstance(f, LineaKit):
            return sum(d.L * d.w * d.h * q for (_c, q), d in zip(f.kit.componentes, _dims_de(f, cache)[0])) * f.qty
        d = get_dims_for(cache, str(f.sku).strip())
        return d.L * d.w * d.h * (clng(f.carga) if isinstance(f.carga, (int, float)) else 0)

    def armar(rows, ped: str, estrategia: int = 0):
        """Items de estas filas. Un kit se carga como las cajas de sus componentes (cada una en su zona)."""
        pos = [replace(r, pedido=ped) for r in rows if isinstance(r, Posicion)]
        for r in rows:
            if isinstance(r, LineaKit):
                pos += [Posicion(sku=c, desc=f"{r.kit.desc or r.kit.sku} · componente de {r.kit.sku}", carga=q * r.qty, pedido=ped, fila=r.fila,
                                 zona=r.zona) for c, q in r.kit.componentes]
        return construir_items(pos, [ped], cache, pasa_filtro, orden_zonas, estrategia)[0], []

    def acomodar(rows, ped: str, todas: bool = True):
        """Acomoda estas filas en un camión, probando cada orden de carga y quedándose con el que deja menos camiones y menos largo.
        Con `todas=False` se detiene en el primero que las deja a todas en un solo camión. Devuelve (camiones, items, colocaciones)."""
        mejor = None
        for e in range(len(ORDENES_ZONA)):
            its, pl = copy.deepcopy(armar(rows, ped, e)[0]), []
            n, _cb = cascada(its, [caja], restricciones_zonas(), pl)
            clave = (n, sum(i.qty for i in its), max((p.x + p.oL for p in pl), default=0.0))
            if mejor is None or clave < mejor[0]:
                mejor = (clave, n, its, pl)
            if not todas and clave[0] <= 1 and clave[1] == 0:
                break
        return mejor[1], mejor[2], mejor[3]

    vol_caja = caja.L * caja.w * caja.h

    def prueba(rows) -> float | None:
        """Largo que ocupa en un camión si todas las filas caben (con alguna de las ventanas de acomodo); None si no caben."""
        if sum(volumen(r) for r in rows) > vol_caja:             # ni siquiera por volumen: sin gastar el motor
            return None
        n, its, pl = acomodar(rows, "_", todas=False)
        if n <= 1 and not any(i.qty > 0 for i in its):
            return max((p.x + p.oL for p in pl), default=0.0)
        return None

    zonas = orden_de_zonas([f.zona for f in filas], orden_zonas)
    if any(not f.zona for f in filas):
        zonas.append("")                                       # lo que vino sin zona va al final
    por_zona = {z: sorted((f for f in filas if f.zona == z), key=lambda f: f.fila) for z in zonas}
    zonas = [z for z in zonas if por_zona[z]]

    # 1) las zonas que caben solas en un camión (una zona no se parte)
    largo_solas: dict[int, float] = {}
    equipos: list[dict] = []
    no_ubicadas: list = []
    for i, z in enumerate(zonas):
        l = prueba(por_zona[z])
        if l is None:
            n, its, pl = acomodar(por_zona[z], "_", todas=False)
            nombre = f"Zona {z}" if z else "Filas sin zona"
            equipos.append({"grupo": nombre, "zona": z, "cabe": False, "camiones_necesarios": max(n, 2), "entregas": len(por_zona[z]),
                            "unidades": sum(int(r.carga if isinstance(r, Posicion) else r.qty) for r in por_zona[z]), "productos": 0, "zonas": [z]})
            no_ubicadas += por_zona[z]
        else:
            largo_solas[i] = l
    utiles = [i for i in range(len(zonas)) if i in largo_solas]

    # 2) qué combinaciones de zonas caben juntas, y el reparto en la menor cantidad de camiones
    def filas_de(mask: int) -> list:
        return [f for j, i in enumerate(utiles) if mask >> j & 1 for f in por_zona[zonas[i]]]

    m = len(utiles)
    repartos: list[int] = []
    if m <= MAX_ZONAS_EXACTO:
        largo: dict[int, float] = {1 << j: largo_solas[i] for j, i in enumerate(utiles)}
        for mask in sorted(range(1, 1 << m), key=lambda x: bin(x).count("1")):
            if bin(mask).count("1") == 1:
                continue
            if any((mask ^ (1 << j)) not in largo for j in range(m) if mask >> j & 1):
                continue                                       # si le falta alguna de sus partes, tampoco cabe junta
            l = prueba(filas_de(mask))
            if l is not None:
                largo[mask] = l

        def dispersion(mask: int) -> int:
            idx = [utiles[j] for j in range(m) if mask >> j & 1]
            return max(idx) - min(idx)
        mejor: list = [None] * (1 << m)
        mejor[0] = (0, 0, 0.0, [])
        for mask in range(1, 1 << m):
            bajo = mask & -mask
            sub = mask
            while sub:
                if sub & bajo and sub in largo and mejor[mask ^ sub] is not None:
                    previo = mejor[mask ^ sub]
                    cand = (previo[0] + 1, previo[1] + dispersion(sub), previo[2] + largo[sub], previo[3] + [sub])
                    if mejor[mask] is None or cand[:3] < mejor[mask][:3]:
                        mejor[mask] = cand
                sub = (sub - 1) & mask
        repartos = mejor[(1 << m) - 1][3] if m else []
    else:                                                      # demasiadas zonas para probar todas las combinaciones: primero que cabe, en orden
        pendientes = list(range(m))
        while pendientes:
            mask = 0
            for j in list(pendientes):
                if prueba(filas_de(mask | 1 << j)) is not None:
                    mask |= 1 << j
                    pendientes.remove(j)
            repartos.append(mask)
        avisos.append("Hay muchas zonas: se juntaron en orden, la primera que cabe; puede que exista un reparto con menos camiones.")
    repartos.sort(key=lambda mask: min(utiles[j] for j in range(m) if mask >> j & 1))      # el equipo 1 lleva la primera zona

    # 3) cada reparto es un equipo: se arma su camión
    cont_box = [0]
    n_cont = 0
    for i, mask in enumerate(repartos, start=1):
        rows = filas_de(mask)
        con = [zonas[utiles[j]] for j in range(m) if mask >> j & 1]
        ped = f"Equipo {i}"
        n, items, pl = acomodar(rows, ped)                      # el orden de carga que deja el camión más compacto
        cb = [0] + [len(boxes) - 1] * n
        compactar_vev(pl)                                       # las cajas quedan pegadas, sin cruzar el piso de su zona
        for p in pl:
            p.container += n_cont
        placed.extend(pl)
        cont_box.extend(cb[1:])
        camiones = list(range(n_cont + 1, n_cont + n + 1))
        n_cont += n
        largo_eq = max((p.x + p.oL for p in pl), default=0.0)
        equipos.append({"grupo": ped, "equipo": i, "cabe": True, "camion": camiones[0] if camiones else 0, "camiones": camiones,
                        "zonas": con, "zonas_txt": " + ".join(z or "sin zona" for z in con),
                        "filas": sorted(r.fila for r in rows), "entregas": len(rows),
                        "unidades": sum(p.n for p in pl), "productos": len({p.cod for p in pl}), "desde": 0.0, "hasta": round(largo_eq, 1)})
        for it in items:
            if it.qty > 0:
                no_ubicadas.append(Posicion(sku=it.cod, desc=it.desc, carga=it.qty, pedido=ped, fila=it.fila, zona=it.zona))
    equipos.sort(key=lambda e: (not e["cabe"], e.get("equipo", 0)))
    if no_ubicadas and not any(not e["cabe"] for e in equipos):
        avisos.append(f"{len(no_ubicadas)} entrega(s) no se alcanzaron a cargar.")
    return n_cont, cont_box, avisos, sin_medidas, equipos, no_ubicadas


# Cómo se ordenan los productos DENTRO de una zona antes de cargarlos (el peoneta empieza por lo grande). Se prueban todas y se queda la que
# deja la carga más corta: según los productos, unas dejan menos huecos que otras.
ORDENES_ZONA = (
    lambda i: (-(i.L * i.w * i.h), i.cod, i.fila),                                  # volumen
    lambda i: (-max(i.L, i.w), -min(i.L, i.w), -i.h, i.cod, i.fila),                # lado más largo
    lambda i: (-(i.L * i.w), -i.h, i.cod, i.fila),                                  # huella
    lambda i: (-i.h, -(i.L * i.w), i.cod, i.fila),                                  # altura
)


def construir_items(posiciones: list[Posicion], pedidos: list[str], cache: dict[str, Dims],
                    pasa_filtro=None, orden_zonas: list[str] | None = None, estrategia: int = 0) -> tuple[list[Item], list[str], list[str], list[str]]:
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
            orden = ORDENES_ZONA[estrategia % len(ORDENES_ZONA)]
            bloque.sort(key=lambda i: (rango.get(i.zona, len(zonas)), orden(i)))
            fusion: list[Item] = []                    # las filas de un mismo producto y zona (una por entrega) se juntan en un solo bloque
            for i in bloque:
                if fusion and fusion[-1].cod == i.cod and fusion[-1].ped == i.ped:
                    fusion[-1].qty += i.qty
                else:
                    fusion.append(i)
            bloque = fusion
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
    equipos_vev: list[dict] = []
    if vev:
        grupos = [g for g in pedidos if any(i.ped == g for i in items) or any(ln.pedido == g for ln in lineas_kit)]
        if len(grupos) <= 1 and (any(i.zona for i in items) or any(ln.zona for ln in lineas_kit)):
            # VeV por zonas: se llena cada camión con las zonas que caben, y cada camión es un equipo (un grupo en SAP)
            n_cont, cont_box, av_kit, sm_kit, equipos_vev, sobran = cascada_vev_zonas(
                posiciones, lineas_kit, cache, boxes, placed, orden_zonas, pasa_filtro)
            res.equipos = [e for e in equipos_vev if e.get("cabe")]
            res.grupos = equipos_vev
            res.avisos.append("VeV por zonas: cada zona es un bloque que no se parte; se juntan las zonas que caben en un mismo camión usando "
                              "los menos camiones posibles, y lo que va en un camión es un equipo (un grupo).")
            pedidos = [e["grupo"] for e in equipos_vev if e.get("cabe")]
            items = []                                        # lo que no se pudo cargar viaja en `sobran`
            if sobran:
                for s in sobran:
                    nombre = s.sku if isinstance(s, Posicion) else s.kit.sku
                    clave = f"{nombre} ({s.zona})" if s.zona else nombre
                    res.sin_ubicar[clave] = res.sin_ubicar.get(clave, 0) + int(s.carga if isinstance(s, Posicion) else s.qty)
        elif len(grupos) > 1:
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
