"""Pedidos Fulfillment: la plantilla se lee por encabezado y los scripts de SAP encuentran sus columnas por nombre de campo."""
import io

import pytest
from openpyxl import Workbook

from app import fulfillment
from app.integrations import sap, sap_fulfillment
from app.integrations import sap_fulfillment as ff

from .test_api import _esperar_job, c  # noqa: F401  (c es un fixture)
from .test_sap_lectura import Campo, Scroll


def _xlsx(filas, hoja="Hoja1"):
    wb = Workbook()
    ws = wb.active
    ws.title = hoja
    for f in filas:
        ws.append(f)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- plantilla, sin celdas fijas
def test_la_planilla_solo_trae_sku_y_cantidad_y_el_resto_es_fijo_de_paris_mkp():
    lec = fulfillment.leer_plantilla(fulfillment.plantilla_excel(), "p.xlsx")
    p = lec.pedido
    assert not lec.errores and len(p.lineas) == 2 and list(lec.columnas) == ["sku", "qty"]
    assert (p.tipo_pedido, p.centro_suministrador, p.interlocutor_funcion, p.interlocutor_codigo, p.almacen_grupo) == ("ZUB", "CE02", "AG", "PTC02", "CD3")
    assert p.lineas[0].sku == "240087725" and p.lineas[0].qty == 5
    assert (p.lineas[0].lote, p.lineas[0].almacen_origen, p.lineas[0].centro, p.lineas[0].almacen_destino) == ("LOTE1", "EC01", "CE02", "MKPA")
    assert not p.fecha and not p.descripcion                       # la fecha y la referencia las ingresa quien carga cada pedido


def test_la_fecha_y_la_referencia_de_cada_pedido_van_a_todas_sus_lineas():
    p = fulfillment.leer_plantilla(fulfillment.plantilla_excel(), "p.xlsx").pedido
    assert any("fecha" in e for e in fulfillment.validar(p, para_sap=True)) and any("referencia" in e for e in fulfillment.validar(p, para_sap=True))
    p.fecha, p.descripcion = "2026-12-23", "PFULL MKP00004633 23.12 14:30"           # el campo de fecha entrega aaaa-mm-dd
    p.completar()
    assert p.fecha == "23.12.2026" and {ln.fecha for ln in p.lineas} == {"23.12.2026"} and not fulfillment.validar(p, para_sap=True)
    # un dato que la planilla trae propio manda sobre lo fijo
    filas = [["Almacén destino", "MKPB"], [None], ["SKU", "Cantidad"], ["240087725", 5]]
    lec = fulfillment.leer_plantilla(_xlsx(filas), "x.xlsx")
    assert lec.pedido.lineas[0].almacen_destino == "MKPB" and lec.pedido.lineas[0].almacen_origen == "EC01"


def test_cambiar_el_layout_no_rompe_la_lectura():
    """Columnas en otro orden, otras columnas intercaladas, la tabla más abajo y los datos con el valor DEBAJO de la etiqueta."""
    filas = [
        ["Reporte de la semana", None, None],
        [None, None, None],
        ["Tipo pedido", "Centro suministrador", "Sociedad", "Org. compras", "Grupo compras"],
        ["ZUB", "CE05", "TC04", "CCT1", "TAE"],
        ["Función interlocutor", "Interlocutor", "Descripción grupo"],
        ["SP", 338984, "PFULL 24.12 10:00"],
        [None],
        ["N°", "Vehículo", "Almacén destino", "Qty", "Fecha", "Lote", "SKU", "Centro", "Almacén origen"],
        [1, "Rampla", "MKPA", 5, "24.12.2026", "LOTE1", 240087725, "CE05", "EC01"],
        [2, "Rampla", "MKPA", "10", "2026-12-24", "LOTE1", "240081722.0", "CE05", "EC01"],
        [3, None, None, None, None, None, None, None, None],
    ]
    lec = fulfillment.leer_plantilla(_xlsx(filas), "x.xlsx")
    p = lec.pedido
    assert not lec.errores, lec.errores
    assert (p.centro_suministrador, p.interlocutor_funcion, p.interlocutor_codigo, p.descripcion) == ("CE05", "SP", "338984", "PFULL 24.12 10:00")
    assert [(x.sku, x.qty, x.fecha) for x in p.lineas] == [("240087725", 5, "24.12.2026"), ("240081722", 10, "24.12.2026")]
    assert p.lineas[1].almacen_destino == "MKPA" and p.lineas[1].almacen_origen == "EC01"


def test_la_plantilla_avisa_lo_que_falta_antes_de_tocar_sap():
    sin_tabla = fulfillment.leer_plantilla(_xlsx([["Nada", "útil"]]), "x.xlsx")
    assert "tabla de líneas" in sin_tabla.errores[0]
    lec = fulfillment.leer_plantilla(_xlsx([["SKU", "Cantidad"], ["240087725", 5]]), "x.xlsx")
    assert not lec.errores                                          # lo demás es fijo de PARIS MKP
    # cantidad que no es número
    lec = fulfillment.leer_plantilla(_xlsx([["SKU", "Cantidad"], ["1", "abc"]]), "x.xlsx")
    assert any("no es una cantidad" in e for e in lec.errores)
    # SKU repetido: se suman
    lec = fulfillment.leer_plantilla(_xlsx([["SKU", "Cantidad"], ["1", 2], ["1", 3]]), "x.xlsx")
    assert [x.qty for x in lec.pedido.lineas] == [5] and lec.avisos


def test_el_excel_de_siempre_tambien_se_lee_por_encabezado(tmp_path):
    """Las líneas del Excel «Generación PT» (N°, SKU, Qty, Lote, Fecha, Origen, CE, Destino, ...) salen sin depender de la celda."""
    filas = [[None] * 6, [None] * 6, [None] * 6,
             ["Tipo Pedido", "Origen", "Org.compras", "Grupo compras", "Sociedad", "Destino"],
             ["ZUB", "CE02", "CCT1", "TAE", "TC04", "CE02"],
             [None] * 6,
             ["N°", "SKU", "Qty", "Lote", "Fecha", "Origen", "CE", "Destino", "Almacén", "Vehículo", "Pedido", "Entrega", "Descripción", "Grupo"],
             [1, "240087725", 5, "LOTE1", "23.12.2026", "EC01", "CE02", "MKPA", "MDA", "Rampla", 6000288360, 8705817265, "PFULL MKP00004633 23.12 14:30", 1426201]]
    lec = fulfillment.leer_plantilla(_xlsx(filas), "x.xlsx")
    ln = lec.pedido.lineas[0]
    assert (ln.sku, ln.qty, ln.lote, ln.almacen_origen, ln.centro, ln.almacen_destino) == ("240087725", 5, "LOTE1", "EC01", "CE02", "MKPA")
    assert (lec.pedido.tipo_pedido, lec.pedido.org_compras, lec.pedido.sociedad) == ("ZUB", "CCT1", "TC04")


# ---------------------------------------------------------------- ME21N con una sesión simulada
class _Columnas:
    def __init__(self, n):
        self.Count = n


class Tabla:
    def __init__(self, visibles, scroll, columnas=None):
        self.VisibleRowCount = visibles
        self.verticalScrollbar = scroll
        if columnas:
            self.Columns = _Columnas(columnas)


class Barra:
    def __init__(self, texto="", tipo="S"):
        self.Text, self.MessageType = texto, tipo


class CampoTabla(Campo):
    def __init__(self, ses, campo, fila):
        super().__init__("")
        self._ses, self._campo, self._fila = ses, campo, fila

    @property
    def Text(self):
        return self._ses.filas.get(self._fila + self._ses.scroll.Position, {}).get(self._campo, "")

    @Text.setter
    def Text(self, v):
        if hasattr(self, "_campo"):
            self._ses.filas.setdefault(self._fila + self._ses.scroll.Position, {})[self._campo] = v


class ScrollLimitado(Scroll):
    """Como SAP: la tabla solo deja bajar hasta donde hay filas (lo escrito y una libre), no hasta donde uno pida."""

    def __init__(self, ses, maximo=100, page=3, holgura=1, solo_procesadas=False):
        super().__init__(maximo, page)
        self._ses, self._holgura, self._solo_procesadas = ses, holgura, solo_procesadas

    @property
    def Position(self):
        return self._pos

    @Position.setter
    def Position(self, v):
        escritas = self._ses.procesadas if self._solo_procesadas else len([f for f in self._ses.filas.values() if f.get("EMATN")])
        self._pos = max(0, min(v, escritas + self._holgura - self.PageSize))
        self.historia.append(self._pos)


class SesionME21N:
    """ME21N: la tabla de posiciones con las columnas en el orden que se le pida, pocas filas visibles y scroll."""

    PREFIJO = {"EMATN": "ctxt", "MENGE": "txt", "CHARG": "ctxt", "EEIND": "ctxt", "RESLO_BEZ": "ctxt", "NAME1": "ctxt", "LGOBE": "ctxt"}

    def __init__(self, columnas, visibles=3, pedido="6000288360", n_columnas=None, cabecera_cerrada=False, visibles_sin_cabecera=None,
                 material_solo_lectura=False, ilegible_tras_enter=False):
        self.columnas = columnas                      # {campo técnico: índice de columna}
        # como ME21N de verdad: con la cabecera cerrada (pantalla 0016) el botón la abre; abierta (0013) el botón la cierra y la tabla gana filas
        self.cerrada, self.abierta, self.visibles_sin_cabecera = cabecera_cerrada, False, visibles_sin_cabecera
        self.material_solo_lectura, self.bloqueadas = material_solo_lectura, set()      # el material aceptado por SAP deja de ser «ctxt»
        self.ilegible_tras_enter, self.enter_con_filas, self.procesadas = ilegible_tras_enter, 0, 0   # tras el Enter la tabla no devuelve celdas
        self.n_columnas, self.sondeos = n_columnas, []
        self.visibles, self.pedido = visibles, pedido
        self.scroll = Scroll(100, visibles)
        self.filas: dict[int, dict] = {}
        self.cabecera: dict[str, str] = {}
        self.teclas: list[int] = []
        self.okcd = Campo()
        self.barra = Barra()
        self.Busy = False
        self.comandos: list[str] = []
        self.apretados: list[str] = []

    def findById(self, ident):
        if ident == "wnd[0]/tbar[0]/okcd":
            return self.okcd
        if ident == "wnd[0]":
            return self
        if ident == sap.BARRA_ESTADO:
            return self.barra
        if ident == ff.ME_TABLA:
            return Tabla(self.visibles, self.scroll, self.n_columnas)
        if self.cerrada:
            if ident == ff.ME_BTN_ABRIR_CAB and not self.abierta:
                return _Boton(self, ident)
            if ident == ff.ME_BTN_CERRAR_CAB and self.abierta:
                return _Boton(self, ident)
            if ident.startswith(ff.ME_CAB_CERRADA + "/") and not self.abierta:
                return self.cabecera.setdefault(ident.rsplit("/", 1)[1], Campo())
            if ident.startswith(ff.ME_ORG + "/") and self.abierta:
                return self.cabecera.setdefault(ident.rsplit("/", 1)[1], Campo())
            if not ident.startswith(ff.ME_TABLA + "/") and ident.startswith("wnd[0]/usr/"):
                raise KeyError(ident)
        if ident.startswith(ff.ME_TABLA + "/"):
            pref_campo, _, coord = ident[len(ff.ME_TABLA) + 1:].partition("[")
            col, _, fila = coord.rstrip("]").partition(",")
            self.sondeos.append((pref_campo, int(col), int(fila)))
            if self.ilegible_tras_enter and self.enter_con_filas and "[" in ident and int(fila) < 99 and not self.cerrada_lectura_ok():
                raise KeyError(ident)
            for pref in ("ctxt", "txt"):
                if pref_campo.startswith(pref + "MEPO1211-"):
                    campo = pref_campo[len(pref) + 9:]
                    esperado = self.PREFIJO.get(campo)
                    if campo == "EMATN" and (self.scroll.Position + int(fila)) in self.bloqueadas:
                        esperado = "txt"                      # ya aceptado por SAP: solo para leer
                    if esperado == pref and self.columnas.get(campo) == int(col) and int(fila) < self.visibles:
                        return CampoTabla(self, campo, int(fila))
            raise KeyError(ident)
        for base in (ff.ME_CAB, ff.ME_ORG):
            if ident.startswith(base + "/"):
                c = self.cabecera.setdefault(ident.rsplit("/", 1)[1], Campo())
                return c
        raise KeyError(ident)                         # wnd[1] y todo lo demás

    def cerrada_lectura_ok(self):
        return False

    def sendVKey(self, k):
        self.teclas.append(k)
        con_comando = bool(self.okcd.Text)                          # un Enter que manda un comando (/n al salir) no es el de los datos
        if k == 0 and self.filas and not con_comando:
            self.enter_con_filas += 1
            self.procesadas = len([f for f in self.filas.values() if f.get("EMATN")])
        if k == 0 and self.okcd.Text:
            self.comandos.append(self.okcd.Text)
            self.okcd.Text = ""
        if k == 0 and self.material_solo_lectura:
            self.bloqueadas |= {i for i, f in self.filas.items() if f.get("EMATN")}
        if k == 11:
            self.barra = Barra(f"Pedido traslado entre centros creado con el número {self.pedido}")


@pytest.fixture(autouse=True)
def _sin_esperas(monkeypatch):
    monkeypatch.setattr(sap.time, "sleep", lambda *_: None)
    monkeypatch.setattr(sap, "PAUSA_PAGINA", 0)


def _pedido(n=7):
    return fulfillment.PedidoFF(centro_suministrador="CE02", interlocutor_codigo="PTC02", descripcion="PFULL 23.12 14:30",
                                lineas=[fulfillment.LineaFF(sku=f"90000{i:04d}", qty=i + 1, lote="LOTE1", fecha="23.12.2026",
                                                            almacen_origen="EC01", centro="CE02", almacen_destino="MKPA")
                                        for i in range(n)])


LAYOUT_A = {"EMATN": 4, "MENGE": 6, "EEIND": 9, "NAME1": 11, "LGOBE": 12, "CHARG": 13, "RESLO_BEZ": 33}      # el del script grabado
LAYOUT_B = {"LGOBE": 2, "MENGE": 3, "EMATN": 8, "RESLO_BEZ": 5, "CHARG": 6, "EEIND": 7, "NAME1": 10}        # otro analista


@pytest.mark.parametrize("layout", [LAYOUT_A, LAYOUT_B])
def test_me21n_escribe_cada_dato_en_su_columna_sea_cual_sea_el_layout(layout):
    ses = SesionME21N(layout, visibles=3)
    r = ff.crear_pedido_traslado(_pedido(7), ses=ses)
    assert r.ok and r.pedido_sap == "6000288360", r.mensaje
    assert sorted(ses.filas) == list(range(7))                              # 7 líneas, en 3 pantallas, sin pisarse
    for i in range(7):
        assert ses.filas[i] == {"EMATN": f"90000{i:04d}", "MENGE": str(i + 1), "CHARG": "LOTE1", "EEIND": "23.12.2026",
                                "RESLO_BEZ": "EC01", "NAME1": "CE02", "LGOBE": "MKPA"}
    assert 11 in ses.teclas and ses.comandos[0] == "/nME21N"
    assert ses.cabecera["cmbMEPO_TOPLINE-BSART"].Key == "ZUB" and ses.cabecera["ctxtMEPO_TOPLINE-SUPERFIELD"].Text == "CE02"
    assert ses.cabecera["ctxtMEPO1222-BUKRS"].Text == "TC04" and ses.cabecera["ctxtMEPO1222-EKGRP"].Text == "TAE"


def test_me21n_en_ensayo_llena_y_sale_sin_grabar():
    ses = SesionME21N(LAYOUT_A)
    r = ff.crear_pedido_traslado(_pedido(2), ensayo=True, ses=ses)
    assert r.ok and not r.pedido_sap and "sin grabar" in r.mensaje and 11 not in ses.teclas
    assert ses.filas[1]["EMATN"] == "900000001"


def test_me21n_avisa_si_el_layout_no_trae_la_cantidad():
    ses = SesionME21N({k: v for k, v in LAYOUT_A.items() if k != "MENGE"})
    r = ff.crear_pedido_traslado(_pedido(2), ses=ses)
    assert not r.ok and "MENGE" in r.mensaje and not ses.filas and 11 not in ses.teclas
    # una columna opcional que falta no frena: se anota y sigue
    ses = SesionME21N({k: v for k, v in LAYOUT_A.items() if k != "LGOBE"})
    r = ff.crear_pedido_traslado(_pedido(2), ses=ses)
    assert r.ok and any("LGOBE" in i for i in r.incidencias)


def test_me21n_no_inventa_el_numero_si_sap_no_lo_devuelve():
    ses = SesionME21N(LAYOUT_A, pedido="sin número")
    r = ff.crear_pedido_traslado(_pedido(1), ses=ses)
    assert not r.ok and not r.pedido_sap and "no devolvió el número" in r.mensaje


# ---------------------------------------------------------------- VL02N y VL10B simulados
class SesionVL02N:
    def __init__(self, filas, columnas=(0, 1), visibles=4):
        self.col_f, self.col_p = columnas
        self.visibles = visibles
        self.funcion = {i: Campo(v) for i, v in enumerate(filas)}
        for campo in self.funcion.values():
            campo.Key = campo.Text
        self.codigo = {i: Campo("") for i in range(visibles)}
        for i in range(len(filas), visibles):
            self.funcion[i] = Campo("")
            self.funcion[i].Key = ""
        self.entrega = Campo()
        self.okcd = Campo()
        self.teclas = []
        self.barra = Barra()
        self.Busy = False

    def findById(self, ident):
        if ident == "wnd[0]/tbar[0]/okcd":
            return self.okcd
        if ident == "wnd[0]":
            return self
        if ident == sap.BARRA_ESTADO:
            return self.barra
        if ident == "wnd[0]/usr/ctxtLIKP-VBELN":
            return self.entrega
        if ident == ff.VL02N_PESTANA or ident == "wnd[0]/tbar[1]/btn[8]":
            return Campo()
        if ident == ff.VL02N_TABLA:
            return Tabla(self.visibles, Scroll(0, self.visibles))
        if ident.startswith(ff.VL02N_TABLA + "/"):
            pref_campo, _, coord = ident[len(ff.VL02N_TABLA) + 1:].partition("[")
            col, _, fila = coord.rstrip("]").partition(",")
            col, fila = int(col), int(fila)
            if pref_campo == "cmb" + ff.CAMPO_FUNCION and col == self.col_f and fila in self.funcion:
                return self.funcion[fila]
            if pref_campo == "ctxt" + ff.CAMPO_INTERLOCUTOR and col == self.col_p and fila in self.codigo:
                return self.codigo[fila]
        raise KeyError(ident)

    def sendVKey(self, k):
        self.teclas.append(k)


def test_vl02n_cambia_el_interlocutor_existente_o_usa_la_fila_libre():
    ses = SesionVL02N(["WE", "AG"], columnas=(2, 5))            # las columnas no están donde las grabó el script
    r = ff.asignar_interlocutor("8705817265", "AG", "PTC02", ses=ses)
    assert r.ok and ses.entrega.Text == "8705817265" and ses.codigo[1].Text == "PTC02" and ses.codigo[0].Text == "" and 11 in ses.teclas
    ses = SesionVL02N(["WE"])                                   # la función no está: va a la primera fila libre
    r = ff.asignar_interlocutor("8705817265", "SP", "338984", ses=ses)
    assert r.ok and ses.funcion[1].Key == "SP" and ses.codigo[1].Text == "338984"
    ses = SesionVL02N(["WE", "AG"])
    r = ff.asignar_interlocutor("8705817265", "AG", "PTC02", ensayo=True, ses=ses)
    assert r.ok and 11 not in ses.teclas and ses.codigo[1].Text == "PTC02"
    assert not ff.asignar_interlocutor("", "AG", "PTC02", ses=SesionVL02N(["WE"])).ok


class Grilla:
    def __init__(self, ses):
        self.ses, self.SelectedRows = ses, ""
        self.RowCount = 1

    def GetCellValue(self, fila, campo):
        return "8705817265" if (campo == "VBELN" and self.ses.creada) else ""


class SesionVL10B:
    def __init__(self, con_lista=True):
        self.con_lista, self.creada = con_lista, False
        self.okcd, self.teclas, self.barra, self.Busy = Campo(), [], Barra(), False
        self.pedido = Campo()
        self.grilla = Grilla(self)
        self.apretados = []

    def findById(self, ident):
        if ident == "wnd[0]/tbar[0]/okcd":
            return self.okcd
        if ident == "wnd[0]":
            return self
        if ident == sap.BARRA_ESTADO:
            return self.barra
        if ident == ff.VL10B_FILA_PEDIDO.format(0):
            return self.pedido
        if ident == ff.VL10B_GRILLA:
            if not self.con_lista:
                raise KeyError(ident)
            return self.grilla
        if ident in (ff.VL10B_PESTANA, ff.VL10B_MULTI_PEDIDOS, "wnd[0]/usr/ctxtST_LEDAT-LOW", "wnd[0]/usr/ctxtST_LEDAT-HIGH",
                     "wnd[1]/tbar[0]/btn[16]", "wnd[1]/tbar[0]/btn[8]", "wnd[0]/tbar[1]/btn[8]", "wnd[0]/tbar[1]/btn[19]"):
            return _Boton(self, ident)
        raise KeyError(ident)

    def sendVKey(self, k):
        self.teclas.append(k)


class _Boton(Campo):
    def __init__(self, ses, ident):
        super().__init__("")
        self._ses, self._ident = ses, ident

    def press(self):
        self._ses.apretados.append(self._ident)
        if self._ident == "wnd[0]/tbar[1]/btn[19]":
            self._ses.creada = True
        if self._ident == ff.ME_BTN_ABRIR_CAB:
            self._ses.abierta = True
        if self._ident == ff.ME_BTN_CERRAR_CAB:
            self._ses.abierta = False
            if self._ses.visibles_sin_cabecera:
                self._ses.visibles = self._ses.visibles_sin_cabecera


def test_vl10b_crea_la_entrega_y_lee_su_numero_de_la_lista():
    ses = SesionVL10B()
    r = ff.crear_entrega_de_pedido("6000288360", ses=ses)
    assert r.ok and r.entrega == "8705817265" and ses.pedido.Text == "6000288360"
    assert "wnd[0]/tbar[1]/btn[19]" in ses.apretados
    ses = SesionVL10B()
    r = ff.crear_entrega_de_pedido("6000288360", ensayo=True, ses=ses)
    assert r.ok and not r.entrega and "wnd[0]/tbar[1]/btn[19]" not in ses.apretados
    r = ff.crear_entrega_de_pedido("6000288360", ses=SesionVL10B(con_lista=False))
    assert not r.ok and "no mostró la lista" in r.mensaje


# ---------------------------------------------------------------- el proceso completo
def test_procesar_corre_las_etapas_en_orden_y_se_detiene_al_primer_error(monkeypatch):
    visto = []
    R = ff.ResultadoFF

    def pedido(p, ensayo=False, ses=None):
        visto.append("pedido")
        return R(ok=True, pedido_sap="" if ensayo else "6000288360", etapa="pedido", mensaje="pedido ok")

    def entrega(po, ensayo=False, ses=None):
        visto.append(("entrega", po))
        return R(ok=True, entrega="8705817265", etapa="entrega", mensaje="entrega ok")

    def interlocutor(e, f, cod, ensayo=False, ses=None):
        visto.append(("interlocutor", e, f, cod))
        return R(ok=True, etapa="interlocutor", mensaje="interlocutor ok")

    def grupo(entregas, referencia="", ensayo=False, ses=None, cliente="", camion="1"):
        visto.append(("grupo", list(entregas), referencia))
        from app.integrations import sap_crear
        return sap_crear.Resultado(ok=True, grupo="1426201", mensaje="grupo ok")

    monkeypatch.setattr(ff, "crear_pedido_traslado", pedido)
    monkeypatch.setattr(ff, "crear_entrega_de_pedido", entrega)
    monkeypatch.setattr(ff, "asignar_interlocutor", interlocutor)
    monkeypatch.setattr(ff, "crear_grupo", grupo)
    p = _pedido(1)
    r = ff.procesar(p, ensayo=False, ses=object())
    assert r.ok and (r.pedido_sap, r.entrega, r.grupo) == ("6000288360", "8705817265", "1426201")
    assert visto == ["pedido", ("entrega", "6000288360"), ("interlocutor", "8705817265", "AG", "PTC02"),
                     ("grupo", ["8705817265"], "PFULL 23.12 14:30")]
    # el ensayo del pedido no sigue: sin grabar no hay números reales
    visto.clear()
    r = ff.procesar(p, ensayo=True, ses=object())
    assert r.ok and visto == ["pedido"] and "desde" in r.mensaje
    # retomar con lo que ya existe: no se crea otro pedido
    visto.clear()
    r = ff.procesar(p, ensayo=False, desde="interlocutor", entrega="8705817265", ses=object())
    assert r.ok and visto[0][0] == "interlocutor" and r.grupo == "1426201"
    # un error detiene todo y deja los números ya creados
    monkeypatch.setattr(ff, "crear_entrega_de_pedido", lambda po, ensayo=False, ses=None: R(ok=False, etapa="entrega", mensaje="sin stock"))
    visto.clear()
    r = ff.procesar(p, ensayo=False, ses=object())
    assert not r.ok and r.pedido_sap == "6000288360" and r.etapa == "entrega" and "sin stock" in r.mensaje and visto == ["pedido"]
    with pytest.raises(ValueError):
        ff.procesar(p, desde="otra", ses=object())


# ---------------------------------------------------------------- API
def test_api_plantilla_y_lectura(c):  # noqa: F811
    r = c.get("/api/fulfillment/plantilla")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    r = c.post("/api/fulfillment/leer", files={"file": ("p.xlsx", r.content)})
    d = r.json()
    assert r.status_code == 200 and not d["errores"] and len(d["pedido"]["lineas"]) == 2
    assert d["lectura"]["columnas"]["qty"] == "Cantidad" and d["pedido"]["lineas"][0]["almacen_destino"] == "MKPA"


def test_api_crea_en_sap_con_ensayo_por_defecto_y_avisa_lo_ya_creado(c, monkeypatch):  # noqa: F811
    vistos = {}

    def falso(p, ensayo=True, desde="pedido", pedido_sap="", entrega="", ses=None, avance=None, al_avanzar=None):
        vistos.update(ensayo=ensayo, desde=desde, lineas=len(p.lineas), pedido_sap=pedido_sap, entrega=entrega)
        if desde == "entrega":
            return sap_fulfillment.ResultadoFF(ok=False, pedido_sap=pedido_sap, etapa="entrega", mensaje="sin stock")
        return sap_fulfillment.ResultadoFF(ok=True, ensayo=ensayo, etapa="pedido", pedido_sap="" if ensayo else "6000288360", mensaje="ok")

    monkeypatch.setattr(sap_fulfillment, "procesar", falso)
    pedido = {**_pedido(2).a_dict(), "fecha": "2026-12-23"}
    t = _esperar_job(c, c.post("/api/sap/fulfillment", json={"pedido": pedido}).json()["id"])
    assert t["estado"] == "ok" and vistos["ensayo"] is True and vistos["lineas"] == 2        # sin pedir nada, es ensayo
    t = _esperar_job(c, c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": False}).json()["id"])
    assert t["estado"] == "ok" and t["datos"]["pedido_sap"] == "6000288360"
    t = _esperar_job(c, c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": False, "desde": "entrega",
                                                             "pedido_sap": "6000288360"}).json()["id"])
    assert t["estado"] == "error" and "sin stock" in t["error"] and "Ya existe en SAP: pedido 6000288360" in t["error"]
    # validaciones antes de tocar SAP
    assert c.post("/api/sap/fulfillment", json={"pedido": {"lineas": []}}).status_code == 422
    sin_fecha = c.post("/api/sap/fulfillment", json={"pedido": _pedido(1).a_dict()})
    assert sin_fecha.status_code == 422 and "fecha" in sin_fecha.json()["detail"]
    sin_ref = c.post("/api/sap/fulfillment", json={"pedido": {**pedido, "descripcion": ""}})
    assert sin_ref.status_code == 422 and "referencia" in sin_ref.json()["detail"]
    assert c.post("/api/sap/fulfillment", json={"pedido": pedido, "desde": "entrega"}).status_code == 422
    assert c.post("/api/sap/fulfillment", json={"pedido": pedido, "desde": "grupo"}).status_code == 422
    assert c.post("/api/sap/fulfillment", json={"pedido": pedido, "desde": "nada"}).status_code == 422


def test_me21n_no_graba_si_las_lineas_no_quedaron_escritas(monkeypatch):
    """Con columnas «fijas» que no corresponden al layout, nada se escribe: se detiene en vez de grabar un pedido vacío."""
    monkeypatch.setattr(ff, "_columnas_de", lambda ses, t, campos, pref: {d: (LAYOUT_A[c], "txt" if c == "MENGE" else "ctxt") for d, c in campos.items()})
    ses = SesionME21N(LAYOUT_B)
    r = ff.crear_pedido_traslado(_pedido(2), ses=ses)
    assert not r.ok and "Se detuvo sin grabar" in r.mensaje and 11 not in ses.teclas


def test_la_busqueda_de_columnas_se_limita_a_las_que_tiene_la_tabla():
    """Un campo que no está en el layout no recorre 60 columnas por cada prefijo: se para en las columnas de la tabla."""
    layout = {k: v for k, v in LAYOUT_B.items() if k != "LGOBE"}
    ses = SesionME21N(layout, n_columnas=11)
    assert ff.crear_pedido_traslado(_pedido(1), ses=ses).ok
    sondeos_de_busqueda = [s for s in ses.sondeos if s[2] == 0]
    # más allá de las columnas que dice la tabla solo se sigue buscando lo que falta (LGOBE) y con una sola forma de campo
    lejanos = {p for p, c, _ in sondeos_de_busqueda if c > 10}
    assert lejanos == {"ctxtMEPO1211-LGOBE"} and max(c for _, c, _ in sondeos_de_busqueda) <= 60
    # cada campo que sí está se encuentra al primer intento de prefijo (MENGE es txt, el resto ctxt)
    assert ("ctxtMEPO1211-EMATN", 8, 0) in ses.sondeos and ("txtMEPO1211-MENGE", 3, 0) in ses.sondeos
    assert not any(p == "txtMEPO1211-EMATN" for p, _, _ in ses.sondeos)


def test_las_cantidades_escritas_con_formato_chileno_se_leen_bien():
    num = fulfillment._numero
    assert num("1.500") == 1500 and num("1.234,5") == 1234.5 and num("2,5") == 2.5 and num("12") == 12 and num("abc") is None
    assert num(7) == 7 and num(True) is None and num("") is None


def test_cada_pedido_tiene_su_cubicaje_sin_pisar_el_cubicador_libre(c, tmp_path):  # noqa: F811
    from .test_api import _medidas_vev
    skus = _medidas_vev(c, tmp_path)
    libre = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": skus[0], "qty": 3}], "modo": "MDA"}).json()
    a = c.post("/api/fulfillment/cubicaje", json={"id": "pa1", "lineas": [{"sku": s, "qty": 4} for s in skus[:3]]})
    b = c.post("/api/fulfillment/cubicaje", json={"id": "pb2", "vista": "camion50", "lineas": [{"sku": skus[5], "qty": 2}]})
    assert a.status_code == 200 and b.status_code == 200
    da, db = a.json(), b.json()
    assert sum(f["unidades"] for f in da["filas"]) == 12 and sum(f["unidades"] for f in db["filas"]) == 2
    assert da["camiones"][0]["tipo"].lower().startswith("rampla") and db["camiones"][0]["tipo"].lower().startswith("camion")
    assert da["visor"] != db["visor"] and da["visor"].split("/")[-1].startswith("ff_pa1_")      # cada pedido, su propio visor
    # el cubicador libre sigue con lo suyo
    assert c.get("/api/cubicaje-libre").json()["visor"] == libre["visor"]
    # sin productos o sin id no se cubica; al quitar el pedido se olvida su cubicaje y sus archivos
    assert c.post("/api/fulfillment/cubicaje", json={"id": "pa1", "lineas": []}).status_code == 422
    assert c.delete("/api/fulfillment/cubicaje/pa1").status_code == 204
    from app.config import settings
    from app.db import SessionLocal
    from app.models import Config
    assert not list(__import__("pathlib").Path(settings.visores_dir).glob("ff_pa1_*"))
    with SessionLocal() as s:
        assert s.get(Config, "cubicaje_ff_pa1") is None and s.get(Config, "cubicaje_ff_pb2") is not None


# ---------------------------------------------------------------- historial
def _historial(c):  # noqa: F811
    return c.get("/api/fulfillment/historial").json()


def _falso_procesar(monkeypatch, etapas_ok, falla=None, numeros=None):
    """Un `procesar` que termina bien las etapas pedidas y avisa de cada una, como el real."""
    numeros = numeros or {"pedido": "6000288360", "entrega": "8705817265", "grupo": "1426201"}

    def falso(p, ensayo=True, desde="pedido", pedido_sap="", entrega="", ses=None, avance=None, al_avanzar=None):
        total = sap_fulfillment.ResultadoFF(pedido_sap=pedido_sap, entrega=entrega)
        for etapa in etapas_ok:
            if etapa == "pedido":
                total.pedido_sap = numeros["pedido"]
            elif etapa == "entrega":
                total.entrega = numeros["entrega"]
            elif etapa == "grupo":
                total.grupo = numeros["grupo"]
            total.etapa, total.mensaje = etapa, f"{etapa} ok"
            if al_avanzar:
                al_avanzar(total)
        if falla:
            total.etapa, total.mensaje, total.ok = falla[0], falla[1], False
            return total
        total.ok = True
        return total
    monkeypatch.setattr(sap_fulfillment, "procesar", falso)


def test_lo_que_se_crea_en_sap_queda_en_el_historial_y_el_ensayo_no(c, monkeypatch):  # noqa: F811
    _falso_procesar(monkeypatch, ["pedido", "entrega", "interlocutor", "grupo"])
    pedido = {**_pedido(2).a_dict(), "fecha": "2026-12-23"}
    t = _esperar_job(c, c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": True}).json()["id"])
    assert t["estado"] == "ok" and _historial(c) == []                                 # un ensayo no crea nada: nada que recordar
    r = c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": False, "archivo": "ped_a.xlsx", "vehiculo": "rampla",
                                             "cubicaje": "1 Rampla 53 · 61,0 %"}).json()
    t = _esperar_job(c, r["id"])
    assert t["estado"] == "ok" and r["historial_id"] == t["datos"]["historial_id"]
    h = _historial(c)
    assert len(h) == 1 and h[0]["estado"] == "completo" and (h[0]["pedido_sap"], h[0]["entrega"], h[0]["grupo"]) == ("6000288360", "8705817265", "1426201")
    assert (h[0]["archivo"], h[0]["referencia"], h[0]["fecha"], h[0]["productos"], h[0]["unidades"]) == ("ped_a.xlsx", "PFULL 23.12 14:30", "23.12.2026", 2, 3)
    assert h[0]["cubicaje"] == "1 Rampla 53 · 61,0 %"
    d = c.get(f"/api/fulfillment/historial/{h[0]['id']}").json()
    assert len(d["pedido"]["lineas"]) == 2 and d["pedido"]["fecha"] == "23.12.2026"      # con el pedido completo para retomarlo
    assert c.delete(f"/api/fulfillment/historial/{h[0]['id']}").status_code == 409        # lo completado queda como registro
    assert c.get("/api/fulfillment/historial/999").status_code == 404


def test_un_pedido_cortado_a_la_mitad_conserva_sus_numeros_y_se_retoma_en_el_mismo_registro(c, monkeypatch):  # noqa: F811
    pedido = {**_pedido(2).a_dict(), "fecha": "2026-12-23"}
    _falso_procesar(monkeypatch, ["pedido"], falla=("entrega", "sin stock"))
    r = c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": False}).json()
    t = _esperar_job(c, r["id"])
    assert t["estado"] == "error" and "Ya existe en SAP: pedido 6000288360" in t["error"]
    h = _historial(c)
    assert len(h) == 1 and h[0]["estado"] == "parcial" and h[0]["pedido_sap"] == "6000288360" and h[0]["etapa"] == "pedido" and "sin stock" in h[0]["mensaje"]
    # se retoma desde la entrega con el mismo registro: no se duplica ni se pierde el número del pedido
    _falso_procesar(monkeypatch, ["entrega", "interlocutor", "grupo"])
    r2 = c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": False, "desde": "entrega", "pedido_sap": "6000288360",
                                              "historial_id": r["historial_id"]}).json()
    assert r2["historial_id"] == r["historial_id"] and _esperar_job(c, r2["id"])["estado"] == "ok"
    h = _historial(c)
    assert len(h) == 1 and h[0]["estado"] == "completo" and h[0]["pedido_sap"] == "6000288360" and h[0]["grupo"] == "1426201"


def test_si_no_se_alcanzo_a_crear_nada_en_sap_no_queda_registro(c, monkeypatch):  # noqa: F811
    pedido = {**_pedido(1).a_dict(), "fecha": "2026-12-23"}
    _falso_procesar(monkeypatch, [], falla=("pedido", "SAP no está abierto"))
    t = _esperar_job(c, c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": False}).json()["id"])
    assert t["estado"] == "error" and _historial(c) == []
    # una excepción a mitad de camino también guarda lo ya creado

    def revienta(p, ensayo=True, desde="pedido", pedido_sap="", entrega="", ses=None, avance=None, al_avanzar=None):
        total = sap_fulfillment.ResultadoFF(pedido_sap="6000288360", etapa="pedido")
        al_avanzar(total)
        raise RuntimeError("se cayó la conexión con SAP")
    monkeypatch.setattr(sap_fulfillment, "procesar", revienta)
    t = _esperar_job(c, c.post("/api/sap/fulfillment", json={"pedido": pedido, "ensayo": False}).json()["id"])
    h = _historial(c)
    assert t["estado"] == "error" and len(h) == 1 and h[0]["estado"] == "parcial" and h[0]["pedido_sap"] == "6000288360"
    # un pedido parcial se puede quitar del historial
    assert c.delete(f"/api/fulfillment/historial/{h[0]['id']}").status_code == 204 and _historial(c) == []


def test_la_migracion_del_historial_crea_la_tabla_sin_tocar_lo_demas(tmp_path):
    import sqlite3
    from .test_migraciones import _alembic
    base = tmp_path / "t.db"
    _alembic(base, "0013")
    con = sqlite3.connect(base)
    assert not con.execute("select name from sqlite_master where name='pedidos_fulfillment'").fetchall()
    con.close()
    _alembic(base, "head")
    con = sqlite3.connect(base)
    cols = {r[1] for r in con.execute("pragma table_info(pedidos_fulfillment)")}
    assert {"pedido_sap", "entrega", "grupo", "estado", "datos", "usuario"} <= cols
    con.close()


def _muchas_lineas(n):
    return fulfillment.PedidoFF(centro_suministrador="CE02", lineas=[
        fulfillment.LineaFF(sku=f"90000{i:04d}", qty=i + 1, lote="LOTE1", fecha="23.12.2026", almacen_origen="EC01", centro="CE02",
                            almacen_destino="MKPA") for i in range(n)])


def test_me21n_sigue_escribiendo_aunque_sap_solo_deje_bajar_la_tabla_hasta_donde_hay_filas():
    """Scrollear es un viaje a SAP y SAP no deja pasar de la última fila: se baja lo que deja y se sigue en la primera fila libre."""
    for visibles, n in ((3, 10), (12, 30), (5, 5), (4, 9)):
        ses = SesionME21N(LAYOUT_A, visibles=visibles)
        ses.scroll = ScrollLimitado(ses, page=visibles)
        r = ff.crear_pedido_traslado(_muchas_lineas(n), ses=ses)
        assert r.ok and r.pedido_sap, (visibles, n, r.mensaje)
        assert sorted(ses.filas) == list(range(n)) and all(ses.filas[i]["EMATN"] == f"90000{i:04d}" and ses.filas[i]["MENGE"] == str(i + 1)
                                                         for i in range(n)), (visibles, n)


def test_me21n_se_detiene_sin_grabar_si_la_tabla_no_baja_nada():
    ses = SesionME21N(LAYOUT_A, visibles=3)
    ses.scroll = ScrollLimitado(ses, page=3, holgura=-1000)          # una tabla que no deja avanzar
    r = ff.crear_pedido_traslado(_muchas_lineas(7), ses=ses)
    assert not r.ok and "no dejó avanzar" in r.mensaje and 11 not in ses.teclas


def test_me21n_graba_aunque_la_tabla_no_se_deje_leer_despues_del_enter():
    """Error real: tras el Enter la celda del SKU no se leía y el script se detenía sin grabar, con el pedido a la vista en pantalla.
    Ya no depende de releer la tabla: escribe todo, un Enter, guarda y toma el número de la barra de estado."""
    ses = SesionME21N(LAYOUT_A, visibles=8, material_solo_lectura=True, ilegible_tras_enter=True)
    r = ff.crear_pedido_traslado(_muchas_lineas(6), ses=ses)
    assert r.ok and r.pedido_sap == "6000288360" and 11 in ses.teclas, r.mensaje
    assert sorted(ses.filas) == list(range(6))


def test_me21n_sigue_la_secuencia_del_script_grabado_con_la_cabecera_cerrada():
    """Cabecera cerrada: se escribe el centro, el botón la abre, se llenan los datos de compras, se cierra y la tabla gana filas."""
    ses = SesionME21N(LAYOUT_A, visibles=3, cabecera_cerrada=True, visibles_sin_cabecera=24, material_solo_lectura=True)
    r = ff.crear_pedido_traslado(_muchas_lineas(19), ses=ses)
    assert r.ok and r.pedido_sap, r.mensaje
    assert ses.apretados == [ff.ME_BTN_ABRIR_CAB, ff.ME_BTN_CERRAR_CAB]                  # abre y cierra, una vez cada uno
    assert ses.cabecera["ctxtMEPO_TOPLINE-SUPERFIELD"].Text == "CE02" and ses.cabecera["ctxtMEPO1222-EKORG"].Text == "CCT1"
    assert ses.cabecera["ctxtMEPO1222-BUKRS"].Text == "TC04" and 26 not in ses.teclas and 29 not in ses.teclas
    assert sorted(ses.filas) == list(range(19)) and ses.scroll.historia == []             # las 19 líneas caben sin scrollear nada
    assert ses.enter_con_filas == 1                                                       # un solo Enter con todo escrito, y se guarda


def test_me21n_si_hay_mas_lineas_que_filas_scrollea_y_aun_asi_da_un_enter_solo_cuando_sap_no_cuenta_lo_escrito():
    # SAP solo cuenta como filas lo que ya procesó: para pasar a la página siguiente hace falta un Enter y se reintenta
    ses = SesionME21N(LAYOUT_A, visibles=5)
    ses.scroll = ScrollLimitado(ses, page=5, solo_procesadas=True)
    r = ff.crear_pedido_traslado(_muchas_lineas(12), ses=ses)
    assert r.ok and sorted(ses.filas) == list(range(12)) and all(ses.filas[i]["EMATN"] == f"90000{i:04d}" for i in range(12))
    assert ses.enter_con_filas > 1                                                       # SAP cuenta solo lo procesado: hace falta un Enter por cada tramo


def test_el_numero_de_pedido_sale_de_la_barra_de_estado():
    ses = SesionME21N(LAYOUT_A, visibles=8, pedido="6000288999")
    r = ff.crear_pedido_traslado(_muchas_lineas(2), ses=ses)
    assert r.ok and r.pedido_sap == "6000288999"
    ses = SesionME21N(LAYOUT_A, visibles=8, pedido="sin número")
    r = ff.crear_pedido_traslado(_muchas_lineas(2), ses=ses)
    assert not r.ok and "no devolvió el número" in r.mensaje and "sin número" in r.mensaje


def test_el_cubicaje_de_cada_pedido_dtc_se_puede_ajustar_a_mano(c, tmp_path):  # noqa: F811
    """Lo que se mueve en el 3D de un pedido DTC se guarda en ese pedido, rehace lo que lleva cada camión y no toca a los demás."""
    from .test_api import _medidas_vev, _mover_cajas_en_el_visor
    skus = _medidas_vev(c, tmp_path)
    a = c.post("/api/fulfillment/cubicaje", json={"id": "pa1", "lineas": [{"sku": s, "qty": 6} for s in skus[:3]]}).json()
    b = c.post("/api/fulfillment/cubicaje", json={"id": "pb2", "lineas": [{"sku": skus[4], "qty": 5}]}).json()
    total = a["unidades"]
    assert len(a["camiones"]) == 1 and total == 18 and "ajustado" not in a
    r = c.post("/api/fulfillment/cubicaje/pa1/ajustes", json={"visor": _mover_cajas_en_el_visor(a["visor_json"], 5, True)})
    assert r.status_code == 200, r.text
    aj = r.json()
    assert [x["numero"] for x in aj["camiones"]] == [1, 2] and aj["unidades"] == total and aj["ajustado"] and aj["visor_json"]
    assert sorted(x["unidades"] for x in aj["carga_por_camion"]) == [5, total - 5]            # lo que lleva cada camión sale de lo ajustado
    # queda guardado en su espacio y el otro pedido sigue como estaba
    assert c.post("/api/fulfillment/cubicaje/pb2/ajustes", json={"visor": "no es json"}).status_code == 422
    assert c.post("/api/fulfillment/cubicaje/pb2/ajustes", json={"visor": b["visor_json"]}).status_code == 200
    # recalcular (volver a la sugerencia) descarta los ajustes de ese pedido
    otra = c.post("/api/fulfillment/cubicaje", json={"id": "pa1", "lineas": [{"sku": s, "qty": 6} for s in skus[:3]]}).json()
    assert len(otra["camiones"]) == 1 and "ajustado" not in otra
    # un pedido que no se cubicó no se puede ajustar
    assert c.post("/api/fulfillment/cubicaje/nada/ajustes", json={"visor": b["visor_json"]}).status_code == 404
