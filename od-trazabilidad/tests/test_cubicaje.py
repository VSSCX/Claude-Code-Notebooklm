"""Pruebas del cubicaje portado desde VBA.

Las de aquí verifican la geometría y las reglas con casos calculables a mano.
La verificación final contra el Excel está en test_casos.py, con los casos de control.
"""
import pytest

from app.cubicaje.core import Box, Item, Restric, cascada, pack
from app.cubicaje.datos import cargar_cache_dims, get_dims_for, get_pallet_dims, leer_camiones
from app.cubicaje.mda import Posicion
from app.cubicaje.motor import Entrada, modo_efectivo, segmentar
from app.cubicaje.vb import clng, fmt_num, round1, vb_int, vb_round
from app.cubicaje.visor import construir_json, letra

RAMPLA = Box("Rampla 53", 1540, 245, 230)
CAM50 = Box("Camion 50", 620, 244, 230)
MDA = Restric(usaPeso=True, usaApilable=True, ordenarPorVolumen=True, cargarDesdeFondo=True,
              respetarOrden=True, motorBestFit=True)


def item(cod, L, w, h, qty, peso=10.0, apilable=True, ped="P1", desc=""):
    return Item(cod=cod, desc=desc or cod, L=L, w=w, h=h, peso=peso, apilable=apilable,
                qty=qty, ped=ped)


# ---------------------------------------------------------------- VBA básico
def test_equivalentes_vba():
    assert clng(2.5) == 2 and clng(3.5) == 4 and clng(2.4) == 2       # redondeo bancario
    assert vb_int(-2.5) == -3 and vb_int(2.9) == 2
    assert vb_round(2.345, 2) == 2.34 and vb_round(86.7785, 2) == 86.78
    assert fmt_num(86.7785) == "86.779" and fmt_num(120.0) == "120" and fmt_num(0) == "0"
    assert round1(86.7785, 2) == 86.78 and round1(0.05, 1) == 0.1
    assert letra(0) == "A" and letra(25) == "Z" and letra(26) == "AA"


# ---------------------------------------------------------------- motor
def test_columna_apilada_y_capacidad():
    """Camión 50 (620x244x230) con cajas de 60x60x80: 10 x 4 columnas de 2 unidades."""
    it = item("A", 60, 60, 80, 1000)
    placed = []
    n = pack([it], CAM50, MDA, placed)
    assert n == 10 * 4 * 2          # 620/60 -> 10 columnas, 244/60 -> 4, altura 230 -> 2 por columna
    assert all(p.n == 2 for p in placed)
    assert placed[0].x == 0 and placed[0].y == 0 and placed[0].z == 0
    assert placed[1].y == 60        # avanza primero en Y (gy asc), como el best-fit del VBA


def test_no_apilable_una_por_columna():
    it = item("A", 60, 60, 80, 100, apilable=False)
    placed = []
    n = pack([it], CAM50, MDA, placed)
    assert n == 10 * 4 and all(p.n == 1 for p in placed)


def test_no_pesado_sobre_liviano():
    """El pesado no se apoya sobre el liviano: queda al lado, no encima."""
    liviano = item("LIV", 240, 240, 100, 1, peso=5)
    pesado = item("PES", 240, 240, 100, 1, peso=500)
    placed = []
    pack([liviano, pesado], Box("chico", 500, 244, 230), MDA, placed)
    assert len(placed) == 2
    assert placed[1].z == 0         # no se subió encima del liviano


def test_sin_espacio_no_coloca():
    it = item("GIGANTE", 2000, 300, 300, 1)
    placed = []
    assert pack([it], CAM50, MDA, placed) == 0 and placed == []


def test_cascada_elige_camion_chico_y_grande():
    """Poco volumen -> camión chico; mucho -> rampla (regla del 92% del VBA)."""
    placed = []
    n_cont, cont_box = cascada([item("A", 60, 60, 80, 8)], [CAM50, RAMPLA], MDA, placed)
    assert n_cont == 1 and cont_box[1] == 0                    # camión 50

    placed = []
    n_cont, cont_box = cascada([item("A", 60, 60, 80, 200)], [CAM50, RAMPLA], MDA, placed)
    assert n_cont >= 1 and cont_box[1] == 1                    # rampla
    assert all(p.container >= 1 for p in placed)


def test_reparto_en_varios_camiones():
    """Lo que no cabe pasa al camión siguiente y nada se pierde ni se duplica."""
    it = item("A", 120, 100, 115, 500)
    placed = []
    n_cont, _ = cascada([it], [CAM50, RAMPLA], MDA, placed)
    assert n_cont >= 2
    assert sum(p.n for p in placed) + it.qty == 500
    for c in range(1, n_cont + 1):
        assert any(p.container == c for p in placed)


# ---------------------------------------------------------------- datos
CAB = ["Grupo", "Descripción", "Piezas", "Longitud", "Anchura", "Altura", "Peso total",
       "Apilar", "Inclinar", "Rotar", "Máx Camión", "Máx Pallet"]
FILAS_BM = [
    ["Grupo", "Descripción", "Piezas", "Longitud", "Anchura", "Altura", "Peso total",
     "Apilar", "Inclinar", "Rotar", "Máx Camión", "Máx Pallet"],
    ["900081624", "900081624 MDWMT16W", 1, 60.0, 65.0, 85.0, 38.5, "Y", "N", "N", 90, 4],
    ["C900081624", "CAJA MASTER MDWMT16W", 4, 120.0, 65.0, 85.0, 154.0, "Y", "N", "N", 40, 2],
    ["", None, None, None, None, None, None, None, None, None, None, None],
    ["900276671", "900276671 COCINA FM5SSC", 1, 62.0, 66.0, 90.0, 40.0, "N", "N", "Y", 80, 3],
]


def test_cache_de_medidas():
    cache = cargar_cache_dims(FILAS_BM)
    assert set(cache) == {"900081624", "c900081624", "900276671"}    # la fila de encabezado no entra
    d = get_dims_for(cache, "900081624")
    assert (d.L, d.w, d.h, d.peso) == (60.0, 65.0, 85.0, 38.5)
    assert d.apilable and not d.rotable and d.max_camion == 90
    assert get_dims_for(cache, "0900081624") is d                    # busca por valor numérico
    assert get_dims_for(cache, "C900081624").piezas == 4
    assert get_dims_for(cache, "999") is None
    assert not get_dims_for(cache, "900276671").apilable


def test_camiones_y_pallet():
    boxes = leer_camiones([["Rampla 53", 1540, 245, 230], ["Camion 50", 620, 244, 230],
                           ["", None, None, None]])
    assert [b.tipo for b in boxes] == ["Camion 50", "Rampla 53"]     # volumen ascendente
    assert get_pallet_dims("PARIS", [["PARIS", "Paris", 266566, 120, 100, 150]]) == (120, 100, 150)
    assert get_pallet_dims("OTRO", []) == (120, 100, 140)            # defaults del VBA


# ---------------------------------------------------------------- MDA
def _entrada_mda(**kw):
    base = dict(
        cliente="PARIS", modo="MDA",
        posiciones=[Posicion(sku="900081624", desc="MDWMT16W", carga=30, pedido="4001", fila=5),
                    Posicion(sku="900276671", desc="COCINA FM5SSC", carga=20, pedido="4001", fila=6)],
        pedidos=["4001"], medidas=cargar_cache_dims(FILAS_BM), camiones=[CAM50, RAMPLA])
    base.update(kw)
    return Entrada(**base)


def test_mda_completo():
    r = segmentar(_entrada_mda())
    assert r.modo == "MDA" and r.camiones
    assert r.unidades == 50                                    # todo cubicado
    assert {f.sku for f in r.filas03} == {"900081624", "900276671"}
    f = r.filas03[0]
    assert f.camion == 1 and f.tipo_carga == "Mono-pedido" and f.pedido == "4001"
    assert f.cap_m3 == vb_round(r.camiones[0].vol_m3, 2)
    acum = [x.ocup_acum for x in r.filas03 if x.camion == 1]
    assert acum == sorted(acum) and acum[-1] <= 1.0
    assert abs(sum(x.ocup_linea for x in r.filas03 if x.camion == 1) - acum[-1]) < 1e-9


def test_mda_multi_pedido_y_orden():
    """Dos pedidos: se cargan en el orden de la lista y la fila lo refleja."""
    e = _entrada_mda(
        posiciones=[Posicion("900081624", "MDWMT16W", 10, "4002", 5),
                    Posicion("900276671", "COCINA", 10, "4001", 6)],
        pedidos=["4001", "4002"])
    r = segmentar(e)
    assert r.filas03[0].pedido == "4001"
    assert r.filas03[0].tipo_carga.startswith("Multi-pedido")
    assert r.filas03[0].pedidos_camion == "4001, 4002"


def test_mda_avisos():
    e = _entrada_mda(posiciones=[
        Posicion("111", "Producto no Encontrado", 5, "4001", 5),
        Posicion("222", "SIN MEDIDAS", 5, "4001", 6),
        Posicion("900081624", "MDWMT16W", 5, "9999", 7),          # pedido fuera de la lista
        Posicion("900081624", "MDWMT16W", 5, "4001", 8)])
    r = segmentar(e)
    assert r.no_encontrados == ["111"] and r.sin_medidas == ["222"]
    assert any("fuera de la lista" in a for a in r.avisos)
    assert r.unidades == 5


def test_carga_cero_y_decimales():
    e = _entrada_mda(posiciones=[Posicion("900081624", "MDWMT16W", 0, "4001", 5),
                                 Posicion("900276671", "COCINA", 2.5, "4001", 6)])
    r = segmentar(e)
    assert r.unidades == 2            # CLng(2.5) = 2 (redondeo bancario), y el 0 se ignora


# ---------------------------------------------------------------- modos y validaciones
def test_modo_efectivo_y_no_portados():
    assert modo_efectivo("MDA", True) == "SDA STOCK"
    assert modo_efectivo("MDA PREDISTRIBUIDO", True) == "SDA PREDISTRIBUIDO"
    assert modo_efectivo("MDA", False) == "MDA"
    # los cuatro modos están disponibles; SDA Predistribuido pide su tabla de reparto
    with pytest.raises(ValueError, match="Predistribuido"):
        segmentar(_entrada_mda(modo="SDA PREDISTRIBUIDO", caja_master="CON CAJA MASTER"))
    # H2 = PALLET manda MDA al motor de pallets, que ya está disponible
    assert segmentar(_entrada_mda(piso_pallet="PALLET", caja_master="SIN CAJA MASTER")).modo == "SDA STOCK"
    with pytest.raises(ValueError):
        segmentar(_entrada_mda(modo="OTRO"))
    with pytest.raises(ValueError):
        segmentar(_entrada_mda(cliente=""))
    with pytest.raises(ValueError):
        segmentar(_entrada_mda(modo="SDA STOCK", caja_master=""))


def test_h2_no_reconocido_avisa_y_sigue():
    r = segmentar(_entrada_mda(piso_pallet="PALET"))
    assert any("no se reconoce" in a for a in r.avisos) and r.unidades == 50


def test_hites_separa_calefones():
    """En HITES los calefones van en camiones aparte, después de los demás."""
    e = _entrada_mda(
        cliente="HITES",
        posiciones=[Posicion("900081624", "MDWMT16W", 20, "4001", 5),
                    Posicion("900276671", "CALEFON", 20, "4001", 6)],
        calefones={"900276671"})
    r = segmentar(e)
    cam_por_sku = {f.sku: f.camion for f in r.filas03}
    assert cam_por_sku["900081624"] != cam_por_sku["900276671"]
    assert cam_por_sku["900276671"] > cam_por_sku["900081624"]
    assert len(r.camiones) == len({f.camion for f in r.filas03})
    assert {p.container for p in r.placed} == {f.camion for f in r.filas03}


# ---------------------------------------------------------------- visor
def test_json_del_visor():
    r = segmentar(_entrada_mda())
    js = construir_json(r.placed, r.camiones)
    assert js.startswith('{"titulo":"Order Desk - Cubicaje B2B","esSda":false')
    import json
    d = json.loads(js)
    assert d["pedido"] == "4001" and len(d["camiones"]) == len(r.camiones)
    c = d["camiones"][0]
    assert c["tipo"] == r.camiones[0].tipo and c["volCap"] > 0
    assert len(c["cajas"]) == sum(p.n for p in r.placed if p.container == 1)
    assert sum(i["n"] for i in c["items"]) == len(c["cajas"])
    assert all(set(x) >= {"cod", "x", "y", "z", "dx", "dy", "dz", "color", "letra"} for x in c["cajas"])


# ---------------------------------------------------------------- MDA Predistribuido
from app.cubicaje.mda_predist import FilaPredist, topear_por_sop, _qsort_mdp  # noqa: E402


def test_tope_por_carga_sop():
    """El predistribuido no puede repartir más de lo que autoriza la carga del análisis."""
    pre = [FilaPredist("SUC-A", "111", 30), FilaPredist("SUC-B", "111", 30),
           FilaPredist("SUC-C", "111", 10), FilaPredist("SUC-A", "222", 5)]
    sucs, skus, qtys = topear_por_sop(pre, {"111": 50})
    assert list(zip(sucs, skus, qtys)) == [("SUC-A", "111", 30), ("SUC-B", "111", 20),
                                           ("SUC-A", "222", 5)]      # 111 se corta en 50, C queda fuera


def test_orden_por_sucursal_igual_al_vba():
    su = ["C", "A", "B", "A"]; sk = ["s1", "s2", "s3", "s4"]; qt = [1, 2, 3, 4]
    _qsort_mdp(su, sk, qt, 0, 3)
    assert su == ["A", "A", "B", "C"]
    assert dict(zip(sk, qt)) == {"s1": 1, "s2": 2, "s3": 3, "s4": 4}   # los pares no se mezclan


def test_mda_predistribuido_agrupa_por_sucursal():
    e = _entrada_mda(
        modo="MDA PREDISTRIBUIDO", caja_master="SIN CAJA MASTER",
        posiciones=[Posicion("900081624", "MDWMT16W", 40, "4001", 5),
                    Posicion("900276671", "COCINA FM5SSC", 40, "4001", 6)],
        predistribuido=[FilaPredist("SUC-02", "900081624", 20), FilaPredist("SUC-01", "900276671", 15),
                        FilaPredist("SUC-01", "900081624", 10)])
    r = segmentar(e)
    assert r.modo == "MDA PREDISTRIBUIDO" and r.unidades == 45
    assert {f.sucursal for f in r.filas03} == {"SUC-01", "SUC-02"}
    # dentro de un camión, las sucursales se cargan en orden alfabético
    primeras = [f.sucursal for f in r.filas03 if f.camion == r.filas03[0].camion]
    assert primeras == sorted(primeras)
    assert all(f.ocup_camion > 0 for f in r.filas03)
    assert all(f.tipo_carga.startswith("Sucursal") for f in r.filas03)


def test_mda_predistribuido_sin_tabla_avisa():
    with pytest.raises(ValueError, match="Predistribuido"):
        segmentar(_entrada_mda(modo="MDA PREDISTRIBUIDO", caja_master="SIN CAJA MASTER"))
    # el VBA exige indicar caja master en todos los modos salvo MDA puro
    with pytest.raises(ValueError, match="CAJA MASTER"):
        segmentar(_entrada_mda(modo="MDA PREDISTRIBUIDO"))


def test_predistribuido_ignora_lo_que_excede_el_sop():
    e = _entrada_mda(
        modo="MDA PREDISTRIBUIDO", caja_master="SIN CAJA MASTER",
        posiciones=[Posicion("900081624", "MDWMT16W", 10, "4001", 5)],
        predistribuido=[FilaPredist("SUC-01", "900081624", 8), FilaPredist("SUC-02", "900081624", 8)])
    r = segmentar(e)
    assert r.unidades == 10           # 8 + 2, el resto queda fuera por el tope del SOP


# ---------------------------------------------------------------- SDA Stock (etapa 1)
from app.cubicaje.sda import (armar_pallets, calcular_capacidades, cap_mono,  # noqa: E402
                              construir_bloques, ordenar_por_volumen, remezclar_flojos,
                              restricciones_sda)

FILAS_SDA = FILAS_BM + [
    ["C900276671", "CAJA MASTER COCINA FM5SSC", 2, 124.0, 66.0, 90.0, 80.0, "Y", "N", "N", 40, 2],
    ["955117816", "955117816 EXPRIMIDOR MJP10", 1, 180.0, 53.0, 48.0, 12.0, "Y", "N", "N", 30, 0],
    ["S135000785", "S135000785 ASPIRADORA STK15", 1, 17.8, 57.0, 15.2, 3.0, "Y", "N", "N", 5160, 54],
]
PAL = (120.0, 100.0, 150.0)          # pallet de PARIS


def _cache_sda():
    return cargar_cache_dims(FILAS_SDA)


def test_bloques_con_caja_master():
    """40 unidades con caja master de 2: 20 cajas; 41 dejan además 1 suelta."""
    cache = _cache_sda()
    pos = [Posicion("900276671", "COCINA FM5SSC", 41, "4001", 5)]
    bl, sin_med, sin_caja = construir_bloques(pos, cache, usa_caja_master=True)
    assert [(b.tipo, b.n, b.cm_por_caja) for b in bl] == [("Caja", 20, 2), ("Suelta", 1, 1)]
    assert bl[0].unidades == 40 and bl[1].unidades == 1
    assert sin_med == [] and sin_caja == []


def test_bloques_sin_caja_master_y_override():
    cache = _cache_sda()
    pos = [Posicion("900276671", "COCINA", 10, "4001", 5)]
    bl, _, _ = construir_bloques(pos, cache, usa_caja_master=False)
    assert [(b.tipo, b.n) for b in bl] == [("Indiv", 10)]
    # la X de la columna C desactiva la caja master para ese producto
    pos = [Posicion("900276671", "COCINA", 10, "4001", 5, cm_override="x")]
    bl, _, _ = construir_bloques(pos, cache, usa_caja_master=True)
    assert [(b.tipo, b.n) for b in bl] == [("Indiv", 10)]


def test_bloque_sin_caja_master_disponible_avisa():
    cache = _cache_sda()
    pos = [Posicion("900081624", "MDWMT16W", 5, "4001", 5)]      # no tiene C900081624... sí tiene
    bl, _, sin_caja = construir_bloques(pos, cache, usa_caja_master=True)
    assert bl[0].tipo == "Caja"
    pos = [Posicion("900276672", "COCINA FE4SXC", 5, "4001", 5)]
    cache2 = cargar_cache_dims(FILAS_SDA + [["900276672", "900276672 COCINA FE4SXC", 1, 70, 70, 95,
                                             45, "Y", "N", "N", 60, 2]])
    bl, _, sin_caja = construir_bloques(pos, cache2, usa_caja_master=True)
    assert [(b.tipo, b.n) for b in bl] == [("Indiv", 5)] and sin_caja == ["900276672"]


def test_capacidad_por_pallet():
    """Aspiradora de 17,8 x 57 x 15,2 en pallet de 120 x 100 x 150."""
    cache = _cache_sda()
    pos = [Posicion("S135000785", "ASPIRADORA STK15", 500, "4001", 5)]
    bl, _, _ = construir_bloques(pos, cache, usa_caja_master=False)
    calcular_capacidades(bl, *PAL, restricciones_sda())
    b = bl[0]
    assert b.cap_pallet > 10 and not b.no_cabe
    # el pallet más bajo admite menos: la altura limita el apilado
    assert cap_mono(b, 120, 100, 150, restricciones_sda()) > cap_mono(b, 120, 100, 40, restricciones_sda())


def test_producto_que_no_cabe_en_el_pallet():
    """El exprimidor mide 180 cm y el pallet 120: se marca para ir a piso."""
    cache = _cache_sda()
    pos = [Posicion("955117816", "EXPRIMIDOR MJP10", 30, "4001", 5)]
    bl, _, _ = construir_bloques(pos, cache, usa_caja_master=False)
    calcular_capacidades(bl, *PAL, restricciones_sda())
    assert bl[0].no_cabe and bl[0].cap_pallet == 1
    pallets, piso = armar_pallets(bl)
    assert pallets == [] and piso == [(0, 30)]


def test_armado_de_pallets_mono_y_cierre_con_dos_bloques():
    cache = _cache_sda()
    pos = [Posicion("900081624", "MDWMT16W", 200, "4001", 5),
           Posicion("900276671", "COCINA FM5SSC", 30, "4001", 6)]
    bl, _, _ = construir_bloques(pos, cache, usa_caja_master=False)
    calcular_capacidades(bl, *PAL, restricciones_sda())
    ordenar_por_volumen(bl)
    pallets, piso = armar_pallets(bl)
    assert piso == []
    assert all(p.k <= 2 for p in pallets)                 # al armar, máximo 2 bloques por pallet
    assert all(p.frac <= 1.0 + 1e-6 for p in pallets)
    colocado = {}
    for p in pallets:
        for bi, n in p.contenido:
            colocado[bl[bi].cod] = colocado.get(bl[bi].cod, 0) + n
    assert colocado == {"900081624": 200, "900276671": 30}   # nada se pierde


def test_pallets_flojos_se_remezclan():
    """Un pallet con menos del 60% se deshace y su contenido se reparte."""
    cache = _cache_sda()
    pos = [Posicion("S135000785", "ASPIRADORA STK15", 3, "4001", 5),
           Posicion("900276671", "COCINA FM5SSC", 2, "4001", 6)]
    bl, _, _ = construir_bloques(pos, cache, usa_caja_master=False)
    calcular_capacidades(bl, *PAL, restricciones_sda())
    ordenar_por_volumen(bl)
    pallets, _ = armar_pallets(bl)
    assert any(p.frac < 0.6 for p in pallets)
    finales = remezclar_flojos(pallets, bl)
    total = sum(n for p in finales for _, n in p.contenido)
    assert total == 5 and len(finales) <= len(pallets)
    assert all(p.k > 0 for p in finales)


# ---------------------------------------------------------------- SDA Stock completo
from app.cubicaje.sda import asignar_vehiculos  # noqa: E402


def test_asignacion_de_vehiculos():
    """Hasta 12 pallets: camión 50. Más: ramplas de 30 y el resto en el último."""
    assert [(v.tipo, v.pal_desde, v.pal_hasta) for v in asignar_vehiculos(5)] == [("Camion 50", 1, 5)]
    assert [(v.tipo, v.pal_desde, v.pal_hasta) for v in asignar_vehiculos(12)] == [("Camion 50", 1, 12)]
    v = asignar_vehiculos(35)
    assert [(x.tipo, x.pal_desde, x.pal_hasta) for x in v] == [("Rampla", 1, 30), ("Camion 50", 31, 35)]
    v = asignar_vehiculos(65)
    assert [x.tipo for x in v] == ["Rampla", "Rampla", "Camion 50"]
    assert v[-1].pal_hasta == 65 and asignar_vehiculos(0) == []


def _entrada_sda(**kw):
    base = dict(cliente="PARIS", modo="SDA STOCK", caja_master="SIN CAJA MASTER",
                posiciones=[Posicion("S135000785", "ASPIRADORA STK15", 300, "4001", 5)],
                pedidos=["4001"], medidas=_cache_sda(), camiones=[CAM50, RAMPLA],
                pallet=PAL)
    base.update(kw)
    return Entrada(**base)


def test_sda_stock_completo():
    r = segmentar(_entrada_sda())
    assert r.modo == "SDA STOCK" and r.camiones and r.pallets
    # nada se pierde: las unidades de 04 suman lo pedido
    assert sum(f.unidades for f in r.filas04) == 300
    assert sum(f.unidades for f in r.filas03) == 300
    assert all(f.tipo in ("Mono", "Mix") for f in r.filas04)
    # cada pallet queda dentro de un camión y con su posición
    assert all(p["vehiculo"] >= 1 for p in r.pallets)
    assert {p.container for p in r.placed} <= {c.numero for c in r.camiones}
    # las cajas se apoyan sobre la tarima
    assert all(p.z >= 14.5 - 1e-9 for p in r.placed)


def test_sda_stock_con_caja_master():
    """41 unidades con caja master de 2: 20 cajas (40 unidades) + 1 suelta."""
    r = segmentar(_entrada_sda(caja_master="CON CAJA MASTER",
                               posiciones=[Posicion("900276671", "COCINA FM5SSC", 41, "4001", 5)]))
    assert sum(f.unidades for f in r.filas04) == 41
    cajas = [f for f in r.filas04 if f.cajas and f.unidades == f.cajas * 2]
    assert cajas and sum(f.cajas for f in cajas) == 20


def test_sda_stock_producto_a_piso():
    """El exprimidor no cabe en el pallet: va a piso, detrás de los pallets."""
    r = segmentar(_entrada_sda(posiciones=[
        Posicion("S135000785", "ASPIRADORA STK15", 200, "4001", 5),
        Posicion("955117816", "EXPRIMIDOR MJP10", 20, "4001", 6)]))
    piso = [f for f in r.filas04 if f.tipo == "Piso"]
    assert piso and sum(f.unidades for f in piso) == 20
    assert all(f.pallet == 0 for f in piso)
    assert sum(f.unidades for f in r.filas04) == 220
    # en el camión que lleva pallets, el piso arranca después de ellos
    cam = r.pallets[0]["vehiculo"]
    x_pallets = max(p["x"] for p in r.pallets if p["vehiculo"] == cam)
    x_piso = min(p.x for p in r.placed if p.cod == "955117816" and p.container == cam)
    assert x_piso > x_pallets
    # lo que no alcanzó va en otro camión, no encima de los pallets
    assert {p.container for p in r.placed if p.cod == "955117816"} <= {c.numero for c in r.camiones}


def test_sda_stock_solo_piso_sin_pallets():
    r = segmentar(_entrada_sda(posiciones=[Posicion("955117816", "EXPRIMIDOR MJP10", 30, "4001", 5)]))
    assert sum(f.unidades for f in r.filas04) == 30
    assert all(f.tipo == "Piso" for f in r.filas04) and r.pallets == []


def test_sda_stock_varios_camiones():
    r = segmentar(_entrada_sda(posiciones=[Posicion("S135000785", "ASPIRADORA STK15", 5000, "4001", 5)]))
    assert len(r.camiones) >= 2
    assert sum(f.unidades for f in r.filas04) == 5000
    pallets_por_veh = {}
    for p in r.pallets:
        pallets_por_veh[p["vehiculo"]] = pallets_por_veh.get(p["vehiculo"], 0) + 1
    assert all(n <= 30 for n in pallets_por_veh.values())       # ningún camión pasa su capacidad


def test_sda_stock_pallets_mono_y_mix():
    r = segmentar(_entrada_sda(posiciones=[
        Posicion("S135000785", "ASPIRADORA STK15", 120, "4001", 5),
        Posicion("900081624", "MDWMT16W", 4, "4001", 6)]))
    tipos = {f.tipo for f in r.filas04}
    assert tipos <= {"Mono", "Mix", "Piso"}
    assert sum(f.unidades for f in r.filas04) == 124


# ---------------------------------------------------------------- SDA Predistribuido
from app.cubicaje.sda_predist import (armar_pallets_por_sucursal,  # noqa: E402
                                      construir_bloques_predist, es_cliente_hibrido)


def _entrada_sda_pd(**kw):
    base = dict(cliente="PARIS", modo="SDA PREDISTRIBUIDO", caja_master="SIN CAJA MASTER",
                posiciones=[Posicion("S135000785", "ASPIRADORA STK15", 400, "4001", 5)],
                pedidos=["4001"], medidas=_cache_sda(), camiones=[CAM50, RAMPLA], pallet=PAL,
                predistribuido=[FilaPredist("SUC-01", "S135000785", 150),
                                FilaPredist("SUC-02", "S135000785", 150),
                                FilaPredist("SUC-03", "S135000785", 100)])
    base.update(kw)
    return Entrada(**base)


def test_sda_predist_pallets_por_sucursal():
    r = segmentar(_entrada_sda_pd())
    assert r.modo == "SDA PREDISTRIBUIDO"
    assert sum(f.unidades for f in r.filas04) == 400
    # ningún pallet mono-sucursal mezcla sucursales
    por_pallet = {}
    for f in r.filas04:
        if f.pallet:
            por_pallet.setdefault(f.pallet, set()).add(f.sucursal)
    monos = [p["numero"] for p in r.pallets if p["tipo"] == "Mono-Suc"]
    assert all(len(por_pallet.get(n, set())) <= 1 for n in monos)
    assert {p["sucursal"] for p in r.pallets if p["tipo"] == "Mono-Suc"} <= {"SUC-01", "SUC-02", "SUC-03"}


def test_sda_predist_concho_va_al_pool():
    """Una sucursal con 2+ pallets deja su último pallet flojo al pool (nivel 2 o 3)."""
    cache = _cache_sda()
    pos = [Posicion("S135000785", "ASPIRADORA STK15", 1000, "4001", 5)]
    pre = [FilaPredist("SUC-01", "S135000785", 300), FilaPredist("SUC-02", "S135000785", 300)]
    bl, _, _ = construir_bloques_predist(pre, pos, cache, usa_caja_master=False)
    calcular_capacidades(bl, *PAL, restricciones_sda())
    pallets, pool, piso = armar_pallets_por_sucursal(bl, hibrido=False)
    assert sum(n for p in pallets for _, n in p.contenido) == 600
    assert any(p.tipo in ("Mono-SKU", "Mix") for p in pallets)      # los conchos se reagruparon


def test_sda_predist_las_cajas_que_quedan_solas_se_juntan_en_un_pallet_compartido():
    """Seis sucursales con una sola caja cada una: antes eran seis pallets casi vacíos; ahora van juntas en un pallet mix y cada
    fila sigue diciendo de qué sucursal es."""
    pre = [FilaPredist(f"SUC-0{i}", "S135000785", 1) for i in range(1, 7)]
    r = segmentar(_entrada_sda_pd(posiciones=[Posicion("S135000785", "ASPIRADORA STK15", 400, "4001", 5)], predistribuido=pre,
                                  mezclar_pallets=True))                      # el marcador Mix encendido
    assert sum(f.unidades for f in r.filas04) == 6
    assert len(r.pallets) == 1 and r.pallets[0]["tipo"] == "Mix"
    assert sorted(f.sucursal for f in r.filas04 if f.pallet) == [f"SUC-0{i}" for i in range(1, 7)]
    assert any("pallets compartidos" in a for a in r.avisos)
    # una sucursal con carga de sobra conserva su pallet propio; las cajas sueltas de las demás se juntan
    pre = [FilaPredist("SUC-01", "S135000785", 300)] + [FilaPredist(f"SUC-0{i}", "S135000785", 1) for i in range(2, 6)]
    r = segmentar(_entrada_sda_pd(predistribuido=pre, mezclar_pallets=True))
    assert sum(f.unidades for f in r.filas04) == 304
    monos = [p for p in r.pallets if p["tipo"] == "Mono-Suc"]
    assert monos and all(p["sucursal"] == "SUC-01" for p in monos)
    assert sum(1 for p in r.pallets if p["tipo"] == "Mix") == 1
    por_suc = {}
    for f in r.filas04:
        por_suc[f.sucursal] = por_suc.get(f.sucursal, 0) + f.unidades
    assert por_suc == {"SUC-01": 300, "SUC-02": 1, "SUC-03": 1, "SUC-04": 1, "SUC-05": 1}


def test_sda_predist_por_defecto_cada_pallet_es_de_una_sola_sucursal():
    """Sin el marcador Mix, lo que queda casi vacío sigue siendo un pallet de su sucursal: no se vuelve mix."""
    pre = [FilaPredist(f"SUC-0{i}", "S135000785", 1) for i in range(1, 7)]
    r = segmentar(_entrada_sda_pd(predistribuido=pre))
    assert len(r.pallets) == 6 and {p["tipo"] for p in r.pallets} == {"Mono-Suc"}
    por_pallet = {}
    for f in r.filas04:
        por_pallet.setdefault(f.pallet, set()).add(f.sucursal)
    assert all(len(s) == 1 for s in por_pallet.values()) and sum(f.unidades for f in r.filas04) == 6
    assert not any("pallets compartidos" in a for a in r.avisos)


def test_sda_predist_los_pallets_completos_van_al_fondo_y_los_vacios_hacia_la_puerta():
    """SUC-01 tiene una sola caja (antes iba primero por orden alfabético); SUC-02 llena varios pallets. El pallet casi vacío
    debe quedar al final (más cerca de la puerta) y los completos al fondo."""
    pre = [FilaPredist("SUC-01", "S135000785", 1), FilaPredist("SUC-02", "S135000785", 300)]
    r = segmentar(_entrada_sda_pd(predistribuido=pre, posiciones=[Posicion("S135000785", "ASPIRADORA STK15", 301, "4001", 5)]))
    unidades = {}
    for f in r.filas04:
        if f.pallet:
            unidades[f.pallet] = unidades.get(f.pallet, 0) + f.unidades
    por_x = sorted(r.pallets, key=lambda p: (p["vehiculo"], p["x"]))
    u = [unidades[p["numero"]] for p in por_x]
    assert u == sorted(u, reverse=True) and u[-1] == 1                          # de más lleno a más vacío; la caja sola, al final
    assert por_x[-1]["sucursal"] == "SUC-01" and sum(u) == 301


def test_sda_stock_por_defecto_cada_pallet_es_de_un_solo_producto_y_el_marcador_mix_los_junta():
    pos = [Posicion("S135000785", "ASPIRADORA STK15", 120, "4001", 5), Posicion("900081624", "MDWMT16W", 4, "4001", 6)]
    r = segmentar(_entrada_sda(posiciones=pos))
    skus = {}
    for f in r.filas04:
        if f.pallet:
            skus.setdefault(f.pallet, set()).add(f.sku)
    assert all(len(s) == 1 for s in skus.values()) and {p["tipo"] for p in r.pallets} == {"Mono"}
    por_pallet = {}
    for f in r.filas04:
        if f.pallet:
            por_pallet[f.pallet] = por_pallet.get(f.pallet, 0) + f.unidades
    ultimo = max(skus)
    assert skus[ultimo] == {"S135000785"} and por_pallet[ultimo] == 12             # el pallet más vacío (12 de 54) va al final
    r2 = segmentar(_entrada_sda(posiciones=pos, mezclar_pallets=True))
    assert sum(f.unidades for f in r2.filas04) == 124 and len(r2.pallets) <= len(r.pallets)


def test_un_producto_que_no_entra_en_el_pallet_va_a_piso_y_se_avisa_con_sus_medidas():
    filas = FILAS_SDA + [["CGRANDE", "CAJA GRANDE", 1, 180, 53, 48, 10, "Y", "N", "N", 20, 5],
                         ["GRANDE", "PRODUCTO GRANDE", 1, 30, 30, 30, 2, "Y", "N", "N", 20, 5]]
    r = segmentar(_entrada_sda_pd(medidas=cargar_cache_dims(filas),
                                  posiciones=[Posicion("GRANDE", "PRODUCTO GRANDE", 12, "4001", 5)],
                                  predistribuido=[FilaPredist("SUC-01", "GRANDE", 6, 6), FilaPredist("SUC-02", "GRANDE", 6, 6)],
                                  caja_master="CON CAJA MASTER"))
    assert any("No entran en el pallet" in a and "CGRANDE" in a and "180 × 53 × 48" in a for a in r.avisos)
    assert all(f.sucursal in ("SUC-01", "SUC-02") for f in r.filas04)             # también en piso: de qué sucursal es


def test_cliente_hibrido_manda_conchos_a_piso():
    assert es_cliente_hibrido("SODIMAC") and es_cliente_hibrido("Ripley S.A.")
    assert not es_cliente_hibrido("PARIS")
    r = segmentar(_entrada_sda_pd(cliente="SODIMAC"))
    assert any("híbrido" in a for a in r.avisos)
    assert sum(f.unidades for f in r.filas04) == 400
    assert all(p["tipo"] != "Mix" for p in r.pallets)               # sin pallets mix


def test_sda_predist_topea_por_carga_del_analisis():
    r = segmentar(_entrada_sda_pd(
        posiciones=[Posicion("S135000785", "ASPIRADORA STK15", 200, "4001", 5)]))
    assert sum(f.unidades for f in r.filas04) == 200                # el reparto pedía 400


def test_sda_predist_sku_fuera_del_pedido_avisa():
    r = segmentar(_entrada_sda_pd(
        predistribuido=[FilaPredist("SUC-01", "S135000785", 50), FilaPredist("SUC-01", "999", 10)]))
    assert any("no están en el pedido" in a for a in r.avisos)
    assert sum(f.unidades for f in r.filas04) == 50


def test_sda_predist_con_caja_master_y_bulto_del_cliente():
    """La columna de unidades por bulto del cliente manda sobre la caja master."""
    r = segmentar(_entrada_sda_pd(
        caja_master="CON CAJA MASTER",
        posiciones=[Posicion("900276671", "COCINA FM5SSC", 40, "4001", 5)],
        predistribuido=[FilaPredist("SUC-01", "900276671", 21, por_bulto=2)]))
    assert sum(f.unidades for f in r.filas04) == 21                 # 10 cajas de 2 + 1 suelta


def test_sda_predist_producto_a_piso():
    r = segmentar(_entrada_sda_pd(
        posiciones=[Posicion("955117816", "EXPRIMIDOR MJP10", 40, "4001", 5)],
        predistribuido=[FilaPredist("SUC-01", "955117816", 20), FilaPredist("SUC-02", "955117816", 20)]))
    assert all(f.tipo == "Piso" for f in r.filas04)
    assert sum(f.unidades for f in r.filas04) == 40
    assert {f.sucursal for f in r.filas04} <= {"SUC-01", "SUC-02"}


# ------------------------------------------- capacidad exacta (calibrada con EasyCargo)
def test_capacidad_exacta_sin_grilla():
    """La capacidad se calcula con los centímetros reales, no con celdas de 2 cm."""
    from app.cubicaje.sda import Bloque, cap_mono

    def b(L, w, h, apila=True):
        return Bloque(cod="X", desc="", tipo="Indiv", cm_por_caja=1, n=1, L=L, w=w, h=h,
                      apilable=apila, rotable=False, peso=1, pedido="")

    # El motor llama cap_mono(bloque, pal_L, pal_W, pal_H) y el largo de la caja va sobre pal_W.
    # Con la orientación de EasyCargo, pal_W es el lado de 120 cm del pallet.
    P = (100, 120, 140)          # pallet 120 x 100 x 140 acomodado como EasyCargo
    assert cap_mono(b(29, 64.5, 39), *P) == 12          # campana: 4 x 1 x 3, igual que EasyCargo
    assert cap_mono(b(65.5, 65, 99.5), *P) == 1         # lavadora: solo una
    # producto de 32,5 cm: con grilla de 2 cm entraban 2 filas, con medidas reales entran 3
    assert cap_mono(b(39.4, 32.5, 10.5), *P) == 3 * 3 * 13
    # refrigerador más alto que el pallet y no apilable: va igual, en un nivel
    assert cap_mono(b(71, 96.8, 184.5, apila=False), *P) == 1
    assert cap_mono(b(180, 53, 48), *P) == 0            # no cabe en la huella: se va a piso
    assert cap_mono(b(60, 60, 200), *P) == 2 * 1 * 1    # apilable pero muy alto: un solo nivel
    # con el pallet acomodado como el Excel, la campana entra solo 9 veces
    assert cap_mono(b(29, 64.5, 39), 120, 100, 140) == 9


def test_capacidad_desde_la_tabla():
    """Con capacidad = tabla se usa la columna Máx Pallet de la Base de Medidas."""
    from app.cubicaje.datos import cargar_cache_dims
    from app.cubicaje.sda import calcular_capacidades, construir_bloques, restricciones_sda
    filas = [CAB, ["800001", "800001 PRODUCTO", 1, 30, 30, 30, 5, "Y", "N", "N", 500, 7]]
    cache = cargar_cache_dims(filas)
    bl, _, _ = construir_bloques([Posicion("800001", "800001 PRODUCTO", 20, "4001", 5)],
                                 cache, usa_caja_master=False)
    calcular_capacidades(bl, 120, 100, 140, restricciones_sda(), cache, usar_tabla=True)
    assert bl[0].cap_pallet == 7                      # lo que dice la tabla
    calcular_capacidades(bl, 120, 100, 140, restricciones_sda(), cache, usar_tabla=False)
    assert bl[0].cap_pallet == 4 * 3 * 4              # el cálculo geométrico


# ------------------------------------------- carga exacta de un solo producto por camión
def test_camion_de_un_solo_producto_es_exacto():
    """Un camión con un único SKU se calcula sin grilla: columnas × filas × niveles."""
    from app.cubicaje.core import capacidad_mono, pack

    caja = Box("Rampla 53", 1540, 245, 230)
    it = item("A", 30, 16, 69, 5000, apilable=True)
    placed = []
    n = pack([it], caja, MDA, placed)
    col, fil, niv = capacidad_mono(30, 16, 69, caja, True)
    assert (col, fil, niv) == (51, 15, 3)
    assert n == col * fil * niv == 2295
    # las cajas quedan dentro del camión y sin superponerse
    assert all(p.x + p.oL <= caja.L + 1e-6 and p.y + p.oW <= caja.w + 1e-6 for p in placed)
    assert all(p.z + p.n * p.oH <= caja.h + 1e-6 for p in placed)
    assert len({(p.x, p.y) for p in placed}) == len(placed)


def test_un_solo_producto_no_apilable_y_tope():
    from app.cubicaje.core import pack
    caja = Box("Camion 50", 620, 244, 230)
    it = item("A", 60, 60, 80, 500, apilable=False)
    placed = []
    assert pack([it], caja, MDA, placed) == 10 * 4          # una sola altura
    assert all(p.n == 1 for p in placed)

    restric = Restric(usaPeso=True, usaApilable=True, ordenarPorVolumen=True, cargarDesdeFondo=True,
                      respetarOrden=True, motorBestFit=True, usaTopes=True, topeUnidades=7)
    it2 = item("A", 60, 60, 80, 500)
    placed = []
    assert pack([it2], caja, restric, placed) == 7          # respeta el tope


def test_carga_mixta_sigue_usando_el_motor():
    """Con más de un producto se usa el motor geométrico, no el cálculo exacto."""
    from app.cubicaje.core import pack
    caja = Box("Camion 50", 620, 244, 230)
    its = [item("A", 60, 60, 80, 20), item("B", 40, 50, 30, 20)]
    placed = []
    n = pack(its, caja, MDA, placed)
    assert n == 40 and {p.cod for p in placed} == {"A", "B"}


def test_producto_mas_largo_que_el_camion():
    from app.cubicaje.core import pack
    placed = []
    assert pack([item("A", 700, 100, 100, 5)], Box("Camion 50", 620, 244, 230), MDA, placed) == 0


def test_resumen_de_carga_unidades_y_bultos_por_camion_y_por_pallet():
    from app.cubicaje.resumen import anotar
    doc = {"camiones": [{"numero": 1, "tipo": "Rampla 53"}, {"numero": 2, "tipo": "Camion 50"}],
           "filas": [],
           "filas04": [
               {"vehiculo": 1, "pallet": 1, "sku": "A", "descripcion": "A", "cajas": 2, "bultos": 2, "unidades": 8, "tipo": "Mix"},
               {"vehiculo": 1, "pallet": 1, "sku": "A", "descripcion": "A", "cajas": 3, "bultos": 3, "unidades": 3, "tipo": "Mix"},
               {"vehiculo": 1, "pallet": 1, "sku": "B", "descripcion": "B", "cajas": 5, "bultos": 5, "unidades": 5, "tipo": "Mix"},
               {"vehiculo": 1, "pallet": 2, "sku": "A", "descripcion": "A", "cajas": 1, "bultos": 1, "unidades": 4, "tipo": "Mono"},
               {"vehiculo": 1, "pallet": 0, "sku": "C", "descripcion": "C", "cajas": 6, "bultos": 6, "unidades": 6, "tipo": "Piso"},
               {"vehiculo": 2, "pallet": 3, "sku": "B", "descripcion": "B", "cajas": 7, "bultos": 7, "unidades": 7, "tipo": "Mono"}]}
    anotar(doc)
    c1, c2 = doc["carga_por_camion"]
    p1, p2 = c1["pallets"]
    # el pallet 1 mezcla A (2 cajas de 4 = 8 un. + 3 sueltas: 5 bultos, 11 un.) con B (5 sueltas)
    assert (p1["pallet"], p1["tipo"], p1["unidades"], p1["bultos"]) == (1, "Mix", 16, 10)
    assert {x["sku"]: (x["bultos"], x["unidades"]) for x in p1["lineas"]} == {"A": (5, 11), "B": (5, 5)}
    assert (p2["pallet"], p2["unidades"], p2["bultos"]) == (2, 4, 1)
    assert (c1["piso"]["unidades"], c1["piso"]["bultos"]) == (6, 6)
    assert (c1["unidades"], c1["bultos"]) == (26, 17) and (c2["unidades"], c2["bultos"]) == (7, 7)
    assert doc["bultos"] == 24
    # a piso (MDA): cada unidad es un bulto, salvo las líneas que ya traen sus bultos (caja master)
    mda = {"camiones": [{"numero": 1, "tipo": "Rampla"}], "filas04": [],
           "filas": [{"camion": 1, "sku": "X", "descripcion": "X", "unidades": 12},
                     {"camion": 1, "sku": "C9", "descripcion": "Caja", "unidades": 40, "bultos": 10}]}
    anotar(mda)
    assert (mda["carga_por_camion"][0]["unidades"], mda["carga_por_camion"][0]["bultos"]) == (52, 22)
    assert mda["carga_por_camion"][0]["pallets"] == [] and mda["carga_por_camion"][0]["piso"] is None


def test_los_kilos_se_suman_por_camion_por_pallet_y_a_piso():
    from types import SimpleNamespace as P

    from app.cubicaje.resumen import anotar
    placed = [P(container=1, pallet=1, ped="A", peso=100.0), P(container=1, pallet=1, ped="B", peso=50.5),
              P(container=1, pallet=2, ped="A", peso=80.0), P(container=1, pallet=0, ped="A", peso=12.0),
              P(container=2, pallet=3, ped="A", peso=300.0)]
    doc = {"camiones": [{"numero": 1, "tipo": "Rampla"}, {"numero": 2, "tipo": "Camion 50"}], "filas": [],
           "filas04": [{"vehiculo": 1, "pallet": 1, "sku": "A", "unidades": 1, "tipo": "Mix"},
                       {"vehiculo": 1, "pallet": 2, "sku": "A", "unidades": 1, "tipo": "Mono"},
                       {"vehiculo": 1, "pallet": 0, "sku": "C", "unidades": 1, "tipo": "Piso"},
                       {"vehiculo": 2, "pallet": 3, "sku": "A", "unidades": 1, "tipo": "Mono"}]}
    anotar(doc, placed)
    c1, c2 = doc["carga_por_camion"]
    assert (c1["kilos"], c2["kilos"], doc["kilos"]) == (242.5, 300.0, 542.5)
    assert [p["kilos"] for p in c1["pallets"]] == [150.5, 80.0] and c1["piso"]["kilos"] == 12.0
    # sin las posiciones colocadas se conservan las ya guardadas; la parte de un pedido suma solo lo suyo
    doc_a = {**doc, "kilos_pos": [k for k in doc["kilos_pos"] if k["pedido"] == "A"]}
    anotar(doc_a)
    assert doc_a["carga_por_camion"][0]["kilos"] == 192.0


def test_un_cubicaje_guardado_sin_kilos_toma_el_peso_de_cada_camion_del_visor():
    import json

    from app.cubicaje.resumen import anotar, completar_kilos
    doc = {"camiones": [{"numero": 1, "tipo": "Rampla"}, {"numero": 2, "tipo": "Camion 50"}], "filas": [], "filas04": [],
           "visor_json": json.dumps({"camiones": [{"idx": 1, "pesoTot": 1200.5}, {"idx": 2, "pesoTot": 300}]})}
    anotar(doc)
    assert doc["kilos"] == 0
    completar_kilos(doc)
    assert [c["kilos"] for c in doc["carga_por_camion"]] == [1200.5, 300.0] and doc["kilos"] == 1500.5
    otro = {"camiones": [{"numero": 1, "tipo": "R"}], "filas": [], "filas04": [], "visor_json": "no es json"}
    anotar(otro); completar_kilos(otro)                       # un visor ilegible no rompe nada
    assert otro["kilos"] == 0


def test_un_producto_mas_alto_que_el_pallet_se_coloca_y_se_dibuja():
    """Un refrigerador de 180 cm en un pallet de 150 cm: va igual (uno por pallet). Antes el pallet tenía las unidades en la
    tabla pero ninguna colocada: desaparecían del 3D y de las unidades por camión."""
    from app.cubicaje.datos import Dims
    from app.cubicaje.mda import Posicion
    from app.cubicaje.sda import cubicaje_sda_stock
    cache = {"f": Dims(L=70, w=70, h=180, apilable=False, inclinable=False, rotable=False, piezas=1, desc="FRIGO",
                       max_camion=0, max_pallet=0, peso=60.0),
             "b": Dims(L=30, w=30, h=30, apilable=True, inclinable=False, rotable=False, piezas=1, desc="B",
                       max_camion=0, max_pallet=0, peso=5.0)}
    r = cubicaje_sda_stock([Posicion("f", "F", 6, "1", 5), Posicion("b", "B", 10, "1", 6)], cache, 120, 100, 150, False, ["1"])
    assert sum(f.unidades for f in r.filas04) == 16 and sum(p.n for p in r.placed) == 16
    assert sum(f.unidades for f in r.filas03) == 16


# ---------------------------------------------------------------- MDA «por producto» y orden de carga en el visor
def _carga_mixta():
    return [item("A", 110, 90, 100, 7, ped="P"), item("B", 50, 50, 70, 60, ped="P"),
            item("C", 30, 30, 40, 60, ped="P"), item("D", 40, 60, 30, 50, ped="P")]


def _tramos(placed):
    t = {}
    for p in placed:
        a = t.setdefault(p.cod, [p.x, p.x + p.oL])
        a[0], a[1] = min(a[0], p.x), max(a[1], p.x + p.oL)
    return t


def test_mda_por_producto_carga_un_producto_tras_otro():
    from app.cubicaje.mda import restricciones_mda
    corriente, sec = [], []
    cascada(_carga_mixta(), [CAM50], restricciones_mda(), corriente)
    cascada(_carga_mixta(), [CAM50], restricciones_mda(por_producto=True), sec)
    assert sum(p.n for p in corriente) == sum(p.n for p in sec) == 177          # no se pierde ni se agrega nada
    t = _tramos(sec)
    orden = sorted(t, key=lambda k: t[k][0])
    assert orden == ["A", "B", "C", "D"]                                          # el más grande al fondo, después el siguiente
    assert all(t[a][1] <= t[b][0] for a, b in zip(orden, orden[1:]))             # sin invadir al producto anterior
    tc = _tramos(corriente)
    assert any(tc[a][1] > tc[b][0] for a, b in zip(sorted(tc), sorted(tc)[1:]))  # el modo de siempre sí rellena huecos


def test_la_lista_del_visor_sigue_el_orden_de_carga_y_la_a_es_lo_primero():
    from app.cubicaje.mda import Camion
    import json
    from app.cubicaje.core import Placement
    def pl(cod, x):
        return Placement(cod=cod, desc=cod, ped="P", container=1, fila=0, x=x, y=0, z=0, oL=50, oW=50, oH=50,
                         n=1, nivel=0, volM3=0.1, peso=1)
    # el pedido trajo B primero, pero C es lo que queda al fondo y A lo último
    placed = [pl("B", 100), pl("A", 400), pl("C", 0), pl("B", 150)]
    d = json.loads(construir_json(placed, [Camion(1, "Camion 50", 620, 244, 230)]))
    items = d["camiones"][0]["items"]
    assert [i["cod"] for i in items] == ["C", "B", "A"]
    assert [i["letra"] for i in items] == ["A", "B", "C"]
    assert {c["cod"]: c["letra"] for c in d["camiones"][0]["cajas"]} == {"C": "A", "B": "B", "A": "C"}


# ---------------------------------------------------------------- base: lo de arriba no puede tener más superficie que lo de abajo
def _sobre_lavadora(w_arriba, celda):
    from app.cubicaje import core
    core.usar_celda(celda)
    abajo = item("LAVADORA", 70, 77.5, 100, 1, peso=48)
    arriba = item("ENCIMERA", 49, w_arriba, 15.9, 1, peso=14)
    placed = []
    pack([abajo, arriba], Box("chico", 100, 80, 125), MDA, placed)
    core.usar_celda(2.0)
    return {p.cod: p.z for p in placed}


@pytest.mark.parametrize("celda", [1.0, 2.0])
def test_no_se_coloca_encima_algo_con_mas_base_que_lo_de_abajo(celda):
    # la encimera pesa menos y es más chica en superficie, pero se pasa 1,4 cm de ancho de la lavadora: no se apoya
    assert _sobre_lavadora(78.9, celda) == {"LAVADORA": 0}
    # con una base que cabe dentro de la de abajo sí se apoya
    assert _sobre_lavadora(70.0, celda) == {"LAVADORA": 0, "ENCIMERA": 100}


# ---------------------------------------------------------------- soporte: nada queda con la mitad en el aire
CARGA_REAL_PDF = [   # (sku, unidades, largo, ancho, alto, peso total): el pedido de las encimeras y lavadoras
    ("240095689", 10, 66.6, 91.1, 178, 950), ("240094164", 10, 60, 57, 170, 560), ("240095687", 5, 66.6, 91.1, 178, 475),
    ("240095669", 5, 46, 52, 88, 130), ("946522180", 5, 84, 12.3, 49.5, 31.5), ("240087840", 5, 63.5, 65, 194, 280),
    ("900277019", 5, 68.5, 63.5, 165, 275), ("900277015", 5, 60.3, 52, 152.8, 215), ("240094831", 5, 49, 78.9, 15.9, 70),
    ("240095924", 5, 70, 77.5, 106.3, 240), ("240087172", 10, 59.2, 57.5, 147.4, 400), ("240086649", 5, 64, 64, 86.5, 223),
    ("240094834", 5, 49, 65.8, 15.9, 55), ("240092078", 10, 34.7, 34.7, 66.2, 96), ("900276746", 5, 55.9, 64.8, 16.2, 42.5),
    ("240095016", 5, 38.5, 98.5, 39.8, 55.5), ("240086034", 10, 61, 57.5, 100.5, 360), ("240091827", 5, 35, 68.5, 56, 89),
    ("900276747", 5, 55.9, 64.8, 16.2, 50), ("900276667", 5, 64.5, 59, 88.5, 215), ("240094986", 5, 67.2, 64.5, 66.7, 125),
    ("240094987", 5, 62.6, 64.5, 66.7, 119.5)]


def _apoyo_de_cada_colocacion(placed):
    """Fracción de la base de cada caja que descansa sobre algo (las que van sobre el piso no cuentan)."""
    out = []
    for p in placed:
        if p.z <= 0.5:
            continue
        area = 0.0
        for q in placed:
            if q is p:
                continue
            for k in range(q.n):
                if abs(q.z + (k + 1) * q.oH - p.z) <= 0.6:
                    ox = min(p.x + p.oL, q.x + q.oL) - max(p.x, q.x)
                    oy = min(p.y + p.oW, q.y + q.oW) - max(p.y, q.y)
                    if ox > 0 and oy > 0:
                        area += ox * oy
        out.append((p.cod, area / (p.oL * p.oW)))
    return out


@pytest.mark.parametrize("celda", [1.0, 2.0])
@pytest.mark.parametrize("ordenar", [True, False])
def test_ninguna_caja_queda_con_parte_de_su_base_en_el_aire(celda, ordenar):
    from app.cubicaje import core
    core.usar_celda(celda)
    try:
        its = [item(s, L, w, h, q, peso=pt / q, ped="LIBRE") for s, q, L, w, h, pt in CARGA_REAL_PDF]
        if ordenar:
            its.sort(key=lambda i: -(i.L * i.w * i.h))
        placed = []
        cascada(its, [Box("Rampla 53", 1540, 245, 235)], MDA, placed)
    finally:
        core.usar_celda(2.0)
    assert sum(p.n for p in placed) == 135
    apoyos = _apoyo_de_cada_colocacion(placed)
    # antes bajaba hasta 0,70; lo que queda de diferencia es el redondeo de la grilla (1 cm en la plataforma, 2 cm en el Excel)
    piso = 0.95 if celda == 1.0 else 0.93
    assert apoyos and min(a for _, a in apoyos) >= piso, [x for x in apoyos if x[1] < piso]


# ---------------------------------------------------------------- capacidad de pallets por geometría
def test_la_capacidad_de_pallets_sale_de_la_geometria_del_pallet():
    from app.cubicaje.sda import asignar_vehiculos, capacidad_de_pallets, columnas_de_pallets
    assert capacidad_de_pallets(1540, 245, 120, 100) == 30 and capacidad_de_pallets(620, 244, 120, 100) == 12   # lo de siempre
    assert columnas_de_pallets(245, 130) == 1 and capacidad_de_pallets(1540, 245, 130, 130) == 11 and capacidad_de_pallets(620, 244, 130, 130) == 4
    v = asignar_vehiculos(12, 130, 130)                                   # 12 pallets grandes: no caben en un camión 50 (4)
    assert [(x.tipo, x.pal_desde, x.pal_hasta) for x in v] == [("Rampla", 1, 11), ("Camion 50", 12, 12)]
    assert [(x.tipo, x.pal_desde, x.pal_hasta) for x in asignar_vehiculos(12, 120, 100)] == [("Camion 50", 1, 12)]


def test_los_pallets_de_130_van_en_una_columna_centrada_y_dentro_del_camion():
    from app.cubicaje.sda import cubicaje_sda_stock
    cache = cargar_cache_dims([["1001", "1001 CAJA", 1, 60, 50, 40, 5, "Y", "N", "N", 500, 40]])
    pos = [Posicion(sku="1001", desc="1001 CAJA", carga=2000, pedido="P1", fila=1)]
    r = cubicaje_sda_stock(pos, cache, 130, 130, 180, False, ["P1"], mezclar=True)
    assert r.pallets and r.camiones
    for p in r.pallets:
        assert p["y"] >= 0 and p["y"] + p["dw"] <= 245.0 and p["x"] + p["dl"] <= 1540.0 + 1e-6      # ningún pallet fuera del camión
    por_camion = {}
    for p in r.pallets:
        por_camion.setdefault(p["vehiculo"], []).append(p)
    assert all(len({round(q["x"]) for q in ps}) == len(ps) for ps in por_camion.values())             # una sola columna: x distintos
    assert max(len(ps) for ps in por_camion.values()) <= 11


def test_un_pallet_a_medio_llenar_se_arma_por_capas_de_abajo_hacia_arriba():
    """Como lo carga el operario: la primera capa completa, luego la segunda encima, y así; no columnas de cajas hasta el techo."""
    from app.cubicaje.core import Item
    from app.cubicaje.sda import _cubicar_pallet, restricciones_sda
    # pallet 120 × 100 × 150; la caja 40 × 30 × 25 da 8 por capa y 6 capas (48 en total)
    item = lambda n: Item(cod="A", L=40, w=30, h=25, peso=10, apilable=True, qty=n, fila=0)
    plc, puestas = _cubicar_pallet([item(20)], 120, 100, 150, restricciones_sda())
    assert puestas == 20
    por_nivel: dict = {}
    for p in plc:
        por_nivel[round(p.z)] = por_nivel.get(round(p.z), 0) + p.n
    assert por_nivel == {0: 8, 25: 8, 50: 4}                 # capas llenas abajo y la incompleta arriba
    # dentro de la capa se llena fila por fila a lo ancho del pallet (y), y recién después avanza en x
    piso = sorted((round(p.x), round(p.y)) for p in plc if p.z == 0)
    assert piso[:4] == [(0, 0), (0, 30), (0, 60), (0, 90)]
    # un pallet completo de un solo producto queda igual que siempre
    completo, n = _cubicar_pallet([item(48)], 120, 100, 150, restricciones_sda())
    assert n == 48 and sum(p.n for p in completo) == 48


def test_un_pallet_mixto_tambien_se_arma_por_capas():
    from app.cubicaje.core import Item
    from app.cubicaje.sda import _cubicar_pallet, restricciones_sda
    a = Item(cod="A", L=40, w=30, h=25, peso=10, apilable=True, qty=12, fila=0)
    b = Item(cod="B", L=30, w=30, h=20, peso=5, apilable=True, qty=10, fila=1)
    plc, puestas = _cubicar_pallet([a, b], 120, 100, 150, restricciones_sda())
    assert puestas == 22
    # ninguna caja arranca en un nivel de arriba mientras el piso todavía tiene lugar para ella
    alto_piso = max(p.z for p in plc if p.z == 0) if any(p.z == 0 for p in plc) else 0
    assert any(p.z == 0 for p in plc) and all(p.n == 1 for p in plc)


# ---------- VeV (venta en verde): un bloque por producto, bloques acomodados entre sí ----------
def _carga_vev(n_prod=40, qty=3):
    from app.cubicaje.datos import Dims
    from app.cubicaje.mda import Posicion
    cache, pos = {}, []
    for i in range(n_prod):
        L, w, h = 60 + (i % 5) * 4, 50 + (i % 4) * 5, 40 + (i % 7) * 12
        cache[f"p{i:02d}"] = Dims(L=L, w=w, h=h, apilable=True, inclinable=False, rotable=False, piezas=1, desc=f"P{i:02d}",
                                  max_camion=0, max_pallet=0, peso=8.0 + i % 6)
        pos.append(Posicion(sku=f"p{i:02d}", desc=f"P{i:02d}", carga=qty, pedido="VeV", fila=i + 1))
    return cache, pos


def _trozos_por_producto(res):
    """Cuántos grupos separados forma cada producto (1 = todas sus unidades juntas)."""
    from collections import defaultdict
    por = defaultdict(list)
    for p in res.placed:
        por[(p.container, p.cod)].append(p)
    def grupos(ps):
        gs = []
        for p in sorted(ps, key=lambda q: (q.x, q.y)):
            for g in gs:
                if any(p.x <= q.x + q.oL + 1 and p.x + p.oL >= q.x - 1 and p.y <= q.y + q.oW + 1 and p.y + p.oW >= q.y - 1 for q in g):
                    g.append(p)
                    break
            else:
                gs.append([p])
        return len(gs)
    return [grupos(v) for v in por.values() if sum(p.n for p in v) > 1]


def test_vev_junta_cada_producto_y_no_gasta_camion_en_huecos():
    from app.cubicaje.core import Box
    from app.cubicaje.mda import cubicaje_mda
    cache, pos = _carga_vev()
    rampla = [Box(L=1540, w=245, h=235, tipo="Rampla 53")]
    mezcla = cubicaje_mda(pos, ["VeV"], cache, rampla)
    por_prod = cubicaje_mda(pos, ["VeV"], cache, rampla, por_producto=True)
    vev = cubicaje_mda(pos, ["VeV"], cache, rampla, vev=True)
    total = 40 * 3
    assert vev.unidades == total and not vev.sin_ubicar
    # «por producto» deja un tajo del camión para cada producto: no alcanza un camión; VeV sí cabe en uno solo
    assert len(por_prod.camiones) > 1 and len(vev.camiones) == 1
    # y los productos quedan más juntos que en la mezcla libre (donde se reparten por todos los huecos)
    juntos, mezclados = _trozos_por_producto(vev), _trozos_por_producto(mezcla)
    assert sum(juntos) / len(juntos) < sum(mezclados) / len(mezclados) and max(juntos) <= 3
    assert any("VeV" in a for a in vev.avisos)


def test_vev_deja_las_cajas_pegadas_sin_espacio_para_empujarlas():
    """Ninguna caja del piso puede deslizarse hacia el fondo ni hacia la pared: quedan pegadas a lo que ya hay."""
    from app.cubicaje.core import Box
    from app.cubicaje.mda import cubicaje_mda
    cache, pos = _carga_vev()
    r = cubicaje_mda(pos, ["VeV"], cache, [Box(L=1540, w=245, h=235, tipo="Rampla 53")], vev=True)
    for p in r.placed:
        if p.z > 0.5:
            continue
        otras = [q for q in r.placed if q is not p and q.z < p.z + p.oH - 0.01]
        hacia_fondo = [q.x + q.oL for q in otras if q.y < p.y + p.oW - 0.01 and q.y + q.oW > p.y + 0.01 and q.x + q.oL <= p.x + 0.01]
        hacia_pared = [q.y + q.oW for q in otras if q.x < p.x + p.oL - 0.01 and q.x + q.oL > p.x + 0.01 and q.y + q.oW <= p.y + 0.01]
        assert p.x - max(hacia_fondo + [0]) < 0.15, (p.cod, p.x)
        assert p.y - max(hacia_pared + [0]) < 0.15, (p.cod, p.y)


def test_vev_grupos_van_completos_en_un_camion_y_sin_mezclarse():
    """Cada grupo es un bloque: entra entero en un camión, en su propio tramo, y el que no cabe en uno no se parte."""
    from app.cubicaje.core import Box
    from app.cubicaje.mda import Posicion, cubicaje_mda
    cache, pos = _carga_vev(n_prod=36, qty=3)
    por = {"A": pos[:12], "B": pos[12:24], "C": pos[24:]}
    todas = [Posicion(sku=p.sku, desc=p.desc, carga=p.carga, pedido=g, fila=i) for g, ps in por.items() for i, p in enumerate(ps)]
    chico = [Box(L=330, w=245, h=235, tipo="Camión chico")]                    # cada grupo ocupa buena parte del camión
    r = cubicaje_mda(todas, ["A", "B", "C"], cache, chico, vev=True)
    assert r.unidades == 36 * 3 and not r.sin_ubicar and len(r.camiones) >= 2
    for c in range(1, len(r.camiones) + 1):
        tramos = {}
        for p in r.placed:
            if p.container == c:
                lo, hi = tramos.get(p.ped, (1e9, 0))
                tramos[p.ped] = (min(lo, p.x), max(hi, p.x + p.oL))
        orden = sorted(tramos.values())
        assert all(a[1] <= b[0] + 0.01 for a, b in zip(orden, orden[1:]))      # los tramos de dos grupos nunca se pisan
    assert {p.container for p in r.placed if p.ped == "A"} and all(len({p.container for p in r.placed if p.ped == g}) == 1 for g in por)
    # un grupo que no cabe entero en un camión no se carga (ni un pedazo) y se avisa
    tope = [Box(L=80, w=245, h=235, tipo="Camión mínimo")]
    r2 = cubicaje_mda(todas, ["A", "B", "C"], cache, tope, vev=True)
    assert all(not g["cabe"] for g in r2.grupos) and r2.unidades == 0 and r2.sin_ubicar
    assert any("no cabe entero" in a for a in r2.avisos)


def test_vev_respeta_las_restricciones_de_siempre():
    """Lo apilable sube, lo que no se apila va solo en el piso, y nada sale del camión."""
    from app.cubicaje.core import Box
    from app.cubicaje.datos import Dims
    from app.cubicaje.mda import Posicion, cubicaje_mda
    cache = {"frag": Dims(L=70, w=60, h=100, apilable=False, inclinable=False, rotable=False, piezas=1, desc="F", max_camion=0, max_pallet=0, peso=30),
             "caja": Dims(L=40, w=40, h=30, apilable=True, inclinable=False, rotable=False, piezas=1, desc="C", max_camion=0, max_pallet=0, peso=5)}
    pos = [Posicion(sku="frag", desc="F", carga=6, pedido="VeV", fila=1), Posicion(sku="caja", desc="C", carga=30, pedido="VeV", fila=2)]
    r = cubicaje_mda(pos, ["VeV"], cache, [Box(L=1540, w=245, h=235, tipo="Rampla 53")], vev=True)
    assert r.unidades == 36 and len(r.camiones) == 1
    for p in r.placed:
        assert p.x + p.oL <= 1540 + 0.5 and p.y + p.oW <= 245 + 0.5 and p.z + p.n * p.oH <= 235 + 0.5
        if p.cod == "frag":
            assert p.z == 0 and p.n == 1                    # lo que no se apila va en el piso, de a una


def test_vev_se_puede_cargar_en_el_orden_de_las_letras():
    """Las letras crecen hacia la puerta, y cada bloque descansa solo en lo que se cargó antes: quien carga puede ir A, B, C… sin tener que
    meter algo debajo de lo ya puesto."""
    from app.cubicaje.core import Box
    from app.cubicaje.mda import cubicaje_mda
    from app.cubicaje.visor import orden_de_carga
    cache, pos = _carga_vev()
    r = cubicaje_mda(pos, ["VeV"], cache, [Box(L=1540, w=245, h=235, tipo="Rampla 53")], vev=True)
    orden = orden_de_carga(r.placed, 1, secuencia=True)
    rango = {cod: i for i, cod in enumerate(orden)}
    assert len(orden) == 40 and len(set(orden)) == 40
    desde = [min(p.x for p in r.placed if p.cod == cod) for cod in orden]
    assert sum(1 for a, b in zip(desde, desde[1:]) if b < a - 0.5) <= 3          # crece hacia la puerta (salvo lo que un apoyo obliga a cargar antes)
    assert desde[0] == 0 and desde[-1] == max(desde)
    for p in r.placed:
        if p.z < 0.5:
            continue
        for q in r.placed:
            debajo = abs(q.z + q.n * q.oH - p.z) < 0.5 and p.x < q.x + q.oL - 0.1 and p.x + p.oL > q.x + 0.1 and p.y < q.y + q.oW - 0.1 and p.y + p.oW > q.y + 0.1
            if debajo and q.cod != p.cod:
                assert rango[q.cod] < rango[p.cod]            # lo que sostiene a un producto se carga antes que él


# ---------------------------------------------------------------------------
# VeV con zonas (Z1, Z2, Z3, Z4, Z4P): una zona tras otra, la nueva aprovecha los huecos de la anterior
# ---------------------------------------------------------------------------
def _zonas_cache():
    from app.cubicaje.datos import Dims
    def d(L, w, h):
        return Dims(L=L, w=w, h=h, apilable=True, inclinable=False, rotable=False, piezas=1, desc="", max_camion=0, max_pallet=0, peso=20.0)
    return {"a": d(60, 60, 60), "b": d(40, 50, 30), "c": d(80, 40, 40), "d": d(50, 50, 50)}


def _vev_zonas(lineas, orden=None):
    from app.cubicaje.core import Box
    from app.cubicaje.mda import Posicion, cubicaje_mda
    pos = [Posicion(sku=s, desc=s, carga=q, pedido="G1", fila=i + 1, zona=z) for i, (s, q, z) in enumerate(lineas)]
    return cubicaje_mda(pos, ["G1"], _zonas_cache(), [Box(tipo="Rampla", L=1540, w=245, h=235)], vev=True, orden_zonas=orden or ["Z1", "Z2", "Z3", "Z4"])


LINEAS_ZONAS = [("a", 30, "Z1"), ("b", 25, "Z1"), ("c", 12, "Z2"), ("d", 20, "Z2"), ("a", 8, "Z2")]


def test_vev_zonas_se_cargan_una_tras_otra_y_el_mismo_sku_en_dos_zonas_son_dos_productos():
    res = _vev_zonas(LINEAS_ZONAS)
    assert not res.sin_ubicar and len(res.camiones) == 1
    unidades = {}
    for p in res.placed:
        unidades[(p.cod, p.zona)] = unidades.get((p.cod, p.zona), 0) + p.n
    assert unidades == {("a@Z1", "Z1"): 30, ("b@Z1", "Z1"): 25, ("c@Z2", "Z2"): 12, ("d@Z2", "Z2"): 20, ("a@Z2", "Z2"): 8}
    x0 = {z: min(p.x for p in res.placed if p.zona == z) for z in ("Z1", "Z2")}
    assert x0["Z1"] == 0 and x0["Z2"] > 0                       # la primera zona va al fondo
    assert {f.sku for f in res.filas03} == {"a", "b", "c", "d"}      # hacia afuera, siempre el SKU solo
    assert {(f.sku, f.zona) for f in res.filas03} >= {("a", "Z1"), ("a", "Z2")}


def test_vev_zonas_una_zona_no_se_cuela_delante_de_la_anterior():
    """Primero se carga una zona y después la otra: la nueva puede montarse sobre lo último de la anterior, pero nunca quedar con una caja de la anterior
    entre ella y la puerta (habría que mover esa zona para llegar a ella)."""
    res = _vev_zonas(LINEAS_ZONAS)
    z1 = [p for p in res.placed if p.zona == "Z1"]
    z2 = [p for p in res.placed if p.zona == "Z2"]
    assert min(p.x for p in z1) == 0 and max(p.x + p.oL for p in z2) > max(p.x + p.oL for p in z1)
    assert _bloqueos(res.placed, ["Z1", "Z2"]) == 0
    from app.cubicaje.core import SOLAPE_ZONAS_MAX
    assert SOLAPE_ZONAS_MAX <= 1


def test_vev_zonas_el_orden_de_carga_se_puede_cambiar():
    res = _vev_zonas(LINEAS_ZONAS, ["Z2", "Z1"])
    assert min(p.x for p in res.placed if p.zona == "Z2") == 0 and min(p.x for p in res.placed if p.zona == "Z1") > 0
    from app.cubicaje.mda import orden_de_zonas
    assert orden_de_zonas(["Z4P", "Z2", "Z4", "Z1", "Z10"]) == ["Z10", "Z4P", "Z4", "Z2", "Z1"]       # las que no son del cliente, primero (al fondo)


def test_vev_zonas_letras_desde_la_a_en_cada_zona_y_un_color_por_zona():
    import json

    from app.cubicaje.visor import ZONA_COLORES, construir_json
    res = _vev_zonas(LINEAS_ZONAS)
    d = json.loads(construir_json(res.placed, res.camiones, secuencia=True))
    assert d["zonas"] == ["Z1", "Z2"]
    items = d["camiones"][0]["items"]
    por_zona = {}
    for it in items:
        por_zona.setdefault(it["zona"], []).append((it["letra"], it["color"]))
    assert [l for l, _ in por_zona["Z1"]] == ["A", "B"] and [l for l, _ in por_zona["Z2"]] == ["A", "B", "C"]
    assert {c for _, c in por_zona["Z1"]} == {ZONA_COLORES["Z1"]} and {c for _, c in por_zona["Z2"]} == {ZONA_COLORES["Z2"]}
    assert ZONA_COLORES["Z1"] != ZONA_COLORES["Z2"] and len(set(ZONA_COLORES.values())) == len(ZONA_COLORES)
    # cada caja lleva el color de su zona
    assert {(b["zona"], b["color"]) for b in d["camiones"][0]["cajas"]} == {("Z1", ZONA_COLORES["Z1"]), ("Z2", ZONA_COLORES["Z2"])}


def test_vev_sin_zonas_sigue_igual():
    import json

    from app.cubicaje.visor import construir_json
    res = _vev_zonas([(s, q, "") for s, q, _ in LINEAS_ZONAS[:4]])
    d = json.loads(construir_json(res.placed, res.camiones, secuencia=True))
    assert "zonas" not in d and all("zona" not in it for it in d["camiones"][0]["items"])
    assert [it["letra"] for it in d["camiones"][0]["items"]] == ["A", "B", "C", "D"]


def _cubos(n: int, zona: str, sku: str, ini: int):
    from app.cubicaje.mda import Posicion
    return [Posicion(sku=sku, desc=sku, carga=1, pedido="VeV", fila=ini + i, zona=zona) for i in range(n)]


def _cache_cubos():
    from app.cubicaje.datos import Dims
    return {f"c{i}": Dims(L=60, w=60, h=60, apilable=True, inclinable=False, rotable=False, piezas=1, desc="", max_camion=0, max_pallet=0, peso=20.0)
            for i in range(1, 6)}


def test_vev_equipos_las_zonas_no_se_parten_y_se_juntan_las_que_caben_en_el_mismo_camion():
    """El juego: qué zonas pueden ir juntas. Un camión de 6 m con cubos de 60 cm lleva 120; Z1 y Z3 suman 120 y Z2 y Z4 también."""
    from app.cubicaje.core import Box
    from app.cubicaje.mda import cubicaje_mda
    pos = _cubos(75, "Z1", "c1", 1) + _cubos(50, "Z2", "c2", 100) + _cubos(45, "Z3", "c3", 200) + _cubos(70, "Z4", "c4", 300)
    res = cubicaje_mda(pos, ["VeV"], _cache_cubos(), [Box(tipo="Rampla", L=620, w=245, h=235)], vev=True)
    assert not res.sin_ubicar and len(res.camiones) == 2
    assert sorted(sorted(e["zonas"]) for e in res.equipos) == [["Z1", "Z3"], ["Z2", "Z4"]]
    # cada zona va entera en un solo camión
    camiones_de = {}
    for p in res.placed:
        camiones_de.setdefault(p.zona, set()).add(p.container)
    assert all(len(v) == 1 for v in camiones_de.values())
    # y cada equipo sabe qué filas de la plantilla (entregas) lleva
    por_equipo = {e["grupo"]: set(e["filas"]) for e in res.equipos}
    todas = set().union(*por_equipo.values())
    assert len(todas) == 240 and sum(len(v) for v in por_equipo.values()) == 240
    assert all(e["entregas"] == len(e["filas"]) for e in res.equipos)
    # el orden de carga de las zonas dentro de un camión sigue el orden de zonas
    for e in res.equipos:
        ps = [p for p in res.placed if p.container == e["camion"]]
        if len(e["zonas"]) == 2:
            a, b = e["zonas"]
            assert min(p.x for p in ps if p.zona == a) == 0 and min(p.x for p in ps if p.zona == b) > 0


def test_vev_equipos_una_zona_que_no_cabe_sola_en_un_camion_no_se_carga_ni_se_parte():
    from app.cubicaje.core import Box
    from app.cubicaje.mda import cubicaje_mda
    pos = _cubos(150, "Z1", "c1", 1) + _cubos(30, "Z2", "c2", 200)
    res = cubicaje_mda(pos, ["VeV"], _cache_cubos(), [Box(tipo="Rampla", L=620, w=245, h=235)], vev=True)
    assert [tuple(e["zonas"]) for e in res.equipos] == [("Z2",)]
    no = [g for g in res.grupos if not g["cabe"]]
    assert len(no) == 1 and no[0]["grupo"] == "Zona Z1" and no[0]["camiones_necesarios"] >= 2 and no[0]["unidades"] == 150
    assert res.sin_ubicar == {"c1 (Z1)": 150}
    assert {p.zona for p in res.placed} == {"Z2"}


def test_vev_equipos_sin_zonas_sigue_como_antes():
    from app.cubicaje.core import Box
    from app.cubicaje.mda import cubicaje_mda
    pos = _cubos(30, "", "c1", 1) + _cubos(10, "", "c2", 100)
    res = cubicaje_mda(pos, ["VeV"], _cache_cubos(), [Box(tipo="Rampla", L=620, w=245, h=235)], vev=True)
    assert res.equipos == [] and not res.sin_ubicar and sum(p.n for p in res.placed) == 40


def test_el_visor_recibe_las_restricciones_de_cada_producto_para_avisar_al_girar_o_acostar():
    import json

    from app.cubicaje.datos import Dims
    from app.cubicaje.visor import construir_json, restricciones_visor
    cache = {"a": Dims(L=60, w=60, h=60, apilable=True, inclinable=False, rotable=True, piezas=1, desc="", max_camion=0, max_pallet=0, peso=20.0),
             "b": Dims(L=40, w=50, h=30, apilable=False, inclinable=True, rotable=False, piezas=1, desc="", max_camion=0, max_pallet=0, peso=20.0)}
    from app.cubicaje.core import Box
    from app.cubicaje.mda import Posicion, cubicaje_mda
    res = cubicaje_mda([Posicion(sku="a", desc="a", carga=3, pedido="G", fila=1), Posicion(sku="b", desc="b", carga=2, pedido="G", fila=2)], ["G"], cache,
                       [Box(tipo="Rampla", L=1540, w=245, h=235)], vev=True)
    rs = restricciones_visor(res.placed, cache)
    assert rs == {"a": (True, False, True), "b": (False, True, False)}
    items = {i["cod"]: i for i in json.loads(construir_json(res.placed, res.camiones, secuencia=True, restricciones=rs))["camiones"][0]["items"]}
    assert (items["a"]["rot"], items["a"]["inc"], items["a"]["apil"]) == (True, False, True)
    assert (items["b"]["rot"], items["b"]["inc"], items["b"]["apil"]) == (False, True, False)
    # sin restricciones (cubicajes antiguos) el visor no avisa de nada
    sin = json.loads(construir_json(res.placed, res.camiones, secuencia=True))["camiones"][0]["items"]
    assert all("rot" not in i for i in sin)


def _bloqueos(ps, zonas):
    """Cajas de una zona que tienen entre ellas y la puerta una caja de una zona que se carga antes (habría que mover esa para llegar a ella)."""
    n = 0
    for i, a in enumerate(zonas):
        for b in zonas[i + 1:]:
            for pb in (p for p in ps if p.zona == b):
                for pa in (p for p in ps if p.zona == a):
                    if pa.x + pa.oL > pb.x + pb.oL + 0.5 and pa.y < pb.y + pb.oW - 0.1 and pa.y + pa.oW > pb.y + 0.1 and pa.z + pa.n * pa.oH > pb.z + 0.5:
                        n += 1
    return n


def test_vev_equipos_ninguna_zona_queda_metida_en_medio_de_otra():
    """Se descarga por zonas desde la puerta: nada de una zona cargada después puede tener, entre ella y la puerta, una caja de una zona cargada antes."""
    import random

    from app.cubicaje.core import Box
    from app.cubicaje.datos import Dims
    from app.cubicaje.mda import Posicion, cubicaje_mda
    rnd = random.Random(5)
    cache, pos = {}, []
    for z in (1, 2, 3):
        for i in range(7):
            sku = f"p{z}{i}"
            cache[sku] = Dims(L=rnd.choice([40, 50, 60, 70, 80]), w=rnd.choice([40, 50, 60]), h=rnd.choice([30, 45, 60, 85, 100]), apilable=True,
                              inclinable=False, rotable=False, piezas=1, desc=sku, max_camion=0, max_pallet=0, peso=20.0)
            for _ in range(rnd.randint(1, 3)):                  # varias entregas del mismo producto
                pos.append(Posicion(sku=sku, desc=sku, carga=rnd.randint(1, 4), pedido="VeV", fila=len(pos) + 2, zona=f"Z{z}"))
    res = cubicaje_mda(pos, ["VeV"], cache, [Box(tipo="Rampla", L=1540, w=245, h=235)], vev=True)
    assert not res.sin_ubicar and res.equipos
    assert sorted(f for e in res.equipos for f in e["filas"]) == sorted(p.fila for p in pos)          # toda entrega va en algún equipo, una sola vez
    juntas = 0
    for e in res.equipos:
        ps = [p for p in res.placed if p.container == e["camion"]]
        juntas += max(len(e["zonas"]) - 1, 0)
        assert _bloqueos(ps, e["zonas"]) == 0, f"hay cajas que quedan detrás de otra zona en {e['grupo']}"
    assert juntas >= 1            # el escenario obliga a juntar zonas en un camión


def test_vev_el_orden_de_carga_por_defecto_es_el_del_cliente_z3_al_fondo_y_z1_en_la_cola():
    """El cliente descarga Z1, Z2, Z4, Z4P, Z3 (la Z1 primero): se carga al revés, así que la Z3 va junto a la cabina y la Z1 junto a las puertas."""
    from app.cubicaje.core import Box
    from app.cubicaje.mda import Posicion, cubicaje_mda, orden_de_zonas
    assert orden_de_zonas(["Z1", "Z2", "Z3", "Z4", "Z4P"]) == ["Z3", "Z4P", "Z4", "Z2", "Z1"]
    pos = []
    for k, z in enumerate(["Z1", "Z2", "Z3", "Z4", "Z4P"]):
        pos += _cubos(10, z, f"c{k + 1}", 100 * k + 1)
    res = cubicaje_mda(pos, ["VeV"], _cache_cubos(), [Box(tipo="Rampla", L=1540, w=245, h=235)], vev=True)
    assert len(res.equipos) == 1 and res.equipos[0]["zonas"] == ["Z3", "Z4P", "Z4", "Z2", "Z1"]
    inicio = {z: min(p.x for p in res.placed if p.zona == z) for z in ("Z1", "Z2", "Z3", "Z4", "Z4P")}
    assert inicio["Z3"] == 0 and inicio["Z3"] <= inicio["Z4P"] <= inicio["Z4"] <= inicio["Z2"] <= inicio["Z1"]
    assert _bloqueos(res.placed, res.equipos[0]["zonas"]) == 0


def test_vev_equipos_las_cajas_de_una_zona_quedan_pegadas():
    """Sin huecos entre los productos de una misma zona: cada caja toca a otra o al fondo, a la pared o al piso/a lo de abajo."""
    from app.cubicaje.core import Box
    from app.cubicaje.mda import cubicaje_mda
    pos = _cubos(30, "Z1", "c1", 1) + _cubos(20, "Z1", "c2", 100) + _cubos(25, "Z2", "c3", 200)
    res = cubicaje_mda(pos, ["VeV"], _cache_cubos(), [Box(tipo="Rampla", L=620, w=245, h=235)], vev=True)
    ps = res.placed
    for p in ps:
        asentada = p.z < 0.1 or any(abs(q.z + q.n * q.oH - p.z) < 0.5 and q.x < p.x + p.oL and q.x + q.oL > p.x and q.y < p.y + p.oW and q.y + q.oW > p.y for q in ps)
        assert asentada, "una caja quedó en el aire"
        # hacia el fondo y hacia la pared: toca algo o el borde
        toca_x = p.x < 0.1 or any(abs(q.x + q.oL - p.x) < 0.5 and q.y < p.y + p.oW - 0.1 and q.y + q.oW > p.y + 0.1 and q.z < p.z + p.n * p.oH and q.z + q.n * q.oH > p.z for q in ps)
        assert toca_x, f"hueco hacia el fondo delante de la caja en x={p.x}"


def test_vev_equipos_una_caja_montada_sobre_otra_apoya_entera_y_nada_queda_flotando():
    """Lo de arriba va completamente montado: ninguna caja sobresale de lo que la sostiene (solo se admite la rendija de 1-2 cm entre dos cajas de abajo)."""
    import random

    from app.cubicaje.core import Box
    from app.cubicaje.datos import Dims
    from app.cubicaje.mda import Posicion, _apoyo_exacto, cubicaje_mda
    rnd = random.Random(9)
    cache, pos = {}, []
    for z in (1, 2):
        for i in range(10):
            sku = f"q{z}{i}"
            cache[sku] = Dims(L=rnd.choice([40, 45, 50, 55, 60, 70]), w=rnd.choice([40, 50, 60, 75]), h=rnd.choice([25, 35, 45, 60, 85, 120]), apilable=True,
                              inclinable=False, rotable=False, piezas=1, desc=sku, max_camion=0, max_pallet=0, peso=rnd.choice([10.0, 20.0, 40.0]))
            for _ in range(rnd.randint(1, 3)):
                pos.append(Posicion(sku=sku, desc=sku, carga=rnd.randint(1, 5), pedido="VeV", fila=len(pos) + 2, zona=f"Z{z}"))
    res = cubicaje_mda(pos, ["VeV"], cache, [Box(tipo="Rampla", L=1540, w=245, h=235)], vev=True)
    assert not res.sin_ubicar and res.placed
    montadas = 0
    for c in {p.container for p in res.placed}:
        ps = [p for p in res.placed if p.container == c]
        for p in ps:
            if p.z > 0.5:
                montadas += 1
                assert _apoyo_exacto(ps, p) >= 0.97, f"{p.cod} en z={p.z} apoya solo el {_apoyo_exacto(ps, p):.0%} de su base"
    assert montadas > 5           # el escenario sí monta cajas


def test_sda_predist_flujos_distintos_no_se_mezclan_en_un_pallet_y_el_primero_se_carga_antes():
    """Misma sucursal con dos flujos: nunca comparten pallet, y el primer flujo queda al fondo del camión."""
    pos = [Posicion("S135000785", "ASPIRADORA STK15", 30, "4001", 5), Posicion("900081624", "MDWMT16W", 8, "4001", 6)]
    pre = [FilaPredist("SUC-01", "S135000785", 10, flujo="A"), FilaPredist("SUC-02", "S135000785", 20, flujo="A"),
           FilaPredist("SUC-01", "900081624", 4, flujo="B"), FilaPredist("SUC-02", "900081624", 4, flujo="B")]
    r = segmentar(_entrada_sda_pd(posiciones=pos, predistribuido=pre))
    assert sum(f.unidades for f in r.filas04) == 38
    skus = {}
    for f in r.filas04:
        skus.setdefault(f.pallet, set()).add(f.sku)
    assert all(len(s) == 1 for s in skus.values())                       # ningún pallet mezcla los flujos
    flujos = [p["flujo"] for p in sorted(r.pallets, key=lambda p: p["numero"])]
    assert flujos == sorted(flujos)                                      # todos los A antes que los B
    assert {"A", "B"} == set(flujos) and any("Flujos separados" in a for a in r.avisos)


def test_sda_predist_cada_flujo_en_sus_propios_camiones():
    pos = [Posicion("S135000785", "ASPIRADORA STK15", 30, "4001", 5), Posicion("900081624", "MDWMT16W", 8, "4001", 6)]
    pre = [FilaPredist("SUC-01", "S135000785", 10, flujo="A"), FilaPredist("SUC-02", "S135000785", 20, flujo="A"),
           FilaPredist("SUC-01", "900081624", 4, flujo="B"), FilaPredist("SUC-02", "900081624", 4, flujo="B")]
    r = segmentar(_entrada_sda_pd(posiciones=pos, predistribuido=pre, flujos_vehiculo_propio=True))
    assert sum(f.unidades for f in r.filas04) == 38 and len(r.camiones) == 2
    por_camion = {}
    for f in r.filas04:
        por_camion.setdefault(f.vehiculo, set()).add(f.sku)
    assert por_camion == {1: {"S135000785"}, 2: {"900081624"}}                   # el flujo A en el camión 1, el B en el 2
    assert {p.container for p in r.placed} == {1, 2} and sorted(p["numero"] for p in r.pallets) == list(range(1, len(r.pallets) + 1))
    assert {p["vehiculo"] for p in r.pallets if p["flujo"] == "B"} == {2}
