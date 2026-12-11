"""Port de M_Visor3D: arma el JSON del visor 3D y lo inserta en Plantilla_Visor.html."""
from __future__ import annotations

import threading
import time

from .core import Placement
from .vb import fmt_num, round1

PALETA = ["#E8534E", "#F2C94C", "#56A3D9", "#27AE60", "#9B59B6", "#E67E22",
          "#1ABC9C", "#E84393", "#3498DB", "#F39C12", "#7F8C8D", "#16A085"]
MARCA_PLANTILLA = "__CUBICAJE_JSON__"


def letra(idx: int) -> str:
    """Letra(): A..Z, AA, AB, ..."""
    s, i = "", idx
    while True:
        s = chr(65 + (i % 26)) + s
        i = i // 26 - 1
        if i < 0:
            return s


def _js(s: str) -> str:
    t = str(s or "").replace("\\", "\\\\").replace('"', '\\"')
    return t.replace("\r", " ").replace("\n", " ").replace("\t", " ")


def orden_de_carga(placed: list[Placement], c: int, secuencia: bool = False) -> list[str]:
    """SKUs de un camión en el orden en que se cargan: primero el que queda más al fondo (x menor), después el siguiente.

    Con `secuencia` (VeV) el orden sigue creciendo hacia la puerta, pero un producto que descansa sobre otro nunca va antes que el que lo
    sostiene: así quien carga puede ir A, B, C… sin tener que meter algo debajo de lo ya puesto. En un empate de apoyos se usa la posición."""
    primero: dict[str, tuple] = {}
    for p in placed:
        if p.container == c:
            llave = (p.x, p.z, p.y)
            if p.cod not in primero or llave < primero[p.cod]:
                primero[p.cod] = llave
    por_posicion = sorted(primero, key=lambda cod: primero[cod])        # estable: a igual posición manda el orden de colocación
    if not secuencia:
        return por_posicion
    ps = [p for p in placed if p.container == c]
    antes: dict[str, set[str]] = {cod: set() for cod in primero}         # lo que tiene que cargarse antes que cada producto
    for p in ps:
        if p.z < 0.5:
            continue
        for q in ps:
            if q.cod != p.cod and abs(q.z + q.n * q.oH - p.z) < 0.5 and p.x < q.x + q.oL - 0.1 and p.x + p.oL > q.x + 0.1 \
                    and p.y < q.y + q.oW - 0.1 and p.y + p.oW > q.y + 0.1:
                antes[p.cod].add(q.cod)
    orden: list[str] = []
    pendientes = list(por_posicion)
    while pendientes:
        # el siguiente por posición cuyos apoyos ya se cargaron (si hay un ciclo de apoyos, se sigue por posición)
        elegido = next((cod for cod in pendientes if not (antes[cod] - set(orden))), pendientes[0])
        orden.append(elegido)
        pendientes.remove(elegido)
    return orden


# VeV con zonas: cada zona tiene su color fijo (Z1 siempre es el mismo), pensado para que además se distingan en gris al imprimir en blanco y negro
ZONA_COLORES = {"Z1": "#F2C94C", "Z2": "#56A3D9", "Z3": "#E8534E", "Z4": "#27AE60", "Z4P": "#9B59B6"}
_ZONA_EXTRA = ["#E67E22", "#1ABC9C", "#E84393", "#3498DB", "#F39C12", "#16A085"]
ZONA_SIN = "#7F8C8D"            # líneas de un grupo con zonas que vinieron sin zona


def color_de_zona(z: str) -> str:
    z = str(z or "").strip().upper()
    if not z:
        return ZONA_SIN
    return ZONA_COLORES.get(z) or _ZONA_EXTRA[sum(ord(ch) for ch in z) % len(_ZONA_EXTRA)]


def zonas_del_camion(placed: list[Placement], c: int) -> list[str]:
    """Las zonas de un camión, de la que queda más al fondo a la más cercana a la puerta."""
    primero: dict[str, float] = {}
    for p in placed:
        if p.container == c:
            primero[p.zona] = min(primero.get(p.zona, 1e18), p.x)
    return sorted(primero, key=lambda z: (primero[z], z))


def asignar_letras(placed: list[Placement], secuencia: bool = False) -> dict:
    """{(camión, código): (letra, color)}.

    Sin zonas: una letra y un color por SKU, en orden de carga (camión por camión): la A es lo primero que se carga, y el mismo SKU lleva
    lo mismo en todos los camiones. Con zonas: cada zona tiene SU color y SUS letras, que arrancan en la A dentro de cada zona (en cada
    camión), de modo que «A» sola no basta: lo que dice a qué zona pertenece es el color."""
    out: dict = {}
    camiones = sorted({p.container for p in placed})
    if not any(p.zona for p in placed):
        letras, colores, n = {}, {}, 0
        for c in camiones:
            for cod in orden_de_carga(placed, c, secuencia):
                if cod not in letras:
                    letras[cod] = letra(n)
                    colores[cod] = PALETA[n % len(PALETA)]
                    n += 1
                out[(c, cod)] = (letras[cod], colores[cod])
        return out
    zona_de = {p.cod: p.zona for p in placed}
    for c in camiones:
        rango = {z: i for i, z in enumerate(zonas_del_camion(placed, c))}
        contador: dict[str, int] = {}
        for cod in sorted(orden_de_carga(placed, c, secuencia), key=lambda k: rango.get(zona_de.get(k, ""), 0)):    # orden estable: dentro de la zona manda la carga
            z = zona_de.get(cod, "")
            out[(c, cod)] = (letra(contador.get(z, 0)), color_de_zona(z))
            contador[z] = contador.get(z, 0) + 1
    return out


def _letras_colores(placed: list[Placement], secuencia: bool = False):
    """Letra y color de cada código por camión: {(camión, código): letra} y {(camión, código): color}."""
    asig = asignar_letras(placed, secuencia)
    return {k: v[0] for k, v in asig.items()}, {k: v[1] for k, v in asig.items()}


def _medidas(placed: list[Placement]):
    med = {}
    for p in placed:
        if p.cod not in med:
            med[p.cod] = (p.desc, p.oL, p.oW, p.oH, (p.peso / p.n) if p.n > 0 else 0.0)
    return med


def restricciones_visor(placed: list[Placement], cache: dict) -> dict:
    """{código: (rotable, inclinable, apilable)} de lo que va en el camión, según la Base de Medidas. El visor no impide girar, acostar ni apilar:
    solo avisa cuando un ajuste a mano no cumple la restricción del producto."""
    from .datos import get_dims_for
    from .mda import sku_de_cod
    out: dict = {}
    for p in placed:
        if p.cod in out:
            continue
        d = get_dims_for(cache, sku_de_cod(p.cod))
        if d is not None:
            out[p.cod] = (bool(d.rotable), bool(d.inclinable), bool(d.apilable))
    return out


def construir_json(placed: list[Placement], camiones, es_sda: bool = False,
                   pallets: list[dict] | None = None, tarima: float = 14.5,
                   cliente: str = "", modo: str = "", por_caja: dict | None = None, secuencia: bool = False,
                   restricciones: dict | None = None) -> str:
    """ConstruirJson: mismo formato que consume Plantilla_Visor.html."""
    med = _medidas(placed)
    letras, colores = _letras_colores(placed, secuencia)
    pedido = "VeV" if secuencia else (_js(placed[0].ped) if placed else "")       # en VeV el «pedido» de cada caja es su grupo
    partes = []
    for c, cam in enumerate(camiones, start=1):
        partes.append(_camion_json(c, cam, placed, med, letras, colores, pallets or [], tarima, por_caja or {}, secuencia, restricciones or {}))
    zonas = [z for z in dict.fromkeys(z for c in range(1, len(camiones) + 1) for z in zonas_del_camion(placed, c)) if z]
    return ('{"titulo":"Order Desk - Cubicaje B2B","esSda":' + ("true" if es_sda else "false") + (',"vev":true' if secuencia else "") +
            (',"zonas":[' + ",".join('"' + _js(z) + '"' for z in zonas) + "]" if zonas else "") +
            ',"pedido":"' + pedido + '","cliente":"' + _js(cliente) + '","modo":"' + _js(modo) +
            '","camiones":[' + ",".join(partes) + "]}")


def _camion_json(c: int, cam, placed, med, letras, colores, pallets=(), tarima=14.5, por_caja=None, secuencia=False, restricciones=None) -> str:
    vol_cap = cam.L * cam.w * cam.h / 1_000_000.0
    vol_tot = peso_tot = 0.0
    items, cajas = {}, []
    orden = orden_de_carga(placed, c, secuencia)    # la lista del visor y del PDF sigue el orden de carga del camión
    zona_de = {p.cod: p.zona for p in placed if p.container == c}
    if any(zona_de.values()):                       # con zonas: la lista va zona por zona (cada una con sus letras desde la A)
        rango = {z: i for i, z in enumerate(zonas_del_camion(placed, c))}
        orden = sorted(orden, key=lambda k: rango.get(zona_de.get(k, ""), 0))
    for p in placed:
        if p.container != c:
            continue
        vol_tot += p.volM3
        peso_tot += p.peso
        if p.cod not in items:
            items[p.cod] = [0, 0.0]
        items[p.cod][0] += p.n
        items[p.cod][1] += p.peso
        for u in range(p.n):
            cajas.append(
                '{"cod":"' + _js(p.cod) + '","x":' + fmt_num(p.x) + ',"y":' + fmt_num(p.y) +
                ',"z":' + fmt_num(p.z + u * p.oH) + ',"dx":' + fmt_num(p.oL) +
                ',"dy":' + fmt_num(p.oW) + ',"dz":' + fmt_num(p.oH) +
                ',"color":"' + colores[(c, p.cod)] + '","letra":"' + letras[(c, p.cod)] +
                '","suc":"' + _js(p.suc) + '","piso":1' +
                (',"zona":"' + _js(p.zona) + '"' if p.zona else "") +
                (',"ped":"' + _js(p.ped) + '"' if p.ped else "") +
                (',"pal":' + str(int(p.pallet)) if getattr(p, "pallet", 0) else "") + "}")
    items_json = []
    for cod in orden:
        desc, dL, dW, dH, _ = med.get(cod, ("", 0, 0, 0, 0))
        n, peso = items[cod]
        pu = peso / n if n > 0 else 0.0
        items_json.append(
            '{"cod":"' + _js(cod) + '","desc":"' + _js(desc) + '","n":' + str(n) +
            ',"m":' + str((por_caja or {}).get(cod, 1)) +
            ',"L":' + fmt_num(dL) + ',"W":' + fmt_num(dW) + ',"H":' + fmt_num(dH) +
            ',"pesoU":' + fmt_num(pu) + ',"letra":"' + letras[(c, cod)] +
            '","color":"' + colores[(c, cod)] + '"' + (',"zona":"' + _js(zona_de.get(cod, "")) + '"' if zona_de.get(cod) else "") +
            ((',"rot":' + ("true" if restricciones[cod][0] else "false") + ',"inc":' + ("true" if restricciones[cod][1] else "false") +
              ',"apil":' + ("true" if restricciones[cod][2] else "false")) if restricciones and cod in restricciones else "") + "}")
    pal_json = ",".join(
        '{"x":' + fmt_num(p.get("x", 0)) + ',"y":' + fmt_num(p.get("y", 0)) +
        ',"dl":' + fmt_num(p.get("dl", 0)) + ',"dw":' + fmt_num(p.get("dw", 0)) +
        ',"tar":' + fmt_num(tarima) + ',"tipo":"' + _js(p.get("tipo", "")) +
        '","suc":"' + _js(p.get("sucursal", "")) + '","idx":' + str(p.get("numero", 0)) + "}"
        for p in pallets if p.get("vehiculo") == c)
    ocup = (vol_tot / vol_cap * 100) if vol_cap > 0 else 0.0
    return ('{"idx":' + str(c) + ',"tipo":"' + _js(cam.tipo) + '","L":' + fmt_num(cam.L) +
            ',"W":' + fmt_num(cam.w) + ',"H":' + fmt_num(cam.h) +
            ',"volTot":' + fmt_num(round1(vol_tot, 2)) + ',"volCap":' + fmt_num(round1(vol_cap, 2)) +
            ',"ocupVol":' + fmt_num(round1(ocup, 1)) + ',"pesoTot":' + fmt_num(round1(peso_tot, 1)) +
            ',"items":[' + ",".join(items_json) + '],"cajas":[' + ",".join(cajas) +
            '],"pallets":[' + pal_json + "]}")


def html_visor(plantilla: str, json_cubicaje: str) -> str:
    """Reemplaza la marca de la plantilla por el JSON, igual que GenerarVisorArchivo."""
    if MARCA_PLANTILLA not in plantilla:
        raise ValueError("La plantilla del visor no tiene la marca __CUBICAJE_JSON__.")
    return plantilla.replace(MARCA_PLANTILLA, json_cubicaje)


VISOR_VIVO = "visor_vivo.html"
_vivo_escrito: dict = {}      # carpeta -> huella de la plantilla con la que se escribió el visor vivo


def _escribir_atomico(ruta, texto: str) -> None:
    """Escribe en un temporal y lo renombra: nadie lee un archivo a medio escribir."""
    import os
    tmp = ruta.with_name(ruta.name + ".tmp")
    tmp.write_text(texto, encoding="utf-8")
    os.replace(tmp, ruta)


def asegurar_visor_vivo(carpeta, plantilla: str) -> str:
    """Visor sin datos con una dirección fija. La plataforma lo abre una sola vez y le manda
    cada cálculo nuevo por postMessage, en vez de recargar una página distinta en cada cambio.
    Solo se escribe si la plantilla cambió. Devuelve la URL pública, o "" si no se pudo dejar listo."""
    import hashlib
    from pathlib import Path
    ruta = Path(carpeta) / VISOR_VIVO
    huella = hashlib.md5(plantilla.encode("utf-8")).hexdigest()
    def estado():
        e = ruta.stat()
        return (huella, e.st_size, e.st_mtime_ns)
    try:
        # sin releer el archivo: basta con que siga igual que lo que se escribió (misma plantilla,
        # tamaño y fecha). Si alguien lo cambió por fuera, se detecta y se repara.
        if _vivo_escrito.get(str(ruta)) == estado():
            return f"/visor/{VISOR_VIVO}?v={huella[:10]}"
    except OSError:
        pass
    try:
        html = html_visor(plantilla, '{"camiones":[]}')
        if not ruta.exists() or ruta.read_text(encoding="utf-8") != html:
            _escribir_atomico(ruta, html)
        _vivo_escrito[str(ruta)] = estado()
    except (OSError, ValueError):
        return ""
    # la huella de la plantilla va en la dirección: al actualizar, el navegador no reutiliza el visor viejo que tenía guardado
    return f"/visor/{VISOR_VIVO}?v={huella[:10]}"


def guardar_datos_visor(carpeta, nombre: str, json_visor: str) -> None:
    """Los datos del visor de un cálculo viven en un archivo aparte, no en la base de datos:
    son miles de cajas y la base solo necesita el resultado del cubicaje."""
    from pathlib import Path
    try:
        _escribir_atomico(Path(carpeta) / f"{nombre}.json", json_visor)
    except OSError:
        pass


def leer_datos_visor(carpeta, nombre: str) -> str:
    from pathlib import Path
    try:
        return (Path(carpeta) / f"{nombre}.json").read_text(encoding="utf-8")
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# Carpeta local del visor: el HTML generado busca sus librerías en ./visor/
# ---------------------------------------------------------------------------
LIBRERIAS = ("three.min.js", "jspdf.min.js", "gltf_loader.js", "scania_data.js")


REVISAR_LIBRERIAS_CADA = 600          # segundos entre revisiones de la carpeta de red
_revision: dict[tuple[str, str], float] = {}
_revisando: set[tuple[str, str]] = set()
_candado_revision = threading.Lock()


def _sincronizar(destino, origen) -> list[str]:
    """Copia la plantilla y sus librerías a la carpeta local (solo si faltan o cambiaron)."""
    import shutil
    from pathlib import Path
    destino, origen = Path(destino), Path(origen)
    (destino / "visor").mkdir(parents=True, exist_ok=True)
    faltan = []
    for nombre in LIBRERIAS:
        dst = destino / "visor" / nombre
        src = origen / nombre
        try:
            # se copia si falta, si el origen es mas nuevo o si cambio de tamano (una copia
            # danada o de prueba mas nueva que la real no debe quedarse para siempre)
            if src.exists() and (not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime
                                 or src.stat().st_size != dst.stat().st_size):
                shutil.copy2(src, dst)
            if not dst.exists():
                faltan.append(nombre)
        except OSError:
            if not dst.exists():
                faltan.append(nombre)
    _revision[(str(destino), str(origen))] = time.time()
    return faltan


def preparar_carpeta(destino, origen, forzar: bool = False) -> list[str]:
    """Deja las librerías del visor en la carpeta local y devuelve las que faltan.

    Preguntarle a la carpeta de red (\\\\servidor\\...) en cada cálculo costaba varios segundos
    por cada consulta de archivo. Ahora, si ya hay copia local, se responde al instante y la
    comparación con la red se hace como mucho cada 10 minutos, en segundo plano."""
    from pathlib import Path
    clave = (str(Path(destino)), str(Path(origen)))
    locales = [n for n in LIBRERIAS if (Path(destino) / "visor" / n).exists()]
    if forzar or len(locales) < len(LIBRERIAS):
        return _sincronizar(destino, origen)              # primera vez o falta algo: hay que copiarlas ya
    if time.time() - _revision.get(clave, 0.0) >= REVISAR_LIBRERIAS_CADA:
        with _candado_revision:
            if clave in _revisando:
                return []
            _revisando.add(clave)

        def revisar():
            try:
                _sincronizar(destino, origen)
            finally:
                with _candado_revision:
                    _revisando.discard(clave)
        threading.Thread(target=revisar, daemon=True).start()
    return []
