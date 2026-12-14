"""Port de Cubicaje_SDA_Predistribuido: pallets por sucursal.

Reglas propias de este modo (además de todo lo de SDA Stock):
- Los bloques salen de la tabla Predistribuido, topeados por la carga del análisis.
- La columna "unidades por bulto" del cliente manda sobre las piezas de la caja master.
- **Mono-sucursal**: cada sucursal arma sus propios pallets. Solo el último pallet, si
  quedó bajo el 60% y la sucursal hizo dos o más, se deshace y su contenido va al pool.
- **Nivel 2**: con los conchos del pool se arman pallets mono-SKU completos.
- **Nivel 3**: lo que aún queda se mezcla en pallets mix.
- **Clientes híbridos** (SODIMAC, RIPLEY): no hay niveles 2 y 3; los conchos van a piso.
- La reubicación de sobrantes se restringe a pallets de la MISMA sucursal.
"""
from __future__ import annotations

from .datos import Dims, get_dims_for
from .mda import Camion, Fila03, NO_ENCONTRADO, Posicion, Resultado
from .mda_predist import FilaPredist
from .sda import (EPS_SDA, U_SDA, Bloque, Pallet, _cubicar_pallet, _items_de_pallet, asignar_vehiculos,
                  avisos_no_caben, calcular_capacidades, cargar_piso, restricciones_piso, restricciones_sda,
                  ubicar_pallets, validar_pallets)
from .vb import clng, vb_int, vb_round

HIBRIDOS = ("SODIMAC", "RIPLEY")
UMBRAL_CONCHO = 0.25            # un pallet de una sucursal con menos de esto del volumen del pallet es un «concho»
MAX_BLOQUES_PALLET_PD = 14      # este modo permite más bloques por pallet que SDA Stock


def es_cliente_hibrido(cliente: str) -> bool:
    c = (cliente or "").strip().upper()
    return any(h in c for h in HIBRIDOS)


def construir_bloques_predist(predist: list[FilaPredist], posiciones: list[Posicion],
                              cache: dict[str, Dims], usa_caja_master: bool,
                              pasa_filtro=None) -> tuple[list[Bloque], list[str], list[str]]:
    """Filas del predistribuido -> bloques por sucursal, topeadas por la carga del análisis."""
    sop: dict[str, int] = {}
    pedido_de: dict[str, str] = {}
    for p in posiciones:
        sk = str(p.sku).strip()
        if not sk or str(p.desc).strip() == NO_ENCONTRADO:
            continue
        if isinstance(p.carga, (int, float)):
            sop[sk] = sop.get(sk, 0) + clng(p.carga)
        pedido_de.setdefault(sk, str(p.pedido).strip())

    # orden alfabético por sucursal, estable (insertion sort del VBA)
    filas = sorted(range(len(predist)), key=lambda i: str(predist[i].sucursal).strip().upper())
    bloques: list[Bloque] = []
    sin_medidas: list[str] = []
    fuera_de_pedido: list[str] = []
    usado: dict[str, int] = {}

    for i in filas:
        f = predist[i]
        suc = str(f.sucursal).strip().upper()
        sk = str(f.sku).strip()
        if not suc or not sk:
            continue
        if pasa_filtro is not None and not pasa_filtro(sk):
            continue
        und = clng(f.unidades) if isinstance(f.unidades, (int, float)) else 0
        if und <= 0:
            continue
        if sk not in sop:
            if sk not in fuera_de_pedido:
                fuera_de_pedido.append(sk)
            continue
        disponible = sop[sk] - usado.get(sk, 0)
        if disponible <= 0:
            continue
        und = min(und, disponible)
        usado[sk] = usado.get(sk, 0) + und
        ped = pedido_de.get(sk) or f"_pre{i + 2}"
        n_antes = len(bloques)

        dc = get_dims_for(cache, "C" + sk)
        por_bulto = getattr(f, "por_bulto", 0) or 0            # columna E del cliente
        if por_bulto >= 1:
            bulto = int(por_bulto)
        elif usa_caja_master and dc is not None:
            bulto = dc.piezas if dc.piezas > 0 else 1
        else:
            bulto = 1

        if bulto > 1 and dc is not None:
            cajas, sueltas = divmod(und, bulto)
            if cajas > 0:
                bloques.append(Bloque(cod=sk, desc=dc.desc or sk, tipo="Caja", cm_por_caja=bulto,
                                      n=cajas, L=dc.L, w=dc.w, h=dc.h, apilable=dc.apilable,
                                      rotable=False, peso=dc.peso, pedido=ped))
                bloques[-1].sucursal = suc
            if sueltas > 0:
                ds = get_dims_for(cache, sk)
                if ds is not None:
                    bloques.append(Bloque(cod=sk, desc=ds.desc or sk, tipo="Suelta", cm_por_caja=1,
                                          n=sueltas, L=ds.L, w=ds.w, h=ds.h, apilable=ds.apilable,
                                          rotable=False, peso=ds.peso, pedido=ped))
                    bloques[-1].sucursal = suc
        else:
            d = get_dims_for(cache, sk)
            if d is None:
                if sk not in sin_medidas:
                    sin_medidas.append(sk)
                continue
            bloques.append(Bloque(cod=sk, desc=d.desc or sk, tipo="Indiv", cm_por_caja=1, n=und,
                                  L=d.L, w=d.w, h=d.h, apilable=d.apilable, rotable=False,
                                  peso=d.peso, pedido=ped))
            bloques[-1].sucursal = suc
        for b in bloques[n_antes:]:
            b.flujo = str(getattr(f, "flujo", "") or "").strip().upper()
    return bloques, sin_medidas, fuera_de_pedido


def armar_pallets_por_sucursal(bloques: list[Bloque], hibrido: bool, mezclar: bool = True,
                               flujos: list[str] | None = None) -> tuple[list[Pallet], list, list]:
    """Nivel 1 (mono-sucursal), nivel 2 (mono-SKU con los conchos) y nivel 3 (mix).

    Con mezclar=False solo existe el nivel 1: el pallet que queda casi vacío de una sucursal sigue siendo de esa sucursal
    (no se junta con otras ni se vuelve mix).

    Los flujos distintos (columna Flujo del reparto) nunca comparten pallet, ni siquiera dentro de la misma sucursal:
    se arman primero los pallets del primer flujo, después los del siguiente."""
    orden_flujos = list(flujos) if flujos else sorted({b.flujo for b in bloques})
    rango = {f: i for i, f in enumerate(orden_flujos)}
    grupos = sorted({(rango.get(b.flujo, len(rango)), b.sucursal, b.flujo) for b in bloques})
    pallets: list[Pallet] = []
    pool: list[list] = []            # [índice de bloque, unidades]
    piso: list[tuple[int, int]] = []

    for _r, suc, flujo in grupos:
        idx = [i for i, b in enumerate(bloques) if b.sucursal == suc and b.flujo == flujo]
        idx.sort(key=lambda i: -bloques[i].volumen)          # volumen DESC dentro de la sucursal
        pal_ini = len(pallets)
        actual: Pallet | None = None
        for bi in idx:
            if bloques[bi].no_cabe:
                piso.append((bi, bloques[bi].n))
                continue
            pend = bloques[bi].n
            while pend > 0:
                if actual is None:
                    actual = Pallet()
                    actual.sucursal = suc
                    actual.flujo = flujo
                    actual.tipo = "Mono-Suc"
                    pallets.append(actual)
                caben = vb_int((1.0 - actual.frac) * bloques[bi].cap_pallet + EPS_SDA)
                if caben <= 0:
                    actual = None
                    continue
                m = min(pend, caben)
                k = next((k for k, (b, _) in enumerate(actual.contenido) if b == bi), None)
                if k is None:
                    actual.contenido.append((bi, 0))
                    k = len(actual.contenido) - 1
                b0, n0 = actual.contenido[k]
                actual.contenido[k] = (b0, n0 + m)
                actual.frac += m / bloques[bi].cap_pallet
                pend -= m
                if actual.frac >= 1.0 - EPS_SDA:
                    actual = None
        # El concho: solo si la sucursal hizo 2 o más pallets y el último quedó flojo (y solo si se permite mezclar o es híbrido)
        if (mezclar or hibrido) and len(pallets) - pal_ini >= 2:
            ult = pallets[-1]
            if ult.k > 0 and ult.frac < U_SDA - EPS_SDA:
                for bi, n in ult.contenido:
                    pool.append([bi, n])
                ult.contenido = []
                ult.frac = 0.0
        actual = None

    pallets = [p for p in pallets if p.k > 0]
    if hibrido:                       # SODIMAC / RIPLEY: los conchos van a piso
        piso.extend((bi, n) for bi, n in pool if n > 0)
        return pallets, [], piso

    # Nivel 2: pallets mono-SKU completos con los conchos del mismo producto
    procesados = set()
    for q in range(len(pool)):
        if q in procesados or pool[q][1] <= 0:
            continue
        bi0 = pool[q][0]
        clave = (bloques[bi0].cod, bloques[bi0].tipo, bloques[bi0].flujo)
        cap = bloques[bi0].cap_pallet
        hermanos = [i for i in range(len(pool))
                    if (bloques[pool[i][0]].cod, bloques[pool[i][0]].tipo, bloques[pool[i][0]].flujo) == clave]
        total = sum(pool[i][1] for i in hermanos if pool[i][1] > 0)
        while total >= cap:
            nuevo = Pallet()
            nuevo.tipo = "Mono-SKU"
            nuevo.sucursal = "~"
            nuevo.flujo = bloques[bi0].flujo
            falta = cap
            for i in hermanos:
                if falta <= 0:
                    break
                if pool[i][1] > 0:
                    take = min(pool[i][1], falta)
                    nuevo.contenido.append((pool[i][0], take))
                    pool[i][1] -= take
                    falta -= take
            nuevo.frac = 1.0
            pallets.append(nuevo)
            total -= cap
        procesados.update(hermanos)

    # Nivel 3: lo que queda se mezcla, del más lleno al menos
    resto = [x for x in pool if x[1] > 0]
    resto.sort(key=lambda x: -(x[1] / bloques[x[0]].cap_pallet))
    mix_desde = len(pallets)
    for bi, pend in resto:
        while pend > 0:
            colocado = False
            for pp in range(mix_desde, len(pallets)):
                p = pallets[pp]
                if p.k >= MAX_BLOQUES_PALLET_PD or p.flujo != bloques[bi].flujo:
                    continue
                caben = vb_int((1.0 - p.frac) * bloques[bi].cap_pallet + EPS_SDA)
                if caben <= 0:
                    continue
                m = min(pend, caben)
                p.contenido.append((bi, m))
                p.frac += m / bloques[bi].cap_pallet
                pend -= m
                colocado = True
                if pend <= 0:
                    break
            if pend > 0 and not colocado:
                nuevo = Pallet()
                nuevo.tipo = "Mix"
                nuevo.sucursal = "~"
                nuevo.flujo = bloques[bi].flujo
                m = min(pend, bloques[bi].cap_pallet)
                nuevo.contenido.append((bi, m))
                nuevo.frac = m / bloques[bi].cap_pallet
                pallets.append(nuevo)
                pend -= m
    return pallets, pool, piso


def _volumen_pallet(p: Pallet, bloques: list[Bloque], vol_pallet: float) -> float:
    """Qué parte del volumen del pallet ocupan sus cajas (0..1), por volumen real y no por la fracción de capacidad."""
    if vol_pallet <= 0:
        return 1.0
    return sum(n * bloques[bi].L * bloques[bi].w * bloques[bi].h for bi, n in p.contenido) / vol_pallet


def consolidar_conchos(pallets: list[Pallet], placements: dict, bloques: list[Bloque], pal_L: float, pal_W: float,
                       pal_H: float, restric) -> tuple[list[Pallet], dict, int]:
    """Junta en pallets compartidos lo que quedó casi solo en un pallet de su sucursal (una caja, dos cajas…).

    Un pallet con una caja ocupa lo mismo en el camión que uno lleno. Los pallets de una sucursal que quedaron con poco
    volumen se deshacen y sus cajas se reparten, de las más grandes a las más chicas, en pallets mix compartidos entre
    sucursales (cada fila sigue diciendo de qué sucursal es). Cada pallet nuevo se comprueba con el motor: solo entra lo
    que de verdad cabe. Devuelve (pallets, colocaciones, cuántos pallets se ahorraron)."""
    vol_pallet = pal_L * pal_W * pal_H
    conchos = [i for i, p in enumerate(pallets) if p.tipo == "Mono-Suc" and _volumen_pallet(p, bloques, vol_pallet) < UMBRAL_CONCHO]
    if len(conchos) < 2:
        return pallets, placements, 0
    sueltos = set(conchos)
    pool: list[list] = []                                   # [bloque, unidades]
    for i in conchos:
        pool += [[bi, n] for bi, n in pallets[i].contenido if n > 0]
    pool.sort(key=lambda x: -(bloques[x[0]].L * bloques[x[0]].w * bloques[x[0]].h))

    mix = [(i, p) for i, p in enumerate(pallets) if p.tipo == "Mix"]          # los mix que ya había también reciben
    nuevos: list[tuple[Pallet, list]] = []
    existentes = {i: (p, placements.get(i, [])) for i, p in mix}

    def cabe(contenido: list[tuple[int, int]]):
        items = _items_de_pallet(Pallet(contenido=list(contenido)), bloques)
        plc, puestas = _cubicar_pallet(items, pal_L, pal_W, pal_H, restric)
        return puestas >= sum(n for _, n in contenido), plc

    def meter(p: Pallet, bi: int, n: int):
        """Cuántas unidades del bloque entran en el pallet p (búsqueda binaria); devuelve (k, colocaciones)."""
        if p.k >= MAX_BLOQUES_PALLET_PD and not any(b == bi for b, _ in p.contenido):
            return 0, None
        base = [(b, q) for b, q in p.contenido if b != bi]
        previo = next((q for b, q in p.contenido if b == bi), 0)
        lo, hi, mejor = 0, n, (0, None)
        ok, plc = cabe(base + [(bi, previo + n)])
        if ok:
            return n, plc
        while lo < hi:
            mid = (lo + hi + 1) // 2
            ok, plc = cabe(base + [(bi, previo + mid)])
            if ok:
                lo, mejor = mid, (mid, plc)
            else:
                hi = mid - 1
        return mejor

    def poner(p: Pallet, bi: int, k: int):
        for j, (b, q) in enumerate(p.contenido):
            if b == bi:
                p.contenido[j] = (b, q + k)
                return
        p.contenido.append((bi, k))

    for bi, pend in pool:
        while pend > 0:
            colocado = False
            candidatos = [(p, None, idx) for idx, (p, _) in existentes.items()] + [(p, plc, None) for p, plc in nuevos]
            for p, _plc, idx in candidatos:
                k, plc = meter(p, bi, pend)
                if k > 0:
                    poner(p, bi, k)
                    p.frac += k / bloques[bi].cap_pallet
                    if idx is not None:
                        existentes[idx] = (p, plc)
                    else:
                        for j, (q, _) in enumerate(nuevos):
                            if q is p:
                                nuevos[j] = (p, plc)
                    pend -= k
                    colocado = True
                    break
            if not colocado:
                p = Pallet()
                p.tipo, p.sucursal = "Mix", "~"
                k, plc = meter(p, bi, pend)
                if k <= 0:                                     # ni solo entra: queda como estaba
                    return pallets, placements, 0
                poner(p, bi, k)
                p.frac = k / bloques[bi].cap_pallet
                nuevos.append((p, plc))
                pend -= k

    finales: list[Pallet] = []
    plc_finales: dict = {}
    for i, p in enumerate(pallets):
        if i in sueltos:
            continue
        if i in existentes:
            p, plc = existentes[i]
        else:
            plc = placements.get(i, [])
        plc_finales[len(finales)] = plc
        finales.append(p)
    for p, plc in nuevos:
        plc_finales[len(finales)] = plc
        finales.append(p)
    return finales, plc_finales, len(pallets) - len(finales)


def _por_flujo(nombres, posiciones, predist, cache, pal_L, pal_W, pal_H, usa_caja_master, cliente, pasa_filtro, cam_offset,
               hibrido, orientacion, capacidad, kits, kits_mezclar, mezclar, mezclar_flujos) -> Resultado:
    """Un cubicaje por flujo, cada uno en sus propios camiones, y se juntan en un solo resultado."""
    res = Resultado(modo="SDA PREDISTRIBUIDO")
    pal_off = 0
    for fl in nombres:
        suyas = [f for f in predist if str(getattr(f, "flujo", "") or "").strip().upper() == fl]
        mz = (fl in {str(x).strip().upper() for x in mezclar_flujos}) if mezclar_flujos is not None else mezclar
        r = cubicaje_sda_predistribuido(posiciones, suyas, cache, pal_L, pal_W, pal_H, usa_caja_master, cliente, pasa_filtro,
                                        cam_offset + len(res.camiones), hibrido, orientacion, capacidad, kits, kits_mezclar, mz)
        off_cam = len(res.camiones)
        for p in r.placed:
            p.container += off_cam
            if p.pallet:
                p.pallet += pal_off
        for f in r.filas04:
            f.vehiculo += off_cam
            if f.pallet:
                f.pallet += pal_off
        for p in r.pallets:
            p["numero"] += pal_off
            p["vehiculo"] += off_cam
            p["flujo"] = p.get("flujo") or fl
        pal_off += len(r.pallets)
        res.camiones += r.camiones
        res.filas03 += r.filas03
        res.filas04 += r.filas04
        res.placed += r.placed
        res.pallets += r.pallets
        res.por_caja.update(r.por_caja)
        res.sin_medidas += [x for x in r.sin_medidas if x not in res.sin_medidas]
        res.sin_ubicar.update(r.sin_ubicar)
        res.avisos += [(f"[{fl or 'sin flujo'}] " if len(nombres) > 1 else "") + a for a in r.avisos]
    res.avisos.append("Flujos en camiones separados: " + " | ".join(
        f"{fl or 'sin flujo'}: " + ", ".join(sorted({c.tipo for c in res.camiones if any(
            p.get('flujo') == fl and p['vehiculo'] == c.numero - cam_offset for p in res.pallets)})) for fl in nombres) + ".")
    return res


def cubicaje_sda_predistribuido(posiciones: list[Posicion], predist: list[FilaPredist],
                                cache: dict[str, Dims], pal_L: float, pal_W: float, pal_H: float,
                                usa_caja_master: bool, cliente: str, pasa_filtro=None,
                                cam_offset: int = 0, hibrido: bool | None = None,
                                orientacion: str = "excel", capacidad: str = "geometria",
                                kits: dict | None = None, kits_mezclar: bool = False,
                                mezclar: bool = False, vehiculo_propio: bool = False,
                                mezclar_flujos: list[str] | None = None) -> Resultado:
    """SDA predistribuido. Por defecto los pallets son de UNA sola sucursal (mono-sucursal): lo que queda casi solo en el
    último pallet de una sucursal sigue siendo un pallet de esa sucursal. Con `mezclar` (el marcador Mix) los conchos de
    varias sucursales se juntan en pallets compartidos para ahorrar espacio.

    Con varios flujos y `vehiculo_propio`, cada flujo se cubica aparte y va en sus propios camiones (el primero en los
    primeros). `mezclar_flujos` dice en qué flujos se juntan las cajas sueltas de varias sucursales; sin él, rige `mezclar`."""
    if vehiculo_propio:
        nombres = list(dict.fromkeys(str(getattr(f, "flujo", "") or "").strip().upper() for f in predist))
        if len(nombres) > 1:
            return _por_flujo(nombres, posiciones, predist, cache, pal_L, pal_W, pal_H, usa_caja_master, cliente, pasa_filtro,
                              cam_offset, hibrido, orientacion, capacidad, kits, kits_mezclar, mezclar, mezclar_flujos)
    from .kits import armar_pallets_kit, separar_kits_predist
    res = Resultado(modo="SDA PREDISTRIBUIDO")
    restric = restricciones_sda()
    posiciones, predist, lineas_kit = separar_kits_predist(posiciones, predist, kits, pasa_filtro)
    bloques, sin_medidas, fuera = construir_bloques_predist(predist, posiciones, cache,
                                                            usa_caja_master, pasa_filtro)
    res.sin_medidas = sin_medidas
    if fuera:
        res.avisos.append("SKU del reparto que no están en el pedido: " + ", ".join(fuera))
    from .sda import avisos_sueltas
    res.avisos += avisos_sueltas(bloques, cache)
    if not bloques and not lineas_kit:
        res.avisos.append("Sin SKUs cubicables en SDA Predistribuido.")
        return res

    from .sda import grilla_simple, orientar_pallet, _items_de_pallet
    tabla = capacidad == "tabla"
    # La orientación acomoda las cajas dentro del pallet; la estiba en el camión no cambia
    pack_L, pack_W = orientar_pallet(pal_L, pal_W, orientacion, bloques, restric, pal_H)
    calcular_capacidades(bloques, pack_L, pack_W, pal_H, restric, cache, tabla)
    res.avisos += avisos_no_caben(bloques, pal_L, pal_W)
    hibrido = es_cliente_hibrido(cliente) if hibrido is None else bool(hibrido)
    if hibrido:
        res.avisos.append(f"{cliente}: cliente híbrido, los conchos van a piso (sin pallets mix).")
    flujos = list(dict.fromkeys(str(getattr(f, "flujo", "") or "").strip().upper() for f in predist))   # en el orden del archivo
    flujos = [f for f in flujos if any(b.flujo == f for b in bloques)]
    varios_flujos = len(flujos) > 1
    pallets, _pool, piso = armar_pallets_por_sucursal(bloques, hibrido, mezclar, flujos)
    if tabla:
        pallets = [p for p in pallets if sum(n for _, n in p.contenido) > 0]
        placements = {i: grilla_simple(_items_de_pallet(p, bloques), pack_L, pack_W)
                      for i, p in enumerate(pallets)}
    else:
        pallets, placements = validar_pallets(pallets, bloques, pack_L, pack_W, pal_H, restric,
                                              misma_sucursal=True)
    if mezclar and not hibrido and not tabla and not varios_flujos:       # con Mix, las cajas que quedaron solas en un pallet se juntan entre sucursales
        pallets, placements, ahorrados = consolidar_conchos(pallets, placements, bloques, pack_L, pack_W, pal_H, restric)
        if ahorrados > 0:
            res.avisos.append(f"Se juntaron en pallets compartidos las cajas que quedaban casi solas en su pallet "
                              f"({ahorrados} pallets menos). Cada fila del detalle indica de qué sucursal es cada caja.")
    if lineas_kit:                      # kits completos en pallets propios, por sucursal
        kp, kplc, kpiso, kav, ksm = armar_pallets_kit(lineas_kit, cache, bloques, pack_L, pack_W, pal_H, restric,
                                                      mezclar=kits_mezclar)
        for pk, plk in zip(kp, kplc):
            placements[len(pallets)] = plk
            pallets.append(pk)
        piso = list(piso) + kpiso
        res.avisos += kav
        res.sin_medidas += [x for x in ksm if x not in res.sin_medidas]
    if not pallets and not piso:
        res.avisos.append("SDA Predistribuido: sin pallets resultantes.")
        return res
    from .sda import ordenar_por_llenado
    vol_pal = pack_L * pack_W * pal_H
    if varios_flujos:      # cada flujo va en su tramo del camión: el primero al fondo, el siguiente hacia la puerta
        orden_p, plc_n = [], {}
        for fl in flujos:
            sel = [i for i, p in enumerate(pallets) if p.flujo == fl]
            sub_p, sub_plc = ordenar_por_llenado([pallets[i] for i in sel], {k: placements.get(i, []) for k, i in enumerate(sel)},
                                                 bloques, vol_pal)
            for k, p in enumerate(sub_p):
                plc_n[len(orden_p)] = sub_plc.get(k, [])
                orden_p.append(p)
        pallets, placements = orden_p, plc_n
        res.avisos.append("Flujos separados, sin mezclar en pallets: " + " → ".join(
            f"{fl or 'sin flujo'} ({sum(1 for p in pallets if p.flujo == fl)} pallets)" for fl in flujos)
            + ". Se carga primero el primero (al fondo) y después el siguiente.")
    else:
        pallets, placements = ordenar_por_llenado(pallets, placements, bloques, vol_pal)   # completos al fondo

    vehiculos = asignar_vehiculos(len(pallets), pal_L, pal_W)
    colocados, filas04, geo = ubicar_pallets(pallets, placements, bloques, vehiculos, pal_L, pal_W,
                                             girar=(pack_L, pack_W) != (pal_L, pal_W))
    for f, (p, bi) in zip(filas04, [(p, bi) for p in pallets for bi, n in p.contenido if n > 0]):
        if not f.sucursal:               # los kits traen la sucursal en su pallet; el resto, en su bloque
            suc = getattr(p, "sucursal", "")
            f.sucursal = getattr(bloques[bi], "sucursal", "") or ("" if suc == "~" else suc)
    piso_pl, piso_filas, vehiculos = cargar_piso(piso, bloques, vehiculos, geo, pal_W,
                                                 restricciones_piso())
    res.placed = colocados + piso_pl
    res.por_caja = {"C" + b.cod: b.cm_por_caja for b in bloques if b.tipo == "Caja" and b.cm_por_caja > 1}
    res.filas04 = filas04 + piso_filas
    res.pallets = [{"numero": i + 1, "tipo": getattr(p, "tipo", "Mono-Suc"),
                    "sucursal": getattr(p, "sucursal", ""), "flujo": getattr(p, "flujo", ""),
                    "vehiculo": geo.get(i + 1, {}).get("veh", 0),
                    "x": geo.get(i + 1, {}).get("x", 0.0), "y": geo.get(i + 1, {}).get("y", 0.0),
                    "dl": pal_W, "dw": pal_L} for i, p in enumerate(pallets)]

    for v in vehiculos:
        del_cam = [p for p in res.placed if p.container == v.numero]
        if not del_cam:
            continue
        vol_cam = v.L * v.w * v.h / 1_000_000.0 or 1.0
        res.camiones.append(Camion(numero=v.numero + cam_offset, tipo=v.tipo, L=v.L, w=v.w, h=v.h))
        agg: list[dict] = []
        for p in del_cam:
            b = bloques[p.fila] if 0 <= p.fila < len(bloques) else None
            cod = b.cod if b else p.cod
            suc = b.sucursal if b else ""
            f = next((a for a in agg if a["cod"] == cod and a["suc"] == suc), None)
            if f is None:
                f = {"cod": cod, "desc": b.desc if b else p.desc, "u": 0, "v": 0.0,
                     "fila": p.fila, "suc": suc, "ped": b.pedido if b else p.ped}
                agg.append(f)
            f["u"] += p.n * (max(b.cm_por_caja, 1) if b else 1)
            f["v"] += p.volM3
        acum = 0.0
        for a in agg:
            acum += a["v"]
            res.filas03.append(Fila03(
                camion=v.numero + cam_offset, tipo_camion=v.tipo, cap_m3=vb_round(vol_cam, 2),
                sku=a["cod"], descripcion=a["desc"], unidades=a["u"], ocup_linea=a["v"] / vol_cam,
                ocup_acum=acum / vol_cam, libre_m3=vb_round(vol_cam - acum, 2),
                fila_origen=a["fila"], tipo_carga=f"Sucursal {a['suc']}", pedido=a["ped"],
                pedidos_camion="", sucursal=a["suc"]))
    return res
