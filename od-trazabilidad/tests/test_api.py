import os
import tempfile
from pathlib import Path

import pytest

_tmp = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/test.db"
os.environ["VISORES_DIR"] = f"{_tmp}/visores"       # los visores de prueba no pisan los reales

from fastapi.testclient import TestClient  # noqa: E402

from app.db import engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base  # noqa: E402

# Paquete real armado desde Vicente_S_Proy_Automatización.xlsm
LINEAS = [
    {"sku": "900081624", "desc": "MDWMT16W", "pendiente": 11, "enEntrega": 0},
    {"sku": "900276673", "desc": "COCINA FE5SXC", "pendiente": 40, "enEntrega": 0},
    {"sku": "900276672", "desc": "COCINA FE4SXC", "pendiente": 100, "enEntrega": 0},
    {"sku": "240086651", "desc": "EXPERIENCE CARE 14 SZ", "pendiente": 22, "enEntrega": 8},
    {"sku": "900276668", "desc": "COCINA FM4SSC", "pendiente": 40, "enEntrega": 0},
    {"sku": "900276666", "desc": "COCINA FM4TSC", "pendiente": 50, "enEntrega": 0},
]
ENTREGA = {"entrega": 8705699485, "pedido": 4005171502, "camion": 1, "vehiculo": "Rampla 53",
           "grupo": "1387800", "cita": "", "fecha": "", "hora": "", "carga": "MIX",
           "lineas": [{"sku": "900081624", "qty": 11}, {"sku": "900276672", "qty": 10},
                      {"sku": "240086651", "qty": 22}, {"sku": "900276668", "qty": 40},
                      {"sku": "900276666", "qty": 50}]}


def paquete(evento, pedidos=True, entregas=True, **extra):
    d = {"tipo": "od-traz", "v": 1, "evento": evento, "cliente": "PARIS", "un": "SDA",
         "modalidad": "Predistribuido",
         "pedidos": [{"pedido": "4005171502", "oc": "527512", "fechaOC": "2026-09-15",
                      "lineas": LINEAS}] if pedidos else [],
         "entregas": [dict(ENTREGA)] if entregas else [], "sapOk": []}
    d.update(extra)
    return d


@pytest.fixture()
def c():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    return TestClient(app)


def _estado(c):
    return c.get("/api/estado").json()


def test_flujo_script_completo(c):
    assert c.post("/api/paquetes", json=paquete("pedido", entregas=False)).status_code == 200
    ped = _estado(c)["pedidos"][0]
    assert sum(l["qty"] for l in ped["lineas"]) == 271
    assert {l["sku"]: l["externa"] for l in ped["lineas"]}["240086651"] == 8
    assert ped["oc"] == "527512" and ped["fechaOC"] == "2026-09-15"

    assert c.post("/api/paquetes", json=paquete("entregas")).json()["entregas"] == 1
    c.post("/api/paquetes", json=paquete("grupos"))
    ent = dict(ENTREGA, cita="111409", fecha="2026-09-21", hora="09:00")
    r = c.post("/api/paquetes", json=paquete("fecha_sap", pedidos=False, entregas=False,
                                             sapOk=["1387800"]) | {"entregas": [ent]})
    assert r.status_code == 200

    e = _estado(c)["entregas"][0]
    assert e["cita"] == {"numero": "111409", "fecha": "2026-09-21", "hora": "09:00"}
    assert all(e["pasos"][k]["ok"] for k in ("solicitada", "confirmada", "sap"))
    assert "etq" not in e["pasos"]
    assert sum(l["qty"] for l in e["lineas"]) == 133
    assert e["region"] == "RM" and e["carga"] == "MIX"
    assert e["un"] == "SDA" and e["tipo"] == "Predistribuido"
    assert len([x for x in e["log"] if x["origen"] == "script"]) == 3

    # Reenviar el pedido no baja cantidades ni duplica lo externo
    c.post("/api/paquetes", json=paquete("pedido", entregas=False))
    ped = _estado(c)["pedidos"][0]
    assert sum(l["qty"] for l in ped["lineas"]) == 271


def test_crud_entrega_y_reglas(c):
    r = c.put("/api/pedidos/4001", json={"pedido": "4001", "cliente": "paris", "canal": "RETAIL",
                                         "lineas": [{"sku": "0001", "desc": "X", "qty": 5}]})
    assert r.json()["cliente"] == "PARIS" and r.json()["lineas"][0]["sku"] == "1"

    base = {"entrega": "87", "pedido": "4001", "lineas": [{"sku": "1", "qty": 5}]}
    # confirmar sin fecha/hora -> 422
    r = c.put("/api/entregas/87", json=base | {"pasos": {"confirmada": {"ok": True}}})
    assert r.status_code == 422
    # paso inexistente -> 422
    assert c.put("/api/entregas/87", json=base | {"pasos": {"inventado": {"ok": True}}}).status_code == 422

    log = [{"at": "2026-09-17T12:00:00Z", "txt": "Entrega creada"}]
    r = c.put("/api/entregas/87", json=base | {"cita": {"fecha": "2026-09-20", "hora": "08:00"},
                                               "pasos": {"confirmada": {"ok": True}}, "log": log})
    assert r.status_code == 200 and r.json()["pasos"]["confirmada"]["ok"]
    # mismo log reenviado no se duplica
    r = c.put("/api/entregas/87", json=base | {"log": log + [{"at": "2026-09-17T12:05:00Z", "txt": "Otra"}]})
    # el historial trae la línea automática de creación más las que manda la web
    assert [x["txt"] for x in r.json()["log"]][0] == "Entrega creada"
    assert len(r.json()["log"]) == 3

    v1 = c.get("/api/version").json()["version"]
    assert c.delete("/api/pedidos/4001").status_code == 204
    assert c.get("/api/version").json()["version"] != v1
    assert _estado(c)["entregas"] == []   # borrado en cascada


def test_cerrar_un_pedido_no_lo_borra_y_se_puede_reabrir(c):
    """Un pedido vencido sin stock se cierra (no se elimina): conserva entregas y líneas, y se puede reabrir."""
    c.post("/api/paquetes", json=paquete("pedido")); c.post("/api/paquetes", json=paquete("entregas"))
    num = "4005171502"
    assert not c.get("/api/estado").json()["pedidos"][0]["cerrado"]
    d = c.post(f"/api/pedidos/{num}/cerrar", json={"motivo": "Vencido sin stock"}).json()
    assert d["cerrado"] and d["motivoCierre"] == "Vencido sin stock"
    est = c.get("/api/estado").json()
    ped = next(p for p in est["pedidos"] if p["pedido"] == num)
    assert ped["cerrado"] and ped["motivoCierre"] == "Vencido sin stock" and len(ped["lineas"]) == len(LINEAS)
    assert est["entregas"], "las entregas se conservan"
    # guardar el pedido (edición desde la web) no lo reabre ni pierde el motivo
    c.put(f"/api/pedidos/{num}", json={"pedido": num, "cliente": "PARIS", "lineas": ped["lineas"]})
    ped = next(p for p in c.get("/api/estado").json()["pedidos"] if p["pedido"] == num)
    assert ped["cerrado"] and ped["motivoCierre"] == "Vencido sin stock"
    d = c.post(f"/api/pedidos/{num}/reabrir").json()
    assert not d["cerrado"] and d["motivoCierre"] == ""
    assert c.post("/api/pedidos/999/cerrar", json={}).status_code == 404
    assert c.post("/api/pedidos/999/reabrir").status_code == 404


def test_nota_de_credito_devuelve_unidades_a_por_suministrar_y_se_puede_anular(c):
    """El cliente devolvió unidades ya facturadas: salen de la entrega y el pedido vuelve a tenerlas por suministrar."""
    from app import domain
    from app.db import SessionLocal
    c.post("/api/paquetes", json=paquete("pedido")); c.post("/api/paquetes", json=paquete("entregas"))
    num, ent = "4005171502", str(ENTREGA["entrega"])
    qty = {l["sku"]: l["qty"] for l in ENTREGA["lineas"]}
    url = f"/api/entregas/{ent}/notas-credito"

    def lineas_de_la_entrega():
        e = next(x for x in c.get("/api/estado").json()["entregas"] if x["entrega"] == ent)
        return {l["sku"]: l["qty"] for l in e["lineas"]}, e
    # validaciones: número, cantidades y producto de la entrega
    assert c.post(url, json={"numero": "", "lineas": [{"sku": "900081624", "qty": 2}]}).status_code == 422
    assert c.post(url, json={"numero": "NC1", "lineas": [{"sku": "900081624", "qty": 0}]}).status_code == 422
    assert c.post(url, json={"numero": "NC1", "lineas": [{"sku": "900081624", "qty": qty["900081624"] + 1}]}).status_code == 422
    assert c.post(url, json={"numero": "NC1", "lineas": [{"sku": "123", "qty": 1}]}).status_code == 422
    assert c.post("/api/entregas/9999/notas-credito", json={"numero": "NC1", "lineas": []}).status_code == 422
    assert lineas_de_la_entrega()[0] == qty                              # nada cambió

    d = c.post(url, json={"numero": "NC-77", "motivo": "Dañado en destino",
                          "lineas": [{"sku": "900081624", "qty": 2}, {"sku": "900276672", "qty": 3}]}).json()
    assert {l["sku"]: l["qty"] for l in d["lineas"]}["900081624"] == qty["900081624"] - 2
    ncs = c.get("/api/estado").json()["notas_credito"]
    assert sorted((n["numero"], n["sku"], n["qty"], n["motivo"], n["entrega"]) for n in ncs) == [
        ("NC-77", "900081624", 2, "Dañado en destino", ent), ("NC-77", "900276672", 3, "Dañado en destino", ent)]
    assert any("Nota de crédito NC-77" in x["txt"] for x in lineas_de_la_entrega()[1]["log"])
    # el nuevo suministro las considera: SAP dice que falta 0, pero el pedido volvió a tener 2 y 3 por suministrar
    with SessionLocal() as s:
        netas, _ = domain.netear_posiciones(s, num, [{"sku": "900081624", "qty_pendiente": 2, "qty_entrega": 2}])
    assert netas and netas[0]["qty_pendiente"] == 2

    # anular la nota devuelve las unidades a la entrega
    assert c.delete(f"{url}/NC-77").status_code == 200
    assert lineas_de_la_entrega()[0] == qty and c.get("/api/estado").json()["notas_credito"] == []
    assert c.delete(f"{url}/NC-77").status_code == 404

    # devolución completa: la entrega queda anulada, y al anular la nota vuelve a estar activa
    c.post(url, json={"numero": "NC-80", "lineas": [{"sku": k, "qty": v} for k, v in qty.items()]})
    assert lineas_de_la_entrega()[1]["anulada"] is True
    c.delete(f"{url}/NC-80")
    assert lineas_de_la_entrega()[1]["anulada"] is False and lineas_de_la_entrega()[0] == qty


def test_entrega_sin_pedido(c):
    r = c.put("/api/entregas/9", json={"entrega": "9", "pedido": "nope", "lineas": [{"sku": "1", "qty": 1}]})
    assert r.status_code == 422


def test_ya_no_hay_acciones_de_excel(c):
    """La plataforma no ejecuta macros: no hay catálogo ni libro, solo el seguimiento de los trabajos nativos."""
    assert c.get("/api/acciones").status_code == 404
    assert c.post("/api/acciones/cubicar").status_code in (404, 405)
    assert c.get("/api/acciones/trabajos/no-existe").status_code == 404
    from app.config import settings
    assert not hasattr(settings, "macros_workbook") and not hasattr(settings, "acciones")


def test_archivos(c):
    c.put("/api/pedidos/4001", json={"pedido": "4001", "cliente": "PARIS",
                                     "lineas": [{"sku": "1", "qty": 1}]})
    r = c.post("/api/archivos", data={"pedido": "4001", "grupo": "777", "tipo": "pdf"},
               files={"file": ("camion.pdf", b"%PDF-1.4 test", "application/pdf")})
    assert r.status_code == 201 and r.json()["grupo"] == "777"
    aid = r.json()["id"]
    assert c.get(f"/archivos/{aid}").content.startswith(b"%PDF")
    assert [a["nombre"] for a in _estado(c)["archivos"]] == ["camion.pdf"]
    # formato no permitido
    assert c.post("/api/archivos", data={"pedido": "4001"},
                  files={"file": ("x.exe", b"MZ", "application/octet-stream")}).status_code == 422
    assert c.delete(f"/api/archivos/{aid}").status_code == 204
    assert _estado(c)["archivos"] == []


def test_plan_sop(c, monkeypatch):
    from app.integrations import bases
    c.put("/api/pedidos/4001", json={"pedido": "4001", "cliente": "PARIS",
          "lineas": [{"sku": "0900081624", "qty": 50}, {"sku": "111", "qty": 5}]})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {
        "plan": 100.0, "vendido": 30.0, "pdte_mes": 20.0, "tipo": "CONSENSO"}} if g == "PARIS" else {})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {"900081624": {"cantidad": 40, "fecha": "2026-09-20"}})
    r = c.get("/api/plan/4001").json()
    assert r["ok"] and r["grupo"] == "PARIS" and r["tipo_plan"] == "CONSENSO"
    assert r["productos"]["900081624"]["plan"]["vendido"] == 30
    assert r["productos"]["900081624"]["disponible"]["cantidad"] == 40
    assert r["productos"]["111"] == {"plan": None, "disponible": None}

    def falla(g, fresco=False):
        raise RuntimeError("Login failed")
    monkeypatch.setattr(bases, "plan_sop", falla)
    r = c.get("/api/plan/4001").json()
    assert r["ok"] is False and "Login failed" in r["error"]


def test_lectura_sap_directa(c, monkeypatch):
    import time
    from app.integrations import sap
    monkeypatch.setattr(sap, "leer_pedido", lambda ped, pu, f: sap.Lectura(pedido=ped, posiciones=[
        sap.Posicion("000900081624", 11, 11), sap.Posicion("900276672", 10, 100)]))
    r = c.post("/api/sap/leer_pedido", json={"pedido": "4005171502", "puesto": "pn01",
                                             "fecha": "2026-09-17", "cliente": "paris"})
    assert r.status_code == 202
    tid = r.json()["id"]
    for _ in range(50):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    assert t["estado"] == "ok" and t["datos"]["agregadas"] == 2
    ped = _estado(c)["pedidos"][0]
    assert ped["cliente"] == "PARIS"
    assert {l["sku"]: l["qty"] for l in ped["lineas"]} == {"900081624": 11, "900276672": 100}
    # validaciones
    assert c.post("/api/sap/leer_pedido", json={"pedido": "abc", "puesto": "PN01"}).status_code == 422
    assert c.post("/api/sap/leer_pedido", json={"pedido": "4001", "puesto": "!!"}).status_code == 422


def test_asignar_visor_a_camion(c):
    c.put("/api/pedidos/4001", json={"pedido": "4001", "cliente": "PARIS", "lineas": [{"sku": "1", "qty": 1}]})
    a = c.post("/api/archivos", data={"pedido": "4001", "tipo": "adjunto"},
               files={"file": ("visor.html", b"<html>visor</html>", "text/html")}).json()
    assert c.patch(f"/api/archivos/{a['id']}", json={"grupo": "777"}).json()["grupo"] == "777"
    r = c.get(f"/archivos/{a['id']}")
    assert r.headers["content-disposition"].startswith("inline")


def test_descripcion_desde_maestra(c, monkeypatch, tmp_path):
    from openpyxl import Workbook
    from app.integrations import maestra
    wb = Workbook(); ws = wb.active; ws.title = "MAESTRA HOMOLOGACION"
    ws.append(["RUT proveedor", "COD. PROD. PROVEEDOR (ELUX)", "Canal", "Descripción", "NOMBRE CLIENTE"])
    ws.append([1, 900276671, "RETAIL", "COCINA FE5SXC", "PARIS"])
    ws.append([1, "900276671", "RETAIL", "otra descripcion", "HITES"])   # duplicado: manda la primera
    ruta = tmp_path / "maestra.xlsx"; wb.save(ruta)
    monkeypatch.setattr(maestra.settings.__class__, "maestra_homologacion", str(ruta), raising=False)
    object.__setattr__(maestra.settings, "maestra_homologacion", str(ruta))
    maestra._estado.update(mtime=None, revisado=0.0, datos={})
    c.put("/api/pedidos/4001", json={"pedido": "4001", "cliente": "PARIS",
          "lineas": [{"sku": "900276671", "qty": 27}, {"sku": "555", "desc": "manual", "qty": 1}]})
    lineas = {l["sku"]: l["desc"] for l in _estado(c)["pedidos"][0]["lineas"]}
    assert lineas == {"900276671": "COCINA FE5SXC", "555": "manual"}
    assert c.get("/api/salud").json()["maestra"]["productos"] == 1


# ---------------- Análisis (fórmulas de 02_Posiciones) ----------------
def test_alertas_como_excel():
    from app.analisis import alerta
    assert alerta(0, 27, 48) == "Sin stock"          # caso real: J=0
    assert alerta(30, 20, 25) == "Completo"
    assert alerta(30, 20, 10) == "Limitado SOP"       # T<K y T<=J
    assert alerta(5, 20, 25) == "Stock parcial"


def test_calculo_caso_real():
    from app.analisis import calcular, en_entrega_por_modelo, grupo_sop, codigo_cliente
    assert grupo_sop("paris") == "PARIS" and codigo_cliente("PARIS") == "266566"
    assert grupo_sop("LA POLAR") == "ABC" and grupo_sop("Copelec") == "REGION 3"
    zsd = [{"Nombre Codigo de Material": "COCINA FM5SSC", "Qty. En Entrega": 5},
           {"Nombre Codigo de Material": "cocina  fm5ssc", "Qty. En Entrega": "3"},
           {"Nombre Codigo de Material": "OTRA", "Qty. En Entrega": 99}]
    ent = en_entrega_por_modelo(zsd)
    med = {"900276671": {"desc": "900276671 COCINA FM5SSC", "max_camion": 270},
           "111": {"desc": "111 LAVADORA X", "max_camion": 100}}
    plan = {"900276671": {"plan": 126, "vendido": 78}, "111": {"plan": 50, "vendido": 0}}
    pos = [{"sku": "111", "qty_entrega": 40, "qty_pendiente": 40},
           {"sku": "900276671", "qty_entrega": 0, "qty_pendiente": 27},
           {"sku": "999", "qty_entrega": 10, "qty_pendiente": 10}]
    r = calcular(pos, plan, ent, med, {"900276671": {"cantidad": 132, "fecha": "2026-09-23"}})
    f = {x["sku"]: x for x in r["filas"]}
    assert f["900276671"]["en_entrega"] == 8 and f["900276671"]["saldo"] == 126 - 78 - 8
    assert f["900276671"]["alerta"] == "Sin stock" and f["900276671"]["carga"] == 0
    assert f["900276671"]["disponibilidad"] == "132 - 2026-09-23"
    assert f["111"]["alerta"] == "Completo" and f["111"]["carga"] == 40 and f["111"]["ocupacion"] == 0.4
    assert f["999"]["descripcion"] == "Producto no Encontrado" and f["999"]["ocupacion"] == 0
    assert [x["sku"] for x in r["filas"]][0] == "900276671"        # ordenado por alerta
    assert r["alertadas"] == ["900276671", "999"] or set(r["alertadas"]) == {"900276671", "999"}
    # ajuste manual de carga
    r2 = calcular(pos, plan, ent, med, {}, ajustes={"111": 20})
    assert {x["sku"]: x for x in r2["filas"]}["111"]["ocupacion"] == 0.2


def test_analisis_en_un_clic(c, monkeypatch):
    import time
    from app.integrations import sap, bases, base_medidas
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[
        sap.Posicion("900276671", 0, 27), sap.Posicion("111", 40, 40)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda cli, mats, carpeta, nombre, **kw: [
        {"Nombre Codigo de Material": "COCINA FM5SSC", "Qty. En Entrega": 0}])
    llamados = {}
    def mmbe(skus, avance=None):
        llamados["skus"] = skus
        return {s: {"cd30": 5, "reserva_cd30": 1, "ec01": 0, "tp01": 2} for s in skus}
    monkeypatch.setattr(sap, "mmbe", mmbe)
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900276671": {"plan": 126, "vendido": 78, "pdte_mes": 76, "saldo": 0, "tipo": "CONSENSO"},
                                                      "111": {"plan": 50, "vendido": 0, "pdte_mes": 0, "saldo": 0, "tipo": "CONSENSO"}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    monkeypatch.setattr(bases, "oc_de", lambda pedido: "7788990011")        # OC de Pedidos Ingresados
    monkeypatch.setattr(base_medidas, "medidas", lambda: {"900276671": {"desc": "900276671 COCINA FM5SSC", "max_camion": 270},
                                                          "111": {"desc": "111 LAVADORA X", "max_camion": 100}})
    r = c.post("/api/analisis/4005171502", json={"puesto": "PN01", "cliente": "PARIS", "fecha": "2026-09-22"})
    assert r.status_code == 202
    tid = r.json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    assert t["estado"] == "ok", t
    assert llamados["skus"] == ["900276671"]                     # MMBE solo para alertados
    a = c.get("/api/analisis/4005171502").json()
    f = {x["sku"]: x for x in a["resultado"]["filas"]}
    assert f["900276671"]["saldo"] == 48 and f["900276671"]["stock"]["cd30"] == 5
    assert _estado(c)["pedidos"][0]["cliente"] == "PARIS"
    assert _estado(c)["pedidos"][0]["oc"] == "7788990011"        # la OC sale de Pedidos Ingresados
    # ajustar carga y volver al calculado
    a = c.put("/api/analisis/4005171502/carga", json={"sku": "111", "carga": 20}).json()
    assert {x["sku"]: x for x in a["resultado"]["filas"]}["111"]["carga"] == 20
    a = c.put("/api/analisis/4005171502/carga", json={"sku": "111", "carga": ""}).json()
    assert {x["sku"]: x for x in a["resultado"]["filas"]}["111"]["carga"] == 40
    assert c.put("/api/analisis/4005171502/carga", json={"sku": "111", "carga": -3}).status_code == 422


def test_cubicaje_desde_analisis(c, monkeypatch, tmp_path):
    from app.integrations import base_medidas, bases, sap
    from app.config import settings
    # análisis previo (la carga del cubicaje sale de ahí)
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[
        sap.Posicion("900081624", 30, 30), sap.Posicion("900276671", 20, 20)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {"plan": 500, "vendido": 0},
                                                      "900276671": {"plan": 500, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    medidas = {"900081624": {"desc": "900081624 MDWMT16W", "max_camion": 90},
               "900276671": {"desc": "900276671 COCINA FM5SSC", "max_camion": 80}}
    monkeypatch.setattr(base_medidas, "medidas", lambda: medidas)
    monkeypatch.setattr(base_medidas, "filas", lambda: [
        ["900081624", "900081624 MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4],
        ["900276671", "900276671 COCINA FM5SSC", 1, 62, 66, 90, 40, "Y", "N", "N", 80, 3]])
    import time
    r = c.post("/api/analisis/4001", json={"puesto": "PN01", "cliente": "PARIS"})
    tid = r.json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    assert t["estado"] == "ok", t

    plantilla = tmp_path / "Plantilla_Visor.html"
    plantilla.write_text("<html>VISOR __CUBICAJE_JSON__</html>", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))

    d = c.post("/api/cubicaje/4001", json={}).json()
    assert d["modo"] == "MDA" and d["unidades"] == 50 and d["camiones"]
    assert d["filas"][0]["tipo_carga"] == "Mono-pedido"
    assert d["visor"].startswith("/visor/pedido_4001_")
    assert "VISOR" in c.get(d["visor"]).text and '"camiones"' in c.get(d["visor"]).text
    assert c.get("/api/cubicaje/4001").json()["unidades"] == 50
    # los modos SDA también funcionan y entregan el detalle por pallet
    d2 = c.post("/api/cubicaje/4001", json={"modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER"}).json()
    assert d2["modo"] == "SDA STOCK" and d2["filas04"] and d2["pallets_detalle"]
    assert sum(f["unidades"] for f in d2["filas04"]) == 50
    assert c.post("/api/cubicaje/9999", json={}).status_code == 422

    # Ajustar la carga de un pedido ya cubicado rehace el camión en el mismo paso
    a = c.put("/api/analisis/4001/carga", json={"sku": "900081624", "carga": 10})
    assert a.status_code == 200, a.text
    cub = a.json()["cubicaje"]
    assert cub and not cub.get("error"), cub
    assert cub["unidades"] == 30                 # 10 ajustadas + 20 de la otra posición
    assert cub["modo"] == "SDA STOCK"            # conserva el modo del cubicaje anterior


def test_visor_no_se_acumula(c, monkeypatch, tmp_path):
    """El visor se sirve desde /visor con sus librerías y no se acumulan versiones."""
    from app.config import settings
    from app.integrations import base_medidas, bases, sap
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(
        pedido=p, posiciones=[sap.Posicion("900081624", 10, 10)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {"plan": 100, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    filas = [["900081624", "900081624 MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4]]
    monkeypatch.setattr(base_medidas, "filas", lambda: filas)
    monkeypatch.setattr(base_medidas, "medidas", lambda: {"900081624": {"desc": "MDWMT16W", "max_camion": 90}})
    origen = tmp_path / "Visor"
    origen.mkdir()
    (origen / "Plantilla_Visor.html").write_text(
        '<html><script src="visor/three.min.js"></script><script>const D=__CUBICAJE_JSON__;</script></html>',
        encoding="utf-8")
    for lib in ("three.min.js", "jspdf.min.js", "gltf_loader.js", "scania_data.js"):
        (origen / lib).write_text(f"// {lib}", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(origen / "Plantilla_Visor.html"))
    object.__setattr__(settings, "visor_assets", str(origen))

    import time
    tid = c.post("/api/analisis/4002", json={"puesto": "PN01", "cliente": "PARIS"}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    v1 = c.post("/api/cubicaje/4002", json={}).json()["visor"]
    v2 = c.post("/api/cubicaje/4002", json={}).json()["visor"]
    assert v1.startswith("/visor/pedido_4002_") and v1 != v2
    carpeta = Path(settings.visores_dir)
    assert len(list(carpeta.glob("pedido_4002_*.html"))) == 1        # no se acumulan
    assert (carpeta / "visor" / "three.min.js").exists()             # librerías copiadas
    r = c.get(v2)
    assert r.status_code == 200 and "camiones" in r.text
    assert c.get("/visor/visor/three.min.js").status_code == 200     # las sirve la plataforma


def test_el_visor_aparte_se_arma_con_la_plantilla_de_hoy(c):
    """Un visor guardado antes de una mejora (PDF en blanco y negro, vista desde arriba…) se abre «aparte» con la plantilla
    actual y sus mismos datos: el PDF que se descarga sale igual en todos lados."""
    from pathlib import Path
    from app.config import settings
    anterior = settings.plantilla_visor
    object.__setattr__(settings, "plantilla_visor", str(Path(__file__).resolve().parent.parent / "web" / "visor" / "Plantilla_Visor.html"))
    carpeta = Path(settings.visores_dir)
    carpeta.mkdir(parents=True, exist_ok=True)
    datos = '{"camiones":[{"idx":1,"tipo":"Rampla 53","items":[],"cajas":[],"pallets":[]}],"pedido":"VIEJO-77"}'
    (carpeta / "pedido_9999_viejo.html").write_text(
        f"<html><body>plantilla antigua\nlet DATA={datos};\n</body></html>", encoding="utf-8")
    r = c.get("/visor/pedido_9999_viejo.html")
    assert r.status_code == 200
    assert "plantilla antigua" not in r.text and "PLANTA, DESDE ARRIBA" in r.text      # plantilla nueva
    assert f"let DATA={datos};" in r.text                                              # los datos del cubicaje, intactos
    object.__setattr__(settings, "plantilla_visor", anterior)
    assert c.get("/visor/no_existe.html").status_code == 404
    assert c.get("/visor/..%2Ftrazabilidad.html").status_code in (404, 400)


def _archivo_medidas(tmp_path, filas):
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Base para carga"
    ws.append(["EasyCargo plantilla de la importación"])
    ws.append(["Grupo", "Descripción", "Piezas", "Longitud", "Anchura", "Altura", "Peso total",
               "Apilar", "Inclinar", "Rotar", "Máx Camión", "Máx Pallet"])
    ws.append([None, None, None, "centímetros", None, None, "kilogramos", "Y/N", "Y/N", "Y/N"])
    for f in filas:
        ws.append(f)
    ruta = tmp_path / "Base de Medidas.xlsm"; wb.save(ruta)
    return ruta


def test_carga_masiva_de_medidas(c, tmp_path):
    f1 = _archivo_medidas(tmp_path, [
        ["0900081624", "MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4],
        ["900276671", "COCINA FM5SSC", 1, 62, 66, 90, 40, "y", "n", "n", 80, 3],
        ["SIN-MEDIDAS", "producto incompleto", 1, 0, 0, 0, 0, "N", "N", "N", 0, 0],
    ])
    with open(f1, "rb") as fh:
        r = c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())}).json()
    assert r["nuevos"] == 2 and r["ignorados"] == 1 and r["productos"] == 2
    assert r["ejemplos_ignorados"] == ["SIN-MEDIDAS"]

    filas = {m["sku"]: m for m in c.get("/api/medidas").json()["filas"]}
    assert set(filas) == {"900081624", "900276671"}          # ceros a la izquierda normalizados
    assert filas["900081624"]["largo"] == 60 and filas["900276671"]["apilar"] == "Y"

    # segunda carga: uno cambia, otro se agrega, el resto queda igual
    f2 = _archivo_medidas(tmp_path, [
        ["0900081624", "MDWMT16W", 1, 61, 65, 85, 38.5, "Y", "N", "N", 90, 4],
        ["900276671", "COCINA FM5SSC", 1, 62, 66, 90, 40, "Y", "N", "N", 80, 3],
        ["900999999", "PRODUCTO NUEVO", 1, 40, 40, 40, 10, "Y", "N", "N", 100, 10],
    ])
    with open(f2, "rb") as fh:
        r = c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())}).json()
    assert (r["nuevos"], r["actualizados"], r["sin_cambios"]) == (1, 1, 1)
    assert r["productos"] == 3 and r["ultima_carga"]

    # corrección manual de un producto
    r = c.put("/api/medidas/900999999", json={"descripcion": "CORREGIDO", "piezas": 1, "largo": 45,
                                              "ancho": 40, "alto": 40, "peso": 10, "apilar": "Y",
                                              "inclinar": "N", "rotar": "N", "max_camion": 100,
                                              "max_pallet": 10}).json()
    assert r["filas"][0]["largo"] == 45 and r["filas"][0]["descripcion"] == "CORREGIDO"
    assert c.put("/api/medidas/900999999", json={"largo": 0}).status_code == 422
    assert c.post("/api/medidas/importar", files={"file": ("x.txt", b"nada")}).status_code == 422
    assert c.get("/api/medidas?buscar=COCINA").json()["filas"][0]["sku"] == "900276671"
    assert c.get("/api/salud").json()["medidas_cargadas"]["productos"] == 3


def test_predistribuido_y_modo_por_sucursal(c, monkeypatch, tmp_path):
    import time
    from app.config import settings
    from app.integrations import base_medidas, bases, sap
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[
        sap.Posicion("900081624", 40, 40), sap.Posicion("900276671", 40, 40)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {"plan": 500, "vendido": 0},
                                                      "900276671": {"plan": 500, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    filas = [["900081624", "900081624 MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4],
             ["900276671", "900276671 COCINA FM5SSC", 1, 62, 66, 90, 40, "Y", "N", "N", 80, 3]]
    monkeypatch.setattr(base_medidas, "filas", lambda: filas)
    monkeypatch.setattr(base_medidas, "medidas", lambda: {r[0]: {"desc": r[1], "max_camion": r[10]} for r in filas})
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    object.__setattr__(settings, "visor_assets", str(tmp_path))

    tid = c.post("/api/analisis/4010", json={"puesto": "PN01", "cliente": "PARIS"}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)

    # sin tabla de reparto, el modo avisa
    r = c.post("/api/cubicaje/4010", json={"modo": "MDA PREDISTRIBUIDO", "caja_master": "SIN CAJA MASTER"})
    assert r.status_code == 422 and "Predistribuido" in r.json()["detail"]

    # se pega la tabla (acepta tabulaciones, punto y coma y encabezado)
    texto = "Sucursal\tSKU\tUnidades\nSUC-01\t0900081624\t20\nSUC-02;900276671;15\nSUC-01,900276671,mal"
    d = c.put("/api/predistribuido/4010", json={"texto": texto}).json()
    assert d["sucursales"] == ["SUC-01", "SUC-02"] and d["unidades"] == 35
    assert d["filas"][0]["sku"] == "900081624"        # ceros a la izquierda normalizados
    assert len(d["errores"]) == 1 and "no es una cantidad" in d["errores"][0]

    d = c.post("/api/cubicaje/4010", json={"modo": "MDA PREDISTRIBUIDO", "caja_master": "SIN CAJA MASTER"}).json()
    assert d["modo"] == "MDA PREDISTRIBUIDO" and d["unidades"] == 35
    assert {f["sucursal"] for f in d["filas"]} == {"SUC-01", "SUC-02"}
    assert c.get("/api/predistribuido/4010").json()["unidades"] == 35

    # el mismo reparto, ahora desde la plantilla Excel (reemplaza la tabla anterior)
    from openpyxl import Workbook
    libro = Workbook(); ws = libro.active; ws.title = "Predistribuido"
    ws.append(["Sucursal", "SKU", "Unidades", "Unidades por bulto (opcional)"])
    ws.append(["suc-01", "0900081624", 20, None])     # minúsculas y ceros a la izquierda
    ws.append(["SUC-03", 900276671, 25, 5])           # SKU como número, con bulto del cliente
    ws.append(["SUC-04", "900276671", "mal", None])   # cantidad inválida: se informa
    ws.append([None, None, None, None])               # fila vacía: se salta
    ws.append(["SUC-05", "900081624", 0, None])       # en cero: se ignora
    ruta = tmp_path / "reparto.xlsx"; libro.save(ruta)
    with open(ruta, "rb") as fh:
        r = c.post("/api/predistribuido/4010/importar", files={"file": ("reparto.xlsx", fh.read())})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["sucursales"] == ["SUC-01", "SUC-03"] and d["unidades"] == 45
    assert [f["por_bulto"] for f in d["filas"]] == [0, 5]
    assert len(d["errores"]) == 1 and d["errores"][0].startswith("fila 4")
    assert c.get("/api/predistribuido/4010").json()["unidades"] == 45

    # las unidades por bulto llegan al motor (las usa SDA Predistribuido)
    from app.cubicaje import motor
    recibido = {}
    original = motor.cubicaje_sda_predistribuido
    def espia(posiciones, predist, *a, **k):
        recibido["filas"] = predist
        return original(posiciones, predist, *a, **k)
    monkeypatch.setattr(motor, "cubicaje_sda_predistribuido", espia)
    r = c.post("/api/cubicaje/4010", json={"modo": "SDA PREDISTRIBUIDO", "caja_master": "SIN CAJA MASTER"})
    assert r.status_code == 200, r.text
    assert [(f.sucursal, f.por_bulto) for f in recibido["filas"]] == [("SUC-01", 0), ("SUC-03", 5)]


def test_plantilla_de_predistribuido(c, tmp_path):
    from io import BytesIO
    from openpyxl import Workbook, load_workbook
    r = c.get("/api/predistribuido/plantilla")
    assert r.status_code == 200 and "plantilla_predistribuido.xlsx" in r.headers["content-disposition"]
    wb = load_workbook(BytesIO(r.content))
    assert wb.sheetnames == ["Predistribuido", "Cómo se usa"]
    assert [x.value for x in wb["Predistribuido"][1]] == [
        "Sucursal", "SKU", "Unidades", "Unidades por bulto (opcional)"]

    # la plantilla tal como se descarga se puede importar sin tocarla
    d = c.post("/api/predistribuido/4030/importar",
               files={"file": ("plantilla_predistribuido.xlsx", r.content)}).json()
    assert d["sucursales"] == ["SUC-01", "SUC-02"] and d["unidades"] == 30 and d["errores"] == []

    # las columnas se ubican por nombre: sirve aunque el cliente cambie el orden
    from openpyxl import Workbook as _WB
    otro = _WB(); ws = otro.active
    ws.append(["Código", "Tienda", "Descripción", "Cantidad"])
    ws.append(["900081624", "suc-09", "MICROONDAS", 7])
    ruta = tmp_path / "otro.xlsx"; otro.save(ruta)
    with open(ruta, "rb") as fh:
        d = c.post("/api/predistribuido/4031/importar", files={"file": ("otro.xlsx", fh.read())}).json()
    assert [(f["sucursal"], f["sku"], f["unidades"]) for f in d["filas"]] == [("SUC-09", "900081624", 7)]

    # si falta una columna obligatoria, se dice cuál
    sin_cant = _WB(); sin_cant.active.append(["Sucursal", "SKU"]); sin_cant.active.append(["S1", "900081624"])
    ruta = tmp_path / "sin.xlsx"; sin_cant.save(ruta)
    with open(ruta, "rb") as fh:
        r = c.post("/api/predistribuido/4032/importar", files={"file": ("sin.xlsx", fh.read())})
    assert r.status_code == 422 and "Unidades" in r.json()["detail"]

    # sin encabezado se asume el orden de la plantilla
    crudo = _WB(); crudo.active.append(["SUC-01", "900081624", 4])
    ruta = tmp_path / "crudo.xlsx"; crudo.save(ruta)
    with open(ruta, "rb") as fh:
        d = c.post("/api/predistribuido/4033/importar", files={"file": ("crudo.xlsx", fh.read())}).json()
    assert d["unidades"] == 4

    # formato equivocado y archivo sin filas válidas: se rechazan sin tocar lo guardado
    assert c.post("/api/predistribuido/4020/importar",
                  files={"file": ("x.txt", b"nada")}).status_code == 422
    vacio = Workbook(); vacio.active.append(["Sucursal", "SKU", "Unidades"])
    vacio.active.append(["SUC-01", "900081624", "mal"])
    ruta = tmp_path / "vacio.xlsx"; vacio.save(ruta)
    with open(ruta, "rb") as fh:
        r = c.post("/api/predistribuido/4020/importar", files={"file": ("vacio.xlsx", fh.read())})
    assert r.status_code == 422 and "fila 2" in r.json()["detail"]
    assert c.get("/api/predistribuido/4020").json()["filas"] == []


def test_cubicador_libre_usa_la_columna_sucursal(c, tmp_path):
    """Antes la columna Sucursal de la plantilla se ignoraba y fundía los SKU repetidos."""
    from app.config import settings
    from openpyxl import Workbook
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))

    libro = Workbook(); ws = libro.active; ws.title = "Carga"
    ws.append(["SKU", "Unidades", "Camión fijo (opcional)", "Sucursal (opcional)"])
    ws.append(["900081624", 20, "", "SUC-01"])
    ws.append(["900081624", 10, "", "suc-02"])         # mismo SKU, otra sucursal
    ws.append(["900276671", 15, "", "SUC-01"])
    ws.append(["900276671", 5, "", ""])               # le falta la sucursal: se informa
    ruta = tmp_path / "carga.xlsx"; libro.save(ruta)
    with open(ruta, "rb") as fh:
        r = c.post("/api/cubicaje-libre/importar", files={"file": ("carga.xlsx", fh.read())})
    assert r.status_code == 200, r.text
    d = r.json()
    assert {l["sku"]: l["qty"] for l in d["lineas"]} == {"900081624": 30, "900276671": 15}
    assert [(p["sucursal"], p["sku"], p["qty"]) for p in d["predistribuido"]] == [
        ("SUC-01", "900081624", 20), ("SUC-02", "900081624", 10), ("SUC-01", "900276671", 15)]
    assert d["modo"] == "MDA PREDISTRIBUIDO"                # pasa solo al modo que usa sucursales
    assert any("predistribuido" in a.lower() for a in d["avisos"])
    assert any(e.startswith("fila 5") for e in d["errores_archivo"])
    assert d["unidades"] == 45
    assert {f["sucursal"] for f in d["filas"]} == {"SUC-01", "SUC-02"}


def test_borrado_en_sap_requiere_confirmacion(c, monkeypatch):
    import time
    from app.integrations import sap
    c.put("/api/pedidos/4100", json={"pedido": "4100", "cliente": "PARIS",
                                     "lineas": [{"sku": "1", "qty": 5}]})
    c.put("/api/entregas/8705709527", json={"entrega": "8705709527", "pedido": "4100",
                                            "grupo": "1392270", "lineas": [{"sku": "1", "qty": 5}]})
    # sin confirmar no se toca SAP
    r = c.post("/api/sap/borrar_entrega", json={"entrega": "8705709527"})
    assert r.status_code == 422 and "confirmar" in r.json()["detail"]
    assert c.post("/api/sap/borrar_entrega", json={"entrega": "abc", "confirmar": "abc"}).status_code == 422

    llamadas = []
    monkeypatch.setattr(sap, "borrar_entrega", lambda n, ses=None: (llamadas.append(n), (True, "ok"))[1])
    tid = c.post("/api/sap/borrar_entrega", json={"entrega": "8705709527",
                                                  "confirmar": "8705709527"}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    assert t["estado"] == "ok" and llamadas == ["8705709527"]
    assert _estado(c)["entregas"] == []          # se borró en SAP y después en la plataforma


def test_borrado_falla_en_sap_y_la_entrega_se_conserva(c, monkeypatch):
    import time
    from app.integrations import sap
    c.put("/api/pedidos/4101", json={"pedido": "4101", "cliente": "PARIS", "lineas": [{"sku": "1", "qty": 5}]})
    c.put("/api/entregas/8705709528", json={"entrega": "8705709528", "pedido": "4101",
                                            "lineas": [{"sku": "1", "qty": 5}]})
    monkeypatch.setattr(sap, "borrar_entrega", lambda n, ses=None: (False, "Documento facturado"))
    tid = c.post("/api/sap/borrar_entrega", json={"entrega": "8705709528",
                                                  "confirmar": "8705709528"}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    assert t["estado"] == "error" and "facturado" in t["error"]
    assert len(_estado(c)["entregas"]) == 1     # no se borró nada en la plataforma


def test_borrar_grupo_deja_las_entregas_sin_grupo(c, monkeypatch):
    import time
    from app.integrations import sap
    c.put("/api/pedidos/4102", json={"pedido": "4102", "cliente": "PARIS", "lineas": [{"sku": "1", "qty": 5}]})
    for n in ("8705709530", "8705709531"):
        c.put(f"/api/entregas/{n}", json={"entrega": n, "pedido": "4102", "grupo": "1392270",
                                          "lineas": [{"sku": "1", "qty": 2}]})
    monkeypatch.setattr(sap, "borrar_grupo", lambda g, ses=None: (True, "Grupo borrado"))
    tid = c.post("/api/sap/borrar_grupo", json={"grupo": "1392270",
                                                "confirmar": "1392270"}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    assert t["estado"] == "ok"
    ents = _estado(c)["entregas"]
    assert len(ents) == 2 and all(e["grupo"] == "" for e in ents)      # siguen, pero sin grupo
    assert all(any("borrado en SAP" in x["txt"] for x in e["log"]) for e in ents)


def test_reglas_por_cliente_editables(c):
    d = c.get("/api/clientes").json()["filas"]
    por_nombre = {x["nombre"]: x for x in d}
    assert por_nombre["PARIS"]["pallet"] == [120, 100, 150]
    assert por_nombre["HITES"]["calefon_aparte"] is True
    assert por_nombre["SODIMAC"]["hibrido"] is True and por_nombre["PARIS"]["hibrido"] is False
    assert por_nombre["PARIS"]["codigo"] == "266566"

    # cambiar el pallet de un cliente
    r = c.put("/api/clientes/PARIS", json={"pallet": [120, 100, 170], "notas": "pallet alto"}).json()
    assert r["pallet"] == [120, 100, 170] and r["notas"] == "pallet alto"
    assert c.put("/api/clientes/PARIS", json={"pallet": [0, 100, 150]}).status_code == 422

    # cliente nuevo sin tocar código
    r = c.put("/api/clientes/CLIENTE NUEVO", json={"grupo_sop": "NUEVO", "codigo": "999999",
                                                   "pallet": [110, 90, 130], "hibrido": True}).json()
    assert r["hibrido"] is True and r["pallet"] == [110, 90, 130]
    assert "CLIENTE NUEVO" in [x["nombre"] for x in c.get("/api/clientes").json()["filas"]]


def test_cubicaje_usa_el_pallet_del_cliente(c, monkeypatch, tmp_path):
    import time
    from app.config import settings
    from app.integrations import base_medidas, bases, sap
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(
        pedido=p, posiciones=[sap.Posicion("900081624", 20, 20)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {"plan": 100, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    filas = [["900081624", "900081624 MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4]]
    monkeypatch.setattr(base_medidas, "filas", lambda: filas)
    monkeypatch.setattr(base_medidas, "medidas", lambda: {"900081624": {"desc": "x", "max_camion": 90}})
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    c.put("/api/clientes/PARIS", json={"pallet": [120, 100, 165]})
    tid = c.post("/api/analisis/4200", json={"puesto": "PN01", "cliente": "PARIS"}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    d = c.post("/api/cubicaje/4200", json={"modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER"}).json()
    assert d["pallet"] == [120, 100, 165]        # toma el pallet de la tabla de clientes


def _cargar_medidas_basicas(c, tmp_path):
    f = _archivo_medidas(tmp_path, [
        ["900081624", "900081624 MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4],
        ["C900081624", "CAJA MASTER MDWMT16W", 4, 120, 65, 85, 154, "Y", "N", "N", 40, 2],
        ["900276671", "900276671 COCINA FM5SSC", 1, 62, 66, 90, 40, "Y", "N", "N", 80, 3],
    ])
    with open(f, "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})


def test_autocompletar_sku(c, tmp_path):
    _cargar_medidas_basicas(c, tmp_path)
    s = c.get("/api/medidas/sugerir?q=MDWMT").json()["sugerencias"]
    skus = [x["sku"] for x in s]
    assert "900081624" in skus and "C900081624" in skus          # sugiere también la caja master
    caja = next(x for x in s if x["sku"] == "C900081624")
    assert caja["caja_master"] is True and caja["piezas"] == 4
    assert c.get("/api/medidas/sugerir?q=9").json()["sugerencias"] == []   # muy corto, no busca
    assert [x["sku"] for x in c.get("/api/medidas/sugerir?q=COCINA").json()["sugerencias"]] == ["900276671"]


def test_cubicador_libre(c, tmp_path, monkeypatch):
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))

    # carga a mano, sin pedido y sin cliente
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "900081624", "qty": 30}],
                                            "vista": "rampla"}).json()
    assert d["unidades"] == 30 and len(d["camiones"]) == 1 and d["visor"]
    assert d["camiones"][0]["tipo"] == "Rampla 53"

    # cambiar de vista a un solo pallet: se arma en pallets y se muestra uno
    d = c.post("/api/cubicaje-libre", json={**d, "vista": "pallet",
                                            "caja_master": "SIN CAJA MASTER"}).json()
    assert d["modo_usado"] == "SDA STOCK"          # en MDA no hay pallets: usa el motor de pallets
    assert d["pallet_visto"] >= 1 and len(d["pallets_disponibles"]) >= 1
    assert d["pallets_detalle"] and d["unidades"] == 30

    # con cliente toma su pallet y sus reglas
    c.put("/api/clientes/PARIS", json={"pallet": [120, 100, 150]})
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "900081624", "qty": 10}],
                                            "cliente": "PARIS", "vista": "pallet"}).json()
    assert d["pallet"] == [120, 100, 150]

    # SKU sin medidas: se avisa y no rompe
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "999999", "qty": 5},
                                                       {"sku": "900276671", "qty": 4}]}).json()
    assert d["desconocidos"] == ["999999"] and d["unidades"] == 4

    # carga vacía: igual entrega el visor del contenedor elegido
    d = c.post("/api/cubicaje-libre", json={"lineas": [], "vista": "camion50"}).json()
    assert d["unidades"] == 0 and d["visor"] and d["camiones"] == []
    assert c.get("/api/cubicaje-libre").json()["vista"] == "camion50"   # queda guardado

    # modo SDA con caja master
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "900081624", "qty": 9}],
                                            "modo": "SDA STOCK", "caja_master": "CON CAJA MASTER",
                                            "cliente": "PARIS"}).json()
    assert sum(f["unidades"] for f in d["filas04"]) == 9
    assert any(f["cajas"] * 4 == f["unidades"] for f in d["filas04"])   # 2 cajas de 4 + 1 suelta


def test_ajustes_de_cubicaje(c, tmp_path):
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    aj = c.get("/api/ajustes-cubicaje").json()
    assert {k: aj[k] for k in ("orientacion_pallet", "celda_cm", "capacidad_pallet")} == {
        "orientacion_pallet": "largo", "celda_cm": 1, "capacidad_pallet": "geometria"}     # por defecto 1 cm: más fiel a la carga real
    assert aj["camiones"]["rampla"] == {"largo": 1540.0, "ancho": 245.0, "alto": 235.0}     # la rampla 53 mide 2350 mm de alto
    assert aj["camiones"]["camion50"] == {"largo": 620.0, "ancho": 244.0, "alto": 230.0}
    assert c.put("/api/ajustes-cubicaje", json={"orientacion_pallet": "otro"}).status_code == 422
    assert c.put("/api/ajustes-cubicaje", json={"celda_cm": 5}).status_code == 422

    carga = {"lineas": [{"sku": "900276671", "qty": 60}], "modo": "SDA STOCK",
             "caja_master": "SIN CAJA MASTER", "cliente": "PARIS", "vista": "pallet"}
    c.put("/api/clientes/PARIS", json={"pallet": [120, 100, 150]})
    d1 = c.post("/api/cubicaje-libre", json=carga).json()
    pallets_excel = len(d1["pallets_detalle"])

    c.put("/api/ajustes-cubicaje", json={"orientacion_pallet": "excel", "celda_cm": 2})
    d2 = c.post("/api/cubicaje-libre", json=carga).json()
    assert d2["ajustes"]["orientacion_pallet"] == "excel"
    assert len(d2["pallets_detalle"]) >= pallets_excel      # la del Excel usa peor el pallet
    assert sum(f["unidades"] for f in d2["filas04"]) == 60  # y no se pierde carga
    c.put("/api/ajustes-cubicaje", json={"orientacion_pallet": "excel", "celda_cm": 2})


def test_cubicador_desde_pedido_y_excel(c, tmp_path, monkeypatch):
    import time
    from app.config import settings
    from app.integrations import base_medidas, bases, sap
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))

    # sin análisis previo, avisa
    r = c.post("/api/cubicaje-libre/desde-pedido", json={"pedido": "4300"})
    assert r.status_code == 422 and "no está analizado" in r.json()["detail"]

    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[
        sap.Posicion("900081624", 30, 30), sap.Posicion("900276671", 12, 12)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {"plan": 500, "vendido": 0},
                                                      "900276671": {"plan": 500, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    monkeypatch.setattr(base_medidas, "medidas", lambda: {})
    tid = c.post("/api/analisis/4300", json={"puesto": "PN01", "cliente": "PARIS"}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)

    d = c.post("/api/cubicaje-libre/desde-pedido", json={"pedido": "4300"}).json()
    assert d["pedido"] == "4300" and d["cliente"] == "PARIS"
    assert {l["sku"] for l in d["lineas"]} == {"900081624", "900276671"}
    assert d["unidades"] == 42

    # Excel del cubicaje libre
    r = c.get("/api/cubicaje-libre/excel")
    assert r.status_code == 200 and r.content[:2] == b"PK"        # es un xlsx
    assert "cubicaje.xlsx" in r.headers["content-disposition"]
    from io import BytesIO
    from openpyxl import load_workbook
    wb = load_workbook(BytesIO(r.content))
    assert wb.sheetnames[0] == "Camiones"
    filas = list(wb["Camiones"].iter_rows(min_row=2, values_only=True))
    assert sum(f[5] for f in filas) == 42                         # unidades cuadran


def test_fijar_productos_a_un_camion(c, tmp_path):
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))

    libre = c.post("/api/cubicaje-libre", json={"lineas": [
        {"sku": "900081624", "qty": 20}, {"sku": "900276671", "qty": 20}]}).json()
    assert len(libre["camiones"]) == 1                            # los dos van juntos

    # El camión fijo se sacó del cubicador: una carga antigua que lo traiga se cubica normal
    antigua = c.post("/api/cubicaje-libre", json={"lineas": [
        {"sku": "900081624", "qty": 20, "camion": 1},
        {"sku": "900276671", "qty": 20}]}).json()
    assert len(antigua["camiones"]) == 1 and antigua["unidades"] == 40


def _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4400", cliente="PARIS"):
    import time
    from app.config import settings
    from app.integrations import base_medidas, bases, sap
    _cargar_medidas_basicas(c, tmp_path)
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[
        sap.Posicion("900081624", 30, 30), sap.Posicion("900276671", 20, 20)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {"plan": 500, "vendido": 0},
                                                      "900276671": {"plan": 500, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    monkeypatch.setattr(base_medidas, "medidas", lambda: {
        "900081624": {"desc": "900081624 MDWMT16W", "max_camion": 90},
        "900276671": {"desc": "900276671 COCINA FM5SSC", "max_camion": 80}})
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    tid = c.post(f"/api/analisis/{pedido}", json={"puesto": "PN01", "cliente": cliente}).json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    return c.post(f"/api/cubicaje/{pedido}", json={}).json()


def _esperar_job(c, tid):
    import time
    for _ in range(200):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            return t
        time.sleep(0.05)
    return t


def test_crear_entregas_ensayo_y_real(c, tmp_path, monkeypatch):
    from app.integrations import sap_crear
    cub = _preparar_cubicaje(c, tmp_path, monkeypatch)
    assert cub["camiones"]

    llamadas = []

    def falso(pedido, puesto, fecha, materiales, fecha_cita="", hora_cita="", ensayo=False, ses=None):
        llamadas.append({"pedido": pedido, "puesto": puesto, "ensayo": ensayo,
                         "materiales": dict(materiales)})
        r = sap_crear.Resultado(ok=True, ensayo=ensayo)
        if not ensayo:
            r.entrega = f"87057{len(llamadas):05d}"
        r.mensaje = "ok"
        return r

    monkeypatch.setattr(sap_crear, "crear_entrega", falso)

    # ensayo: no pide confirmación y no guarda entregas en la plataforma
    t = _esperar_job(c, c.post("/api/sap/crear_entregas",
                               json={"pedido": "4400", "ensayo": True}).json()["id"])
    assert t["estado"] == "ok" and all(x["ensayo"] for x in llamadas)
    assert llamadas[0]["puesto"] == "PN01"                    # lo toma del análisis
    assert sum(llamadas[0]["materiales"].values()) > 0
    assert _estado(c)["entregas"] == []

    # de verdad: crear ya no pide confirmación (solo borrar la pide)
    llamadas.clear()
    t = _esperar_job(c, c.post("/api/sap/crear_entregas",
                               json={"pedido": "4400", "ensayo": False}).json()["id"])
    assert t["estado"] == "ok", str(t)[:400]
    ents = _estado(c)["entregas"]
    assert len(ents) == len(cub["camiones"])                  # una entrega por camión
    assert all(e["pedido"] == "4400" for e in ents)


def test_cada_entrega_conserva_su_cubicaje_aunque_se_vuelva_a_cubicar_o_se_edite(c, tmp_path, monkeypatch):
    """La entrega se queda con su camión: se ve y se baja su PDF aunque el pedido se recubique o la entrega cambie de cantidades."""
    import json
    from app.db import SessionLocal
    from app.integrations import sap_crear
    from app.models import Config
    cub = _preparar_cubicaje(c, tmp_path, monkeypatch)
    numero = 1000

    def falso(pedido, puesto, fecha, materiales, **kw):
        nonlocal numero
        numero += 1
        return sap_crear.Resultado(ok=True, entrega=f"87000{numero}", mensaje="ok", pasos=[]) if hasattr(sap_crear, "Resultado") \
            else type("R", (), {"ok": True, "entrega": f"87000{numero}", "mensaje": "ok", "pasos": [], "borradas": [], "ajustadas": [], "incidencias": []})()
    monkeypatch.setattr(sap_crear, "crear_entrega", falso)
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4400", "ensayo": False}).json()["id"])
    assert t["estado"] == "ok", t
    entregas = [e for e in c.get("/api/estado").json()["entregas"] if e["pedido"] == "4400"]
    assert entregas
    primera = entregas[0]["entrega"]
    d = c.get(f"/api/entregas/{primera}/cubicaje").json()
    assert d["camion"] == 1 and d["origen"] == "creada" and d["filas"] and d["carga"] and "visor_json" not in d
    # el pedido se vuelve a cubicar (el cubicaje del pedido cambia) y la entrega sigue con el suyo
    with SessionLocal() as s:
        clave = "cubicaje:4400"
        doc = json.loads(s.get(Config, clave).valor); doc["camiones"] = []; doc["filas"] = []
        s.get(Config, clave).valor = json.dumps(doc); s.commit()
    d2 = c.get(f"/api/entregas/{primera}/cubicaje?visor=1").json()
    assert d2["filas"] == d["filas"] and "visor_vivo" in d2
    # una entrega que no salió de un cubicaje no tiene camión
    c.put("/api/entregas/555", json={"entrega": "555", "pedido": "4400", "lineas": [{"sku": "900081624", "qty": 1}]})
    assert c.get("/api/entregas/555/cubicaje").status_code == 404
    # al borrar la entrega se va su cubicaje
    c.delete(f"/api/entregas/{primera}")
    with SessionLocal() as s:
        assert s.get(Config, f"cubentrega:{primera}") is None


def test_una_entrega_antigua_recupera_su_camion_desde_el_cubicaje_guardado(c, tmp_path, monkeypatch):
    """Las entregas anteriores a guardar su camión se reconstruyen por su contenido (también después de una nota de crédito)."""
    cub = _preparar_cubicaje(c, tmp_path, monkeypatch)
    lineas = {}
    for f in cub["filas"]:
        if f["camion"] == 1:
            lineas[f["sku"]] = lineas.get(f["sku"], 0) + int(f["unidades"])
    c.put("/api/entregas/777", json={"entrega": "777", "pedido": "4400", "lineas": [{"sku": k, "qty": v} for k, v in lineas.items()]})
    d = c.get("/api/entregas/777/cubicaje").json()
    assert d["camion"] == 1 and d["origen"] == "reconstruida" and d["filas"]
    # con una nota de crédito las unidades devueltas siguen contando para encontrar su camión
    c.put("/api/entregas/778", json={"entrega": "778", "pedido": "4400", "lineas": [{"sku": k, "qty": v} for k, v in lineas.items()]})
    sku = next(iter(lineas))
    c.post("/api/entregas/778/notas-credito", json={"numero": "NC9", "lineas": [{"sku": sku, "qty": 1}]})
    assert c.get("/api/entregas/778/cubicaje").json()["camion"] == 1


def _mover_cajas_en_el_visor(visor: str, n: int, a_otro_camion: bool) -> str:
    """Lo que haría el analista en el 3D: pasa n cajas del camión 1 a un camión 2 nuevo (o las quita)."""
    import json
    d = json.loads(visor)
    c1 = d["camiones"][0]
    movidas, c1["cajas"] = c1["cajas"][-n:], c1["cajas"][:-n]
    cods = {b["cod"] for b in movidas}
    if a_otro_camion:
        c2 = {**{k: v for k, v in c1.items() if k not in ("cajas", "items", "pallets")}, "idx": 2, "cajas": movidas, "pallets": [],
              "items": [{**it, "n": sum(1 for b in movidas if b["cod"] == it["cod"])} for it in c1["items"] if it["cod"] in cods]}
        for b in movidas:
            b["pal"] = 0
        d["camiones"].append(c2)
    for it in c1["items"]:
        it["n"] = sum(1 for b in c1["cajas"] if b["cod"] == it["cod"])
    return json.dumps(d, separators=(",", ":"))


def test_los_ajustes_a_mano_del_3d_rehacen_las_cargas_de_cada_camion(c, tmp_path, monkeypatch):
    """Pasar cajas a otro camión o quitarlas cambia lo que lleva cada camión (y por tanto las entregas), no solo el dibujo."""
    cub = _preparar_cubicaje(c, tmp_path, monkeypatch)
    total = cub["unidades"]
    assert len(cub["camiones"]) == 1 and total > 5
    d = c.post("/api/cubicaje/4400/ajustes", json={"visor": _mover_cajas_en_el_visor(cub["visor_json"], 5, True)})
    assert d.status_code == 200, d.text
    doc = d.json()
    assert [x["numero"] for x in doc["camiones"]] == [1, 2] and doc["unidades"] == total
    por_camion = {}
    for f in doc["filas"]:
        por_camion[f["camion"]] = por_camion.get(f["camion"], 0) + f["unidades"]
    assert por_camion == {1: total - 5, 2: 5}
    assert doc["ajustado"]["cajas_ahora"] == doc["ajustado"]["cajas_antes"] and "Ajustado a mano" in " ".join(doc["avisos"])
    assert sum(x["unidades"] for x in doc["carga_por_camion"]) == total and doc["visor_json"]
    # queda guardado: al volver a pedirlo es lo ajustado, no la sugerencia
    again = c.get("/api/cubicaje/4400").json()
    assert [x["numero"] for x in again["camiones"]] == [1, 2] and again["visor_json"] == doc["visor_json"]
    # las entregas salen de lo ajustado: un camión por cada uno
    from app.integrations import sap_crear
    pedidos = []
    monkeypatch.setattr(sap_crear, "crear_entrega", lambda pedido, puesto, fecha, materiales, **kw: pedidos.append(dict(materiales)) or
                        type("R", (), {"ok": True, "entrega": f"8800{len(pedidos)}", "mensaje": "ok", "pasos": [], "borradas": [], "ajustadas": [], "incidencias": []})())
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4400", "ensayo": False}).json()["id"])
    assert t["estado"] == "ok" and sorted(sum(m.values()) for m in pedidos) == [5, total - 5]
    # quitar cajas baja el total
    quitadas = c.post("/api/cubicaje/4400/ajustes", json={"visor": _mover_cajas_en_el_visor(again["visor_json"], 2, False)}).json()
    assert quitadas["unidades"] == total - 5 - 2 or quitadas["unidades"] <= total - 2
    # validaciones
    assert c.post("/api/cubicaje/4400/ajustes", json={"visor": "no es json"}).status_code == 422
    assert c.post("/api/cubicaje/4400/ajustes", json={"visor": "{\"camiones\":[]}"}).status_code == 422
    assert c.post("/api/cubicaje/9999/ajustes", json={"visor": cub["visor_json"]}).status_code == 404


def test_los_ajustes_a_mano_del_cubicador_libre_se_guardan_y_se_descartan_al_recalcular(c, tmp_path):
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    entrada = {"lineas": [{"sku": "900081624", "qty": 30}], "vista": "rampla"}
    d = c.post("/api/cubicaje-libre", json=entrada).json()
    assert d["unidades"] == 30 and "ajustado" not in d
    r = c.post("/api/cubicaje-libre/ajustes", json={"visor": _mover_cajas_en_el_visor(d["visor_json"], 4, True)})
    assert r.status_code == 200, r.text
    aj = r.json()
    assert [x["numero"] for x in aj["camiones"]] == [1, 2] and aj["unidades"] == 30 and aj["ajustado"]
    assert sum(x["unidades"] for x in aj["carga_por_camion"]) == 30
    # queda guardado, con el visor como lo dejó el analista
    g = c.get("/api/cubicaje-libre").json()
    assert g["ajustado"] and g["visor_json"] == aj["visor_json"]
    # volver a calcular descarta los ajustes
    d2 = c.post("/api/cubicaje-libre", json=entrada).json()
    assert "ajustado" not in d2 and len(d2["camiones"]) == 1
    # lo que no es un visor válido se rechaza
    assert c.post("/api/cubicaje-libre/ajustes", json={"visor": "x"}).status_code == 422


def test_crear_entregas_se_detiene_ante_un_error(c, tmp_path, monkeypatch):
    from app.integrations import sap_crear
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4401")
    monkeypatch.setattr(sap_crear, "crear_entrega",
                        lambda *a, **k: sap_crear.Resultado(ok=False, mensaje="Pedido bloqueado"))
    t = _esperar_job(c, c.post("/api/sap/crear_entregas",
                               json={"pedido": "4401", "ensayo": True}).json()["id"])
    assert t["estado"] == "error" and "bloqueado" in t["error"]
    assert _estado(c)["entregas"] == []
    assert c.post("/api/sap/crear_entregas", json={"pedido": "9999"}).status_code == 422


def test_crear_grupo_y_cita_por_grupo(c, monkeypatch):
    """El flujo es el del Excel: un grupo por camión y la cita se aplica al grupo."""
    from app.integrations import sap_crear
    c.put("/api/pedidos/4402", json={"pedido": "4402", "cliente": "PARIS",
                                     "lineas": [{"sku": "1", "qty": 5}]})
    for n in ("8705700001", "8705700002"):
        c.put(f"/api/entregas/{n}", json={"entrega": n, "pedido": "4402",
                                          "lineas": [{"sku": "1", "qty": 2}]})
    vistos = {}

    def falso_grupo(entregas, referencia="", ensayo=False, ses=None, cliente="", camion="1"):
        vistos.update({"entregas": list(entregas), "referencia": referencia, "ensayo": ensayo,
                       "cliente": cliente, "camion": camion})
        return sap_crear.Resultado(ok=True, ensayo=ensayo, grupo="" if ensayo else "1392270",
                                   mensaje="ok")

    monkeypatch.setattr(sap_crear, "crear_grupo", falso_grupo)
    t = _esperar_job(c, c.post("/api/sap/crear_grupo",
                               json={"entregas": ["8705700001", "8705700002"], "camion": "2",
                                     "cliente": "PARIS", "ensayo": True}).json()["id"])
    assert t["estado"] == "ok" and vistos["ensayo"] and vistos["camion"] == "2"
    assert all(e["grupo"] == "" for e in _estado(c)["entregas"])      # el ensayo no agrupa

    t = _esperar_job(c, c.post("/api/sap/crear_grupo",
                               json={"entregas": ["8705700001", "8705700002"], "ensayo": False,
                                     "camion": "2",
                                     "referencia": "CITA-123"}).json()["id"])
    assert t["estado"] == "ok" and vistos["referencia"] == "CITA-123"
    assert all(e["grupo"] == "1392270" for e in _estado(c)["entregas"])

    # la cita se aplica al grupo completo (VG02), no entrega por entrega
    monkeypatch.setattr(sap_crear, "actualizar_grupo",
                        lambda g, f="", h="", ref="", ensayo=False, ses=None:
                        sap_crear.Resultado(ok=True, ensayo=ensayo, grupo=g, mensaje="ok"))
    t = _esperar_job(c, c.post("/api/sap/fecha_grupo",
                               json={"grupo": "1392270", "fecha": "26.09.2026", "hora": "10:00:00",
                                     "ensayo": True}).json()["id"])
    assert t["estado"] == "ok"
    assert all(not e["cita"]["fecha"] for e in _estado(c)["entregas"])   # el ensayo no escribe

    t = _esperar_job(c, c.post("/api/sap/fecha_grupo",
                               json={"grupo": "1392270", "fecha": "26.09.2026", "hora": "10:00:00",
                                     "referencia": "CITA-123", "ensayo": False}).json()["id"])
    assert t["estado"] == "ok"
    ents = _estado(c)["entregas"]
    assert all(e["cita"]["fecha"] == "2026-09-26" and e["cita"]["hora"] == "10:00" and
               e["cita"]["numero"] == "CITA-123" for e in ents)
    assert c.post("/api/sap/fecha_grupo", json={"grupo": "1392270"}).status_code == 422


def test_referencia_del_grupo_como_el_excel():
    from app.integrations.sap_crear import referencia_grupo
    assert referencia_grupo("1", ["8705709527"], "PARIS") == "CAM1_8705709527_PARIS"
    # sin tope de caracteres: la referencia queda completa (el Excel la cortaba a 30)
    assert referencia_grupo("12", ["8705709527", "8705709528", "8705709529"], "SODIMAC") == \
        "CAM12_8705709527_8705709528_8705709529_SODIMAC"


def test_respaldo_automatico(c, tmp_path, monkeypatch):
    from app import respaldo
    monkeypatch.setattr(respaldo, "CARPETA", tmp_path / "respaldos")
    r = c.post("/api/respaldos").json()
    assert r["ok"] and r["archivo"].startswith("trazabilidad-") and r["tamano_kb"] >= 0
    assert c.get("/api/respaldos").json()["copias"][0]["archivo"] == r["archivo"]

    # repetir en el mismo día reemplaza, no acumula
    c.post("/api/respaldos")
    assert len(c.get("/api/respaldos").json()["copias"]) == 1

    # solo se conservan las últimas 15
    carpeta = tmp_path / "respaldos"
    for d in range(1, 25):
        (carpeta / f"trazabilidad-2026-01-{d:02d}.db").write_bytes(b"x")
    assert respaldo.limpiar() > 0
    assert len(respaldo.listar()) == 15


def test_usuario_queda_en_el_historial(c):
    c.put("/api/pedidos/4500", json={"pedido": "4500", "cliente": "PARIS",
                                     "lineas": [{"sku": "1", "qty": 5}]})
    c.put("/api/entregas/8705700010", json={"entrega": "8705700010", "pedido": "4500",
                                            "lineas": [{"sku": "1", "qty": 5}]},
          headers={"X-Usuario": "Vicente Soto"})
    e = _estado(c)["entregas"][0]
    assert any("Vicente Soto" in x["txt"] for x in e["log"])

    # sin nombre, el historial no inventa uno
    c.put("/api/entregas/8705700011", json={"entrega": "8705700011", "pedido": "4500",
                                            "lineas": [{"sku": "1", "qty": 2}]})
    otra = [x for x in _estado(c)["entregas"] if x["entrega"] == "8705700011"][0]
    assert not any("Vicente" in x["txt"] for x in otra["log"])


def test_sesion_sin_clave_no_molesta(c):
    r = c.get("/api/sesion").json()
    assert r["requiere_clave"] is False and r["abierta"] is True
    assert c.get("/api/estado").status_code == 200        # entra directo, como hasta ahora


def test_sesion_con_clave(monkeypatch):
    from fastapi.testclient import TestClient
    from app.config import settings
    from app.main import app
    object.__setattr__(settings, "clave_acceso", "secreta")
    cli = TestClient(app)
    try:
        assert cli.get("/api/estado").status_code == 401           # sin entrar, no pasa
        assert cli.post("/api/sesion", json={"clave": "mala", "usuario": "Vicente"}).status_code == 401
        assert cli.post("/api/sesion", json={"clave": "secreta", "usuario": ""}).status_code == 422
        r = cli.post("/api/sesion", json={"clave": "secreta", "usuario": "Vicente"})
        assert r.status_code == 200 and r.json()["usuario"] == "Vicente"
        assert cli.get("/api/estado").status_code == 200           # ya con sesión abierta
    finally:
        object.__setattr__(settings, "clave_acceso", "")


def test_plantilla_y_carga_masiva(c, tmp_path):
    from io import BytesIO
    from app.config import settings
    from openpyxl import Workbook, load_workbook
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))

    # la plantilla trae las columnas y una hoja de ayuda
    r = c.get("/api/cubicaje-libre/plantilla")
    assert r.status_code == 200 and "plantilla_cubicaje.xlsx" in r.headers["content-disposition"]
    wb = load_workbook(BytesIO(r.content))
    assert wb.sheetnames == ["Carga", "Cómo se usa"]
    assert [x.value for x in wb["Carga"][1]] == ["SKU", "Unidades", "Grupo (opcional)", "Sucursal (opcional)"]

    # armar un archivo como lo haría el usuario
    libro = Workbook(); ws = libro.active; ws.title = "Carga"
    ws.append(["SKU", "Unidades", "Camión fijo (opcional)", "Sucursal (opcional)"])
    ws.append(["0900081624", 30, 1, ""])          # con ceros a la izquierda y camión fijo
    ws.append(["900276671", "12,5", "", ""])      # con coma decimal
    ws.append(["999999", 5, "", ""])              # sin medidas
    ws.append(["900276671", 0, "", ""])           # cantidad en cero: se ignora
    ws.append([None, None, None, None])
    ruta = tmp_path / "carga.xlsx"; libro.save(ruta)

    with open(ruta, "rb") as fh:
        d = c.post("/api/cubicaje-libre/importar", files={"file": ("carga.xlsx", fh.read())}).json()
    # el producto sin medidas no se cubica (no se inventan medidas) pero tampoco se pierde: queda en la lista y se alerta
    assert d["importadas"] == 3 and d["sin_medidas_archivo"] == ["999999"]
    assert [(f["sku"], f["unidades"]) for f in d["faltantes"]] == [("999999", 5)] and d["desconocidos"] == ["999999"]
    skus = {l["sku"]: l for l in d["lineas"]}
    assert set(skus) == {"900081624", "900276671", "999999"}
    assert "camion" not in skus["900081624"]                   # columna de la plantilla antigua: se ignora
    assert skus["900276671"]["qty"] == 12.5
    assert d["unidades"] > 0 and d["camiones"]                 # ya viene cubicado

    # archivo sin nada cubicable
    vacio = Workbook(); vacio.active.append(["SKU", "Unidades"]); vacio.active.append(["999999", 3])
    ruta2 = tmp_path / "vacio.xlsx"; vacio.save(ruta2)
    with open(ruta2, "rb") as fh:
        r = c.post("/api/cubicaje-libre/importar", files={"file": ("vacio.xlsx", fh.read())})
    assert r.status_code == 200 and r.json()["unidades"] == 0          # nada que cubicar, pero se avisa qué falta
    assert [(f["sku"], f["unidades"]) for f in r.json()["faltantes"]] == [("999999", 3)]
    assert c.post("/api/cubicaje-libre/importar",
                  files={"file": ("x.txt", b"nada")}).status_code == 422


def test_vista_de_un_solo_pallet(c, tmp_path):
    """Las cajas quedan apoyadas sobre la tarima y dentro de la huella del pallet."""
    import json as _json
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"
    plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    c.put("/api/clientes/PARIS", json={"pallet": [120, 100, 150]})

    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "900081624", "qty": 12}],
                                            "modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER",
                                            "cliente": "PARIS", "vista": "pallet"}).json()
    assert d["pallet_visto"] == 1 and d["pallets_disponibles"]
    html = (Path(settings.visores_dir) / d["visor"].split("/")[-1]).read_text(encoding="utf-8")
    i = html.index('{"titulo"')
    prof, fin = 0, i
    for j, ch in enumerate(html[i:], start=i):
        prof += (ch == "{") - (ch == "}")
        if prof == 0:
            fin = j
            break
    D = _json.loads(html[i:fin + 1])
    cam = D["camiones"][0]
    pal = cam["pallets"][0]
    assert cam["tipo"].startswith("Pallet") and pal["tar"] > 0
    assert min(x["z"] for x in cam["cajas"]) >= pal["tar"] - 0.01     # apoyadas, no hundidas
    assert all(x["x"] >= -0.01 and x["x"] + x["dx"] <= pal["dl"] + 0.01 and
               x["y"] >= -0.01 and x["y"] + x["dy"] <= pal["dw"] + 0.01 for x in cam["cajas"])

    # se puede recorrer los pallets
    if len(d["pallets_disponibles"]) > 1:
        d2 = c.post("/api/cubicaje-libre", json={**d, "pallet_n": d["pallets_disponibles"][1]}).json()
        assert d2["pallet_visto"] == d["pallets_disponibles"][1]


def test_conexion_sql_desde_la_plataforma(c, monkeypatch):
    from app.integrations import bases
    # sin nada configurado no revela claves
    r = c.get("/api/conexion").json()
    assert r["tiene_clave"] is False

    c.put("/api/conexion", json={"url": "mssql+pyodbc://clws0156/161221_TS_ODS?driver=x",
                                 "usuario": "od_lectura", "clave": "secreta"})
    r = c.get("/api/conexion").json()
    assert r["usuario"] == "od_lectura" and r["tiene_clave"] is True
    assert "secreta" not in str(r)                     # la clave nunca vuelve a la web

    # guardar de nuevo con la clave vacía no la borra
    c.put("/api/conexion", json={"url": "mssql+pyodbc://clws0156/161221_TS_ODS?driver=x",
                                 "usuario": "od_lectura", "clave": ""})
    assert c.get("/api/conexion").json()["tiene_clave"] is True
    assert bases.url_bases().username == "od_lectura"
    assert bases.url_bases().password == "secreta"

    # sin usuario se entra con la cuenta de Windows y no queda clave guardada
    c.put("/api/conexion", json={"url": "mssql+pyodbc://clws0156/161221_TS_ODS?driver=x",
                                 "usuario": "", "clave": ""})
    assert c.get("/api/conexion").json()["tiene_clave"] is False
    assert bases.url_bases().username is None

    monkeypatch.setattr(bases, "motor_bases", lambda: (_ for _ in ()).throw(RuntimeError("login failed")))
    r = c.post("/api/conexion/probar").json()
    assert r["ok"] is False and "login failed" in r["mensaje"]
    bases.usar_conexion({})


def test_el_usuario_del_historial_no_se_mezcla_entre_peticiones():
    """Dos peticiones en paralelo deben quedar registradas cada una con su autor."""
    import threading
    from app import domain
    vistos, barrera = {}, threading.Barrier(2)

    def peticion(nombre):
        domain.usar_usuario(nombre)
        barrera.wait()                      # ambas peticiones "en vuelo" a la vez
        vistos[nombre] = domain.usuario_actual()

    hilos = [threading.Thread(target=peticion, args=(n,)) for n in ("Vicente", "Camila")]
    for h in hilos: h.start()
    for h in hilos: h.join()
    assert vistos == {"Vicente": "Vicente", "Camila": "Camila"}


def test_la_base_aguanta_dos_escrituras_a_la_vez(c):
    """Los análisis corren en hilos de fondo: una escritura simultánea debe esperar,
    no fallar con 'database is locked'."""
    import threading
    import time
    from sqlalchemy import text
    from app.db import engine

    arrancado, soltar = threading.Event(), threading.Event()

    def ocupar_la_base():
        with engine.connect() as cx:
            cx.execute(text("BEGIN IMMEDIATE"))
            cx.execute(text("INSERT OR REPLACE INTO config (clave, valor) VALUES ('t1','a')"))
            arrancado.set()
            soltar.wait(5)
            cx.rollback()

    h = threading.Thread(target=ocupar_la_base)
    h.start()
    arrancado.wait(5)
    threading.Timer(0.4, soltar.set).start()      # el otro hilo suelta a los 0,4 s
    inicio = time.monotonic()
    with engine.begin() as cx:                    # debe esperar y terminar bien
        cx.execute(text("INSERT OR REPLACE INTO config (clave, valor) VALUES ('t2','b')"))
    assert time.monotonic() - inicio >= 0.3, "no llegó a esperar: la prueba no probó nada"
    h.join()


def test_la_pagina_versiona_sus_archivos_para_no_mezclar_cache_vieja(c):
    html = c.get("/").text
    import re
    refs = re.findall(r'(?:src|href)="(/(?:js|css|vendor)/[^"]+)"', html)
    assert refs and all("?v=" in r for r in refs)
    r = c.get("/js/base.js")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_medidas_de_los_camiones_se_editan_y_llegan_al_cubicaje(c, tmp_path):
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    carga = {"lineas": [{"sku": "900081624", "qty": 30}], "vista": "rampla"}
    d = c.post("/api/cubicaje-libre", json=carga).json()
    assert (d["camiones"][0]["L"], d["camiones"][0]["w"], d["camiones"][0]["h"]) == (1540.0, 245.0, 235.0)

    nuevas = {"rampla": {"largo": 1500, "ancho": 240, "alto": 240}, "camion50": {"largo": 600, "ancho": 240, "alto": 225}}
    r = c.put("/api/ajustes-cubicaje", json={"camiones": nuevas})
    assert r.status_code == 200 and r.json()["camiones"]["rampla"]["alto"] == 240
    d = c.post("/api/cubicaje-libre", json=carga).json()
    assert (d["camiones"][0]["L"], d["camiones"][0]["w"], d["camiones"][0]["h"]) == (1500.0, 240.0, 240.0)
    d50 = c.post("/api/cubicaje-libre", json={**carga, "vista": "camion50"}).json()
    assert d50["camiones"][0]["h"] == 225.0

    # cambiar otro ajuste no pisa las medidas
    c.put("/api/ajustes-cubicaje", json={"celda_cm": 2})
    assert c.get("/api/ajustes-cubicaje").json()["camiones"]["rampla"]["alto"] == 240
    # valores fuera de rango o vacíos se rechazan, con el motivo en mm
    mal = c.put("/api/ajustes-cubicaje", json={"camiones": {**nuevas, "rampla": {"largo": 1500, "ancho": 240, "alto": 0}}})
    assert mal.status_code == 422 and "alto de la Rampla 53" in mal.json()["detail"] and "mm" in mal.json()["detail"]
    assert c.put("/api/ajustes-cubicaje", json={"camiones": {"rampla": {"largo": 1500}}}).status_code == 422
    # volver a lo de fábrica
    c.put("/api/ajustes-cubicaje", json={"camiones": {"rampla": {"largo": 1540, "ancho": 245, "alto": 235},
                                                      "camion50": {"largo": 620, "ancho": 244, "alto": 230}}, "celda_cm": 1})


def test_el_cubicaje_sda_asigna_vehiculos_con_las_medidas_editadas():
    from app.cubicaje import sda
    original = (sda.RAMPLA, sda.CAMION50)
    try:
        sda.usar_camiones(("Rampla", 1500, 240, 240), ("Camion 50", 600, 240, 225))
        v = sda.asignar_vehiculos(31)
        assert (v[0].L, v[0].w, v[0].h) == (1500, 240, 240) and v[1].h == 225
    finally:
        sda.usar_camiones(*original)


def test_plantilla_de_carga_trae_grupos_y_el_importador_los_lee(c, tmp_path):
    from io import BytesIO
    from openpyxl import load_workbook
    _cargar_medidas_basicas(c, tmp_path)
    r = c.get("/api/cubicaje-libre/plantilla")
    assert r.status_code == 200
    wb = load_workbook(BytesIO(r.content))
    ws = wb["Carga"]
    assert [x.value for x in ws[1]] == ["SKU", "Unidades", "Grupo (opcional)", "Sucursal (opcional)"]
    assert len({ws.cell(row=i, column=3).value for i in range(2, ws.max_row + 1)}) >= 2       # el ejemplo ya muestra grupos
    assert "Cómo se usa" in wb.sheetnames
    # lo que trae la plantilla se importa y las tandas llegan como grupos; «Grupo 2» / «G1» también se entienden
    ws["C2"], ws["C3"], ws["C4"] = "Grupo 1", "G1", 2
    buf = BytesIO(); wb.save(buf)
    d = c.post("/api/cubicaje-libre/importar", files={"file": ("p.xlsx", buf.getvalue(), "application/vnd.ms-excel")},
               data={"reemplazar": "si"}).json()
    assert sorted({g["grupo"] for g in d["grupos"]}) == [1, 2] or {g["grupo"] for g in d["grupos"]} >= {1, 2}


def test_cubicaje_conjunto_acepta_clientes_distintos(c, tmp_path, monkeypatch):
    """Los clientes regionales se juntan: pedidos de clientes distintos se cubican juntos con las reglas de uno."""
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4410", cliente="PARIS")
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4411", cliente="RIPLEY")
    r = c.post("/api/cubicaje-conjunto", json={"pedidos": ["4410", "4411"]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["conjunto"]["clientes"] == {"4410": "PARIS", "4411": "RIPLEY"}
    assert d["conjunto"]["distintos"] == ["PARIS", "RIPLEY"] and d["cliente"] == "PARIS"
    assert any("reglas distintas" in a for a in d["avisos"])
    r2 = c.post("/api/cubicaje-conjunto", json={"pedidos": ["4410", "4411"], "cliente": "RIPLEY"})
    assert r2.status_code == 200 and r2.json()["cliente"] == "RIPLEY"
    assert r2.json()["conjunto"]["reglas_de"] == "RIPLEY"


def test_cubicaje_conjunto_entregas_por_camion_y_pedido_y_camion_compartido(c, tmp_path, monkeypatch):
    """Multipedido como el Excel: los pedidos se cubican juntos, cada camión lleva cargas de varios pedidos, se crea una
    entrega por (camión, pedido) y las entregas de un mismo camión quedan vinculadas para agruparse."""
    from app.integrations import sap_crear
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4400")
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4401")

    assert c.post("/api/cubicaje-conjunto", json={"pedidos": ["4400"]}).status_code == 422          # con uno solo no es conjunto
    assert c.post("/api/cubicaje-conjunto", json={"pedidos": ["4400", "9999"]}).status_code == 422   # uno sin análisis
    r = c.post("/api/cubicaje-conjunto", json={"pedidos": ["4400", "4401"]})
    assert r.status_code == 200, r.text
    d = r.json()
    cid = d["conjunto"]["id"]
    assert d["conjunto"]["pedidos"] == ["4400", "4401"] and cid.startswith("J")
    assert {f["pedido"] for f in d["filas"]} == {"4400", "4401"}
    assert set(d["por_pedido"]) == {"4400", "4401"} and d["por_pedido"]["4400"]["unidades"] == 50
    assert d["unidades"] == 100
    cams_comunes = set(d["por_pedido"]["4400"]["camiones"]) & set(d["por_pedido"]["4401"]["camiones"])
    assert cams_comunes                                          # al menos un camión lleva carga de los dos pedidos
    llamadas = []

    def falso(pedido, puesto, fecha, materiales, fecha_cita="", hora_cita="", ensayo=False, ses=None):
        llamadas.append((pedido, dict(materiales)))
        r = sap_crear.Resultado(ok=True, ensayo=ensayo)
        r.entrega = "" if ensayo else f"87060{len(llamadas):05d}"
        r.mensaje = "ok"
        return r
    monkeypatch.setattr(sap_crear, "crear_entrega", falso)
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedidos": ["4400", "4401"], "ensayo": False}).json()["id"])
    assert t["estado"] == "ok", str(t)[:300]
    assert {x["pedido"] for x in t["datos"]["resultados"]} == {"4400", "4401"}
    hechas = [e for e in _estado(c)["entregas"] if e["entrega"].startswith("87060")]
    assert {e["pedido"] for e in hechas} == {"4400", "4401"}
    assert all(e["camion_ref"].startswith(cid + "-") for e in hechas)
    for cam in cams_comunes:                                     # un camión compartido = entregas de los dos pedidos con la misma referencia
        mismas = [e for e in hechas if e["camion_ref"] == f"{cid}-{cam}"]
        assert {e["pedido"] for e in mismas} == {"4400", "4401"}
    # cada pedido solo crea lo suyo: nada de mezclar cantidades de otro pedido
    assert sum(sum(m.values()) for p, m in llamadas if p == "4400") == 50
    assert sum(sum(m.values()) for p, m in llamadas if p == "4401") == 50


def test_conjunto_con_categorias_comparte_camion_y_separa_entregas_y_grupos(c, tmp_path, monkeypatch):
    """Pedidos de distinta categoría viajan en el mismo camión, pero sus entregas llevan su categoría (para agruparse por
    separado) y la cita confirmada del camión llega a cada grupo con su propia referencia, completa."""
    from app.integrations import sap_crear
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4420")
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4421")
    d = c.post("/api/cubicaje-conjunto", json={"pedidos": ["4420", "4421"]}).json()
    cid = d["conjunto"]["id"]
    assert d["categorias"] == {}                                      # sin elegir, todos van en la categoría A
    assert c.put(f"/api/cubicaje-conjunto/{cid}/categorias", json={"categorias": {"4421": "Z"}}).status_code == 422
    assert c.put(f"/api/cubicaje-conjunto/{cid}/categorias", json={"categorias": {"4421": "H"}}).status_code == 200      # hay letras para 8 grupos
    assert c.put(f"/api/cubicaje-conjunto/{cid}/categorias", json={"categorias": {"9999": "B"}}).status_code == 422
    assert c.put("/api/cubicaje-conjunto/JNOEXISTE/categorias", json={"categorias": {}}).status_code == 404
    r = c.put(f"/api/cubicaje-conjunto/{cid}/categorias", json={"categorias": {"4421": "b"}})
    assert r.status_code == 200 and r.json()["categorias"] == {"4421": "B"}
    # volver a cubicar no pierde la categoría elegida
    assert c.post("/api/cubicaje-conjunto", json={"pedidos": ["4420", "4421"]}).json()["categorias"] == {"4421": "B"}

    creadas = []

    def falso(pedido, puesto, fecha, materiales, fecha_cita="", hora_cita="", ensayo=False, ses=None):
        creadas.append(pedido)
        r = sap_crear.Resultado(ok=True, ensayo=ensayo)
        r.entrega, r.mensaje = f"87070{len(creadas):05d}", "ok"
        return r
    monkeypatch.setattr(sap_crear, "crear_entrega", falso)
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedidos": ["4420", "4421"], "ensayo": False}).json()["id"])
    assert t["estado"] == "ok", str(t)[:300]
    ents = [e for e in _estado(c)["entregas"] if e["entrega"].startswith("87070")]
    assert {e["pedido"]: e["categoria"] for e in ents} == {"4420": "A", "4421": "B"}
    # con entregas creadas la categoría ya no se mueve: quedarían en el grupo equivocado
    r = c.put(f"/api/cubicaje-conjunto/{cid}/categorias", json={"categorias": {"4421": "A"}})
    assert r.status_code == 409

    # cada categoría tiene su grupo de SAP (uno por pedido aquí); el camión es el mismo
    por_pedido = {e["pedido"]: e for e in ents if e["camion_ref"].endswith("-1")}
    for n, g in (("4420", "7001"), ("4421", "7002")):
        e = por_pedido[n]
        e["grupo"] = g
        assert c.put(f"/api/entregas/{e['entrega']}", json=e).status_code in (200, 201)
    assert len({e["camion_ref"] for e in por_pedido.values()}) == 1

    # cita confirmada del camión: fecha y hora para los dos grupos y una referencia COMPLETA para cada uno
    vistos = []
    monkeypatch.setattr(sap_crear, "actualizar_grupo",
                        lambda g, f="", h="", ref="", ensayo=False, ses=None:
                        (vistos.append((g, f, h, ref, ensayo)), sap_crear.Resultado(ok=True, ensayo=ensayo, grupo=g, mensaje="ok"))[1])
    monkeypatch.setattr(sap_crear, "actualizar_fecha",
                        lambda n, f, h="", ensayo=False, ses=None:
                        (vistos.append((n, f, h, "", ensayo)), sap_crear.Resultado(ok=True, ensayo=ensayo, mensaje="ok"))[1])
    larga = "CAM1_" + "8707000001_" * 6 + "SODIMAC_CITA_55120"                                   # bastante más de 30 caracteres
    cuerpo = {"fecha": "30.10.2026", "hora": "09:30:00", "grupos": [{"grupo": "7001", "referencia": larga},
                                                                      {"grupo": "7002", "referencia": "CITA-55121"}]}
    assert c.post("/api/sap/cita_camion", json={**cuerpo, "hora": ""}).status_code == 422       # sin hora no hay cita
    assert c.post("/api/sap/cita_camion", json={"fecha": "30.10.2026", "hora": "09:30:00"}).status_code == 422
    t = _esperar_job(c, c.post("/api/sap/cita_camion", json={**cuerpo, "ensayo": True}).json()["id"])
    assert t["estado"] == "ok" and [v[0] for v in vistos] == ["7001", "7002"] and all(v[4] for v in vistos)
    assert all(not e["cita"]["fecha"] for e in _estado(c)["entregas"] if e["entrega"].startswith("87070"))   # el ensayo no escribe
    vistos.clear()
    t = _esperar_job(c, c.post("/api/sap/cita_camion", json=cuerpo).json()["id"])
    assert t["estado"] == "ok", str(t)[:300]
    assert vistos[0][:4] == ("7001", "30.10.2026", "09:30:00", larga)                             # referencia sin recorte
    hechas = {e["grupo"]: e for e in _estado(c)["entregas"] if e["grupo"] in ("7001", "7002")}
    assert hechas["7001"]["cita"] == {"numero": larga, "fecha": "2026-10-30", "hora": "09:30"}
    assert hechas["7002"]["cita"]["numero"] == "CITA-55121" and hechas["7002"]["cita"]["fecha"] == "2026-10-30"
    assert all(e["pasos"]["sap"]["ok"] for e in hechas.values())                                  # «Fecha en SAP» queda hecho

    # una entrega que todavía no tiene grupo recibe la fecha y la hora en la propia entrega (VL02N)
    vistos.clear()
    suelta = c.put("/api/entregas/8707099999", json={"entrega": "8707099999", "pedido": "4420",
                                                     "lineas": [{"sku": "1", "qty": 1}]}).json()
    t = _esperar_job(c, c.post("/api/sap/cita_camion", json={"fecha": "31.10.2026", "hora": "10:00:00",
                                                              "entregas": ["8707099999"]}).json()["id"])
    assert t["estado"] == "ok" and vistos == [("8707099999", "31.10.2026", "10:00:00", "", False)]
    nueva = next(e for e in _estado(c)["entregas"] if e["entrega"] == "8707099999")
    assert nueva["cita"]["fecha"] == "2026-10-31" and nueva["pasos"]["sap"]["ok"]


def test_juntar_pedidos_con_entregas_ya_creadas_pide_volver_a_analizar(c, tmp_path, monkeypatch):
    """Juntar los conchos de pedidos ya despachados: si el análisis de un pedido ya se usó (sus entregas existen), juntarlo tal
    cual duplicaría lo despachado. Hay que volver a analizarlo (queda solo lo que falta) y recién ahí se puede juntar."""
    from app.integrations import sap_crear
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4430")
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4431")
    c.post("/api/cubicaje/4430", json={})

    def falso(pedido, puesto, fecha, materiales, fecha_cita="", hora_cita="", ensayo=False, ses=None):
        r = sap_crear.Resultado(ok=True, ensayo=ensayo)
        r.entrega, r.mensaje = "87080" + pedido[-3:] + "1", "ok"
        return r
    monkeypatch.setattr(sap_crear, "crear_entrega", falso)
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4430", "ensayo": False}).json()["id"])
    assert t["estado"] == "ok", str(t)[:200]
    r = c.post("/api/cubicaje-conjunto", json={"pedidos": ["4430", "4431"]})
    assert r.status_code == 422 and "4430" in r.json()["detail"] and "Vuelve a analizarlo" in r.json()["detail"]
    assert "4431" not in r.json()["detail"]                         # el otro no tiene entregas: no es problema


def test_notas_de_grupo_se_guardan_y_acompanan_al_camion_cuando_se_crea_el_grupo(c, monkeypatch):
    """Una nota corta por grupo: queda con quién y cuándo, viaja en /estado y, al crearse el grupo en SAP, pasa de la clave del
    camión (E<entrega>) a la del grupo (G<n°>); si el grupo se borra, vuelve al camión."""
    from app.integrations import sap_crear
    c.put("/api/pedidos/4460", json={"pedido": "4460", "cliente": "PARIS", "lineas": [{"sku": "1", "qty": 5}]})
    c.put("/api/entregas/8706000001", json={"entrega": "8706000001", "pedido": "4460", "lineas": [{"sku": "1", "qty": 5}]})
    v0 = _estado(c)["version"]
    assert c.post("/api/notas", json={"clave": "E8706000001", "texto": "   "}).status_code == 422
    assert c.post("/api/notas", json={"clave": "", "texto": "hola"}).status_code == 422
    assert c.post("/api/notas", json={"clave": "E8706000001", "texto": "x" * 301}).status_code == 422
    r = c.post("/api/notas", json={"clave": "E8706000001", "texto": "  Cliente sin   andén hasta el lunes "})
    assert r.status_code == 201 and r.json()["texto"] == "Cliente sin andén hasta el lunes"
    nid = r.json()["id"]
    est = _estado(c)
    assert est["version"] != v0 and [n["texto"] for n in est["notas"]] == ["Cliente sin andén hasta el lunes"]

    monkeypatch.setattr(sap_crear, "crear_grupo", lambda entregas, referencia="", ensayo=False, ses=None, cliente="", camion="1":
                        sap_crear.Resultado(ok=True, ensayo=ensayo, grupo="1392999", mensaje="ok"))
    t = _esperar_job(c, c.post("/api/sap/crear_grupo", json={"entregas": ["8706000001"], "ensayo": False}).json()["id"])
    assert t["estado"] == "ok"
    assert [n["clave"] for n in _estado(c)["notas"]] == ["G1392999"]                 # la nota siguió al grupo

    monkeypatch.setattr("app.integrations.sap.borrar_grupo", lambda g: (True, "ok"))
    t = _esperar_job(c, c.post("/api/sap/borrar_grupo", json={"grupo": "1392999", "confirmar": "1392999"}).json()["id"])
    assert t["estado"] == "ok" and [n["clave"] for n in _estado(c)["notas"]] == ["E8706000001"]

    assert c.delete(f"/api/notas/{nid}").status_code == 204
    assert c.delete(f"/api/notas/{nid}").status_code == 404 and _estado(c)["notas"] == []


def test_el_marcador_mix_viaja_al_cubicaje_y_se_conserva_al_recubicar(c, tmp_path, monkeypatch):
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4470")
    assert c.post("/api/cubicaje/4470", json={"modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER"}).json()["mezclar_pallets"] is False
    d = c.post("/api/cubicaje/4470", json={"modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER", "mix": True}).json()
    assert d["mezclar_pallets"] is True
    # el cubicaje libre también lo recibe
    r = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1", "qty": 3}], "modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER", "mix": True})
    assert r.status_code == 200 and r.json()["mezclar_pallets"] is True


def test_el_marcador_por_producto_viaja_al_cubicaje_mda(c, tmp_path, monkeypatch):
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4471")
    assert c.post("/api/cubicaje/4471", json={"modo": "MDA"}).json()["mda_por_producto"] is False
    assert c.post("/api/cubicaje/4471", json={"modo": "MDA", "por_producto": True}).json()["mda_por_producto"] is True
    r = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1", "qty": 3}], "modo": "MDA", "por_producto": True})
    assert r.status_code == 200 and r.json()["mda_por_producto"] is True


def _excel_kits(tmp_path, filas, nombre="kits.xlsx"):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Kit código SAP", "Descripción del kit", "Componente código SAP", "Cantidad por kit"])
    for f in filas:
        ws.append(f)
    ruta = tmp_path / nombre
    wb.save(ruta)
    return ruta.read_bytes()


def test_kits_se_cargan_desde_excel_se_reemplazan_y_se_borran(c, tmp_path):
    datos = _excel_kits(tmp_path, [["KIT-1", "Kit cocina", "900081624", 1], ["KIT-1", "", "900276671", 2],
                                   ["KIT-2", "Otro", "900081624", 1], ["KIT-2", "", "", 1], ["KIT-3", "x", "900081624", 0]])
    r = c.post("/api/kits/importar", files={"file": ("kits.xlsx", datos)})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["nuevos"] == 2 and d["ignoradas"] == 2 and len(d["problemas"]) == 2
    kit1 = next(k for k in d["filas"] if k["sku"] == "KIT-1")
    assert kit1["descripcion"] == "Kit cocina" and kit1["componentes"] == [
        {"sku": "900081624", "cantidad": 1}, {"sku": "900276671", "cantidad": 2}]
    # cargar de nuevo: lo igual no cambia, lo distinto se reemplaza
    r2 = c.post("/api/kits/importar", files={"file": ("kits.xlsx", _excel_kits(tmp_path, [
        ["KIT-1", "Kit cocina", "900081624", 1], ["KIT-1", "", "900276671", 2],
        ["KIT-2", "Otro", "900276671", 3]], "k2.xlsx"))}).json()
    assert r2["sin_cambios"] == 1 and r2["actualizados"] == 1 and r2["nuevos"] == 0
    assert c.get("/api/kits?buscar=KIT-2").json()["filas"][0]["componentes"] == [{"sku": "900276671", "cantidad": 3}]
    assert c.post("/api/kits/importar", files={"file": ("kits.txt", b"x")}).status_code == 422
    assert c.delete("/api/kits/KIT-2").status_code == 200 and c.delete("/api/kits/KIT-2").status_code == 404
    assert c.get("/api/kits").json()["total"] == 1 + 6                   # KIT-1 y los seis de fábrica
    pl = c.get("/api/kits/plantilla")
    assert pl.status_code == 200 and pl.content[:2] == b"PK"
    # la plantilla se puede cargar tal cual
    assert c.post("/api/kits/importar", files={"file": ("p.xlsx", pl.content)}).json()["nuevos"] == 2


def test_los_tres_kits_principales_vienen_de_fabrica_y_no_se_vuelven_a_poner(c):
    d = c.get("/api/kits").json()
    por_sku = {k["sku"]: k for k in d["filas"]}
    assert set(por_sku) == {"240099562", "240099561", "240099564", "240093663", "240093660", "240093664"} and d["total"] == 6
    k = por_sku["240099562"]
    assert k["descripcion"] == "KIT EMPOTRABLE OM6TX-KM4TX-DM6SS"
    assert [(x["sku"], x["cantidad"]) for x in k["componentes"]] == [("900276733", 1), ("900276748", 1), ("946522186", 1)]
    assert [x["sku"] for x in por_sku["240099564"]["componentes"]] == ["900276730", "900276747", "946522186"]
    # aire acondicionado: cada kit es la unidad interior + la exterior
    assert {k: [x["sku"] for x in por_sku[k]["componentes"]] for k in ("240093663", "240093660", "240093664")} == {
        "240093663": ["240089951", "240089952"], "240093660": ["240089953", "240089945"], "240093664": ["240089946", "240089947"]}
    # el que se borra no vuelve a aparecer; los cambios que alguien haga se respetan
    assert c.delete("/api/kits/240099561").status_code == 200
    assert {k["sku"] for k in c.get("/api/kits").json()["filas"]} == {"240099562", "240099564", "240093663", "240093660", "240093664"}
    from app.db import SessionLocal
    from app.integrations import kits
    with SessionLocal() as s:
        assert kits.asegurar_semilla(s) == 0 and set(kits.definiciones(s)) == {"240099562", "240099564", "240093663", "240093660", "240093664"}


def test_una_instalacion_con_la_lista_antigua_recibe_solo_los_kits_nuevos(c):
    """La versión 2 de la lista agrega los de aire acondicionado, sin devolver el que alguien borró de la versión 1."""
    from app.db import SessionLocal
    from app.integrations import kits
    from app.models import Config, Kit
    with SessionLocal() as s:
        kits.asegurar_semilla(s)                                 # instalación nueva: queda la lista de fábrica...
        for k in s.query(Kit).filter(Kit.sku.in_(["240093663", "240093660", "240093664", "240099561"])).all():
            s.delete(k)                                          # ...y esto la deja como una instalación antigua que borró un kit
        s.get(Config, "semilla_kits").valor = '{"version": 1}'
        s.flush()
        assert kits.asegurar_semilla(s) == 3
        assert set(kits.definiciones(s)) == {"240099562", "240099564", "240093663", "240093660", "240093664"}
        s.rollback()


def _medidas_kits_cocina(c, tmp_path):
    from app.config import settings
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    filas = [["900276730", "900276730 HORNO OM6TB", 1, 60, 60, 60, 30, "Y", "N", "N", 500, 40],
             ["900276746", "900276746 ENCIMERA KM4GX", 1, 60, 50, 12, 10, "Y", "N", "N", 500, 40],
             ["946522186", "946522186 CAMPANA DM6SS", 1, 90, 50, 30, 12, "Y", "N", "N", 500, 40],
             ["240089951", "EAIS09G5MABXW INTERIOR", 1, 85, 30, 30, 11, "Y", "N", "N", 500, 40],
             ["240089952", "EAIE09G5MABXW EXTERIOR", 1, 80, 55, 40, 28, "Y", "N", "N", 500, 40]]
    with open(_archivo_medidas(tmp_path, filas), "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})


def test_el_buscador_del_cubicador_encuentra_los_kits_con_sus_componentes(c, tmp_path):
    _medidas_kits_cocina(c, tmp_path)
    for q in ("240099561", "OM6TB-KM4GX"):                     # por SKU y por descripción
        s = c.get("/api/medidas/sugerir", params={"q": q}).json()["sugerencias"]
        k = next(x for x in s if x["sku"] == "240099561")
        assert k["kit"] and [x["sku"] for x in k["componentes"]] == ["900276730", "900276746", "946522186"]
        assert k["componentes"][0]["medidas"] == "60 × 60 × 60 cm" and k["sin_medidas"] == [] and k["medidas"] == "Kit de 3 cajas"
    # sin la medida de un componente se avisa cuál falta
    s = c.get("/api/medidas/sugerir", params={"q": "240099562"}).json()["sugerencias"]
    assert s[0]["sku"] == "240099562" and set(s[0]["sin_medidas"]) == {"900276733", "900276748"}
    assert not any(x.get("kit") for x in c.get("/api/medidas/sugerir", params={"q": "HORNO"}).json()["sugerencias"])


def test_se_cubica_a_mano_un_kit_con_las_medidas_de_cada_caja(c, tmp_path):
    _medidas_kits_cocina(c, tmp_path)
    r = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "240099561", "qty": 10}, {"sku": "240093663", "qty": 4}], "vista": "rampla"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["desconocidos"] == [] and d["faltantes"] == []
    det = d["detalle_lineas"]
    k = det["240099561"]
    assert k["kit"] and [x["sku"] for x in k["componentes"]] == ["900276730", "900276746", "946522186"]
    assert len({x["letra"] for x in k["componentes"]} | {x["letra"] for x in det["240093663"]["componentes"]}) == 5      # cada caja, su propia letra
    assert all(x["color"] and x["medidas"] for x in k["componentes"])
    # lo que se carga son las cajas de cada componente, no una caja «kit»
    filas = {}
    for f in d["filas"]:
        filas[f["sku"]] = filas.get(f["sku"], 0) + f["unidades"]
    assert filas == {"900276730": 10, "900276746": 10, "946522186": 10, "240089951": 4, "240089952": 4}
    # un kit con un componente sin medidas avisa cuál falta
    d2 = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "240099562", "qty": 2}], "vista": "rampla"}).json()
    assert set(d2["desconocidos"]) == {"900276733", "900276748"} and d2["detalle_lineas"]["240099562"]["kit"]


def test_se_cubica_a_mano_un_kit_en_vev(c, tmp_path):
    _medidas_kits_cocina(c, tmp_path)
    d = c.post("/api/cubicaje-vev", json={"lineas": [{"sku": "240099561", "qty": 6, "grupo": "100"}, {"sku": "900276730", "qty": 2, "grupo": "100"}],
                                          "vista": "rampla"})
    assert d.status_code == 200, d.text
    d = d.json()
    assert d["desconocidos"] == [] and d["detalle_lineas"]["240099561"]["kit"]
    assert sum(f["unidades"] for f in d["filas"]) == 6 * 3 + 2


def test_cubicaje_de_un_pedido_con_el_vehiculo_elegido(c, monkeypatch, tmp_path):
    from app.integrations import base_medidas, bases, sap
    from app.config import settings
    # análisis previo (la carga del cubicaje sale de ahí)
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[
        sap.Posicion("900081624", 30, 30), sap.Posicion("900276671", 20, 20)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"900081624": {"plan": 500, "vendido": 0},
                                                      "900276671": {"plan": 500, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    medidas = {"900081624": {"desc": "900081624 MDWMT16W", "max_camion": 90},
               "900276671": {"desc": "900276671 COCINA FM5SSC", "max_camion": 80}}
    monkeypatch.setattr(base_medidas, "medidas", lambda: medidas)
    monkeypatch.setattr(base_medidas, "filas", lambda: [
        ["900081624", "900081624 MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4],
        ["900276671", "900276671 COCINA FM5SSC", 1, 62, 66, 90, 40, "Y", "N", "N", 80, 3]])
    import time
    r = c.post("/api/analisis/4001", json={"puesto": "PN01", "cliente": "PARIS"})
    tid = r.json()["id"]
    for _ in range(100):
        t = c.get(f"/api/acciones/trabajos/{tid}").json()
        if t["estado"] != "en_curso":
            break
        time.sleep(0.05)
    assert t["estado"] == "ok", t

    plantilla = tmp_path / "Plantilla_Visor.html"
    plantilla.write_text("<html>VISOR __CUBICAJE_JSON__</html>", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))

    tipos = lambda d: {x["tipo"] for x in d["camiones"]}
    recomendado = c.post("/api/cubicaje/4001", json={}).json()
    assert recomendado["vehiculo"] == "" and recomendado["unidades"] == 50
    rampla = c.post("/api/cubicaje/4001", json={"vehiculo": "rampla"}).json()
    assert rampla["vehiculo"] == "rampla" and tipos(rampla) == {"Rampla 53"} and rampla["unidades"] == 50
    camion = c.post("/api/cubicaje/4001", json={"vehiculo": "camion50"}).json()
    assert camion["vehiculo"] == "camion50" and tipos(camion) == {"Camion 50"} and camion["unidades"] == 50
    assert c.get("/api/cubicaje/4001").json()["vehiculo"] == "camion50"            # lo elegido queda guardado con el cubicaje
    assert c.post("/api/cubicaje/4001", json={"vehiculo": "otro"}).json()["vehiculo"] == ""


def _productos_por_pallet_api(d):
    out = {}
    for f in d["filas04"]:
        if f["pallet"] > 0:
            out.setdefault(f["pallet"], set()).add(f["sku"])
    return out


def test_falabella_y_easy_en_sda_stock_cubican_un_producto_por_pallet(c, tmp_path, monkeypatch):
    """Restricción por cliente: sin mezclas en SDA Stock, tanto en el cubicador manual como en el pedido analizado."""
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    with open(_archivo_medidas(tmp_path, [["1001", "1001 CAJA CHICA", 1, 30, 30, 30, 5, "Y", "N", "N", 500, 40],
                                          ["1002", "1002 CAJA LARGA", 1, 40, 20, 20, 5, "Y", "N", "N", 500, 40]]), "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})
    lineas = [{"sku": "1001", "qty": 5}, {"sku": "1002", "qty": 5}]
    cuerpo = {"lineas": lineas, "modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER"}

    # el cliente trae la regla de fábrica; los demás no
    clis = {x["nombre"]: x for x in c.get("/api/clientes").json()["filas"]}
    assert clis["FALABELLA"]["pallet_por_producto"] and clis["EASY"]["pallet_por_producto"]
    assert not clis["PARIS"]["pallet_por_producto"]

    # el marcador Mix pide mezclar; PARIS mezcla con él (control) y sin él deja pallets de un solo producto
    libre_paris = c.post("/api/cubicaje-libre", json={**cuerpo, "cliente": "PARIS", "mix": True}).json()
    assert any(len(s) > 1 for s in _productos_por_pallet_api(libre_paris).values())
    for cli in ("FALABELLA", "EASY"):
        d = c.post("/api/cubicaje-libre", json={**cuerpo, "cliente": cli, "mix": True}).json()   # la regla manda sobre Mix
        prod = _productos_por_pallet_api(d)
        assert prod and all(len(s) == 1 for s in prod.values()), cli
        assert d["unidades"] == 10

    # cubicaje de un pedido analizado
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4600", cliente="FALABELLA")
    d = c.post("/api/cubicaje/4600", json={"modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER"}).json()
    assert d["modo"] == "SDA STOCK" and all(len(s) == 1 for s in _productos_por_pallet_api(d).values())

    # se puede apagar desde Configuración
    r = c.put("/api/clientes/FALABELLA", json={"pallet_por_producto": False})
    assert r.json()["pallet_por_producto"] is False
    d = c.post("/api/cubicaje-libre", json={**cuerpo, "cliente": "FALABELLA", "mix": True}).json()
    assert any(len(s) > 1 for s in _productos_por_pallet_api(d).values())


def test_falabella_tiene_dos_flujos_tradis_y_otro_fala_con_pallets_distintos(c, tmp_path, monkeypatch):
    """Tradis: pallet 120x100x180. Otro Fala: pallet 130x130x180. En los dos: un producto por pallet (stock) y una sucursal (predistribuido), sin mezclas."""
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    with open(_archivo_medidas(tmp_path, [["1001", "1001 CAJA CHICA", 1, 30, 30, 30, 5, "Y", "N", "N", 500, 40],
                                          ["1002", "1002 CAJA LARGA", 1, 40, 20, 20, 5, "Y", "N", "N", 500, 40]]), "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})
    cuerpo = {"lineas": [{"sku": "1001", "qty": 5}, {"sku": "1002", "qty": 5}], "modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER",
              "cliente": "FALABELLA"}
    tradis = c.post("/api/cubicaje-libre", json=cuerpo).json()
    assert tradis["flujo"] == "TRADIS" and tradis["pallet"] == [120.0, 100.0, 180.0]
    assert all(len(s) == 1 for s in _productos_por_pallet_api(tradis).values())
    # Otro Fala cambia solo el pallet: sigue siendo un producto por pallet, aunque se pida Mix
    otro = c.post("/api/cubicaje-libre", json={**cuerpo, "flujo": "OTRO", "mix": True}).json()
    assert otro["flujo"] == "OTRO" and otro["pallet"] == [130.0, 130.0, 180.0] and otro["unidades"] == 10
    assert otro["mezclar_pallets"] is False
    assert all(len(s) == 1 for s in _productos_por_pallet_api(otro).values())
    # predistribuido: una sucursal por pallet, también con Mix pedido
    pred = c.post("/api/cubicaje-libre", json={**cuerpo, "modo": "SDA PREDISTRIBUIDO", "mix": True, "predistribuido": [
        {"sucursal": "SUC A", "sku": "1001", "qty": 3}, {"sucursal": "SUC B", "sku": "1001", "qty": 2}]}).json()
    suc_por_pallet = {}
    for f in pred["filas04"]:
        if f["pallet"] > 0:
            suc_por_pallet.setdefault(f["pallet"], set()).add(f["sucursal"])
    assert suc_por_pallet and all(len(s) == 1 for s in suc_por_pallet.values())
    # otros clientes no tienen flujo y el campo no les cambia nada
    paris = c.post("/api/cubicaje-libre", json={**cuerpo, "cliente": "PARIS", "flujo": "OTRO"}).json()
    assert paris["flujo"] == "" and paris["pallet"] == [120.0, 100.0, 150.0]


def test_el_cubicador_libre_con_rampla_usa_un_camion_50_para_lo_que_sobra(c, tmp_path):
    """Con «Rampla 53» elegida se cubica como en un pedido: una rampla llena y, si lo que sobra cabe, un camión 50 (no otra rampla)."""
    from app.config import settings
    _cargar_medidas_basicas(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    with open(_archivo_medidas(tmp_path, [["1001", "1001 CAJA CHICA", 1, 30, 30, 30, 5, "Y", "N", "N", 3000, 40]]), "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})
    # la rampla lleva 51 x 8 x 7 = 2.856 cajas de 30 cm; sobran 100, que caben de sobra en un camión 50
    base = {"lineas": [{"sku": "1001", "qty": 2956}], "modo": "MDA", "cliente": "PARIS"}
    d = c.post("/api/cubicaje-libre", json={**base, "vista": "rampla"}).json()
    assert [x["tipo"] for x in d["camiones"]] == ["Rampla 53", "Camion 50"], [x["tipo"] for x in d["camiones"]]
    assert d["unidades"] == 2956
    # una carga chica con «Rampla 53» elegida sigue yendo en una rampla (no se cambia sola a camión 50)
    chica = c.post("/api/cubicaje-libre", json={**base, "lineas": [{"sku": "1001", "qty": 100}], "vista": "rampla"}).json()
    assert [x["tipo"] for x in chica["camiones"]] == ["Rampla 53"]
    # con «Camión 50» elegido son solo camiones 50
    d50 = c.post("/api/cubicaje-libre", json={**base, "vista": "camion50"}).json()
    assert {x["tipo"] for x in d50["camiones"]} == {"Camion 50"}


def test_las_entregas_se_crean_con_la_fecha_del_analisis_y_no_con_la_de_hoy(c, tmp_path, monkeypatch):
    """PARIS emite órdenes que rigen desde la semana siguiente: VL01N necesita esa fecha de selección, no la de hoy."""
    from datetime import date, timedelta
    from app.integrations import sap_crear
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4700")
    futura = date.today() + timedelta(days=9)
    # el análisis se hizo con una fecha futura (la del diálogo «Analizar pedido»)
    from app.db import SessionLocal
    from app.models import Config
    import json
    with SessionLocal() as s:
        reg = s.get(Config, "analisis:4700")
        doc = json.loads(reg.valor); doc["fecha"] = futura.isoformat(); reg.valor = json.dumps(doc); s.commit()
    usadas = []

    def falso(pedido, puesto, fecha, materiales, fecha_cita="", hora_cita="", ensayo=False, ses=None):
        usadas.append(fecha)
        r = sap_crear.Resultado(ok=True, ensayo=ensayo); r.entrega = ""; r.mensaje = "ok"
        return r
    monkeypatch.setattr(sap_crear, "crear_entrega", falso)
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4700", "ensayo": True}).json()["id"])
    assert t["estado"] == "ok", str(t)[:300]
    assert usadas and set(usadas) == {futura.strftime("%d.%m.%Y")}
    # una fecha indicada al crear manda sobre la del análisis
    usadas.clear()
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4700", "ensayo": True, "fecha": "01.01.2031"}).json()["id"])
    assert set(usadas) == {"01.01.2031"}
    # un análisis con fecha pasada no atrasa la selección: se usa hoy
    with SessionLocal() as s:
        reg = s.get(Config, "analisis:4700")
        doc = json.loads(reg.valor); doc["fecha"] = "2020-01-01"; reg.valor = json.dumps(doc); s.commit()
    usadas.clear()
    _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4700", "ensayo": True}).json()["id"])
    assert set(usadas) == {date.today().strftime("%d.%m.%Y")}
    assert c.post("/api/sap/crear_entregas", json={"pedido": "4700", "ensayo": True, "fecha": "mañana"}).status_code == 422


def _medidas_con_caja_master(c, tmp_path):
    with open(_archivo_medidas(tmp_path, [["1001", "1001 CAJA CHICA", 1, 30, 30, 30, 5, "Y", "N", "N", 500, 40],
                                          ["C1001", "CAJA MASTER 1001", 4, 60, 60, 30, 20, "Y", "N", "N", 100, 10]]), "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})


def test_sda_va_con_caja_master_por_defecto_y_lo_que_no_completa_una_caja_va_suelto(c, tmp_path):
    """3 unidades con caja master de 4: se envían sueltas; 10 unidades = 2 cajas + 2 sueltas. Por defecto en SDA va con caja master."""
    from app.config import settings
    _medidas_con_caja_master(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1001", "qty": 3}], "modo": "SDA STOCK"}).json()
    assert d["caja_master"] == "CON CAJA MASTER"                                  # sin indicar nada: con caja master
    assert [(f["cajas"], f["unidades"]) for f in d["filas04"] if f["pallet"] > 0] == [(3, 3)]       # 3 unidades sueltas, ninguna caja
    assert any("no completan una caja master" in a for a in d["avisos"])
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1001", "qty": 10}], "modo": "SDA STOCK"}).json()
    assert sorted((f["cajas"], f["unidades"]) for f in d["filas04"] if f["pallet"] > 0) == [(2, 2), (2, 8)]   # 2 cajas (8 un.) + 2 sueltas
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1001", "qty": 10}], "modo": "SDA STOCK",
                                            "caja_master": "SIN CAJA MASTER"}).json()
    assert d["caja_master"] == "SIN CAJA MASTER" and [(f["cajas"], f["unidades"]) for f in d["filas04"] if f["pallet"] > 0] == [(10, 10)]
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1001", "qty": 10}], "modo": "MDA"}).json()
    assert d["caja_master"] == ""                                                 # a piso no aplica la caja master


def test_predistribuido_por_sucursal_cuando_la_caja_master_no_cuadra_va_unitario(c, tmp_path):
    from app.config import settings
    _medidas_con_caja_master(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    texto = "SUC A\t1001\t10\nSUC B\t1001\t3\nSUC C\t1001\t4\n"
    r = c.post("/api/cubicaje-libre/reparto", json={"texto": texto, "modo": "SDA PREDISTRIBUIDO"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["modo_usado"] == "SDA PREDISTRIBUIDO" and d["caja_master"] == "CON CAJA MASTER"
    assert [(p["sucursal"], p["sku"], p["qty"]) for p in d["predistribuido"]] == [
        ("SUC A", "1001", 10), ("SUC B", "1001", 3), ("SUC C", "1001", 4)]
    assert d["lineas"] == [{"sku": "1001", "qty": 17}] or {l["sku"]: l["qty"] for l in d["lineas"]} == {"1001": 17}
    por_suc = {}
    for f in d["filas04"]:
        if f["pallet"] > 0:
            por_suc.setdefault(f["sucursal"], []).append((f["cajas"], f["unidades"]))
    assert sorted(por_suc["SUC A"]) == [(2, 2), (2, 8)]          # 10 = 2 cajas de 4 + 2 sueltas
    assert por_suc["SUC B"] == [(3, 3)]                           # 3 < 4: todo suelto
    assert por_suc["SUC C"] == [(1, 4)]                           # 4 = una caja
    assert any("SUC B" in a and "no completan una caja master" in a for a in d["avisos"])
    assert d["unidades"] == 17

    # el texto pegado acepta encabezado, ; y errores se informan sin perder las filas buenas
    r = c.post("/api/cubicaje-libre/reparto", json={"texto": "Sucursal;SKU;Unidades\nSUC A;1001;8\nSUC B;1001;abc\nSUC C;1001\n", "modo": "MDA PREDISTRIBUIDO"})
    assert r.status_code == 200 and [(p["sucursal"], p["qty"]) for p in r.json()["predistribuido"]] == [("SUC A", 8)]
    assert len(r.json()["errores_archivo"]) == 2
    assert c.post("/api/cubicaje-libre/reparto", json={"texto": "solo basura"}).status_code == 422


def test_predistribuido_de_un_pedido_analizado_reparte_por_sucursal_y_topea_con_la_carga(c, tmp_path, monkeypatch):
    """Pedido analizado + reparto pegado en la pestaña (sucursal, SKU, unidades): SDA predistribuido por sucursal."""
    import time
    from app.config import settings
    from app.integrations import base_medidas, bases, sap
    _medidas_con_caja_master(c, tmp_path)
    monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[sap.Posicion("1001", 17, 17)]))
    monkeypatch.setattr(sap, "zsd001_03", lambda *a, **kw: [])
    monkeypatch.setattr(sap, "mmbe", lambda skus, avance=None: {})
    monkeypatch.setattr(bases, "plan_sop", lambda g, fresco=False: {"1001": {"plan": 500, "vendido": 0}})
    monkeypatch.setattr(bases, "disponibilidad", lambda fresco=False: {})
    monkeypatch.setattr(base_medidas, "medidas", lambda: {"1001": {"desc": "1001 CAJA CHICA", "max_camion": 500}})
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    tid = c.post("/api/analisis/4900", json={"puesto": "PN01", "cliente": "PARIS"}).json()["id"]
    for _ in range(100):
        if c.get(f"/api/acciones/trabajos/{tid}").json()["estado"] != "en_curso":
            break
        time.sleep(0.05)
    # el reparto supera la carga (17): se topea en el orden del archivo
    r = c.put("/api/predistribuido/4900", json={"texto": "SUC A\t1001\t10\nSUC B\t1001\t3\nSUC C\t1001\t9\n"})
    assert r.status_code == 200 and r.json()["sucursales"] == ["SUC A", "SUC B", "SUC C"] and r.json()["unidades"] == 22
    d = c.post("/api/cubicaje/4900", json={"modo": "SDA PREDISTRIBUIDO"}).json()
    assert d["modo"] == "SDA PREDISTRIBUIDO" and d["caja_master"] == "CON CAJA MASTER"
    por_suc = {}
    for f in d["filas04"]:
        if f["pallet"] > 0:
            por_suc[f["sucursal"]] = por_suc.get(f["sucursal"], 0) + f["unidades"]
    assert por_suc == {"SUC A": 10, "SUC B": 3, "SUC C": 4}                       # la última sucursal queda corta: 17 de carga
    assert any("SUC B" in a and "no completan una caja master" in a for a in d["avisos"])


def test_suministros_lo_ya_suministrado_queda_registrado_y_lo_liberado_despues_es_otro_suministro(c, tmp_path, monkeypatch):
    """50 % con stock hoy y el resto se libera después: el primer suministro conserva su análisis, su cubicaje y sus entregas,
    y lo liberado después se trata como un suministro nuevo."""
    import json
    from app.db import SessionLocal
    from app.integrations import sap, sap_crear
    from app.models import Config
    _preparar_cubicaje(c, tmp_path, monkeypatch, pedido="4950")
    cub1 = c.get("/api/cubicaje/4950").json()
    assert cub1["suministro"] == 1 and c.get("/api/analisis/4950").json()["suministro"] == 1
    n_cam1 = len(cub1["camiones"])
    contador = {"n": 0}

    def falso(pedido, puesto, fecha, materiales, fecha_cita="", hora_cita="", ensayo=False, ses=None):
        contador["n"] += 1
        r = sap_crear.Resultado(ok=True, ensayo=ensayo)
        r.entrega = "" if ensayo else f"88{contador['n']:06d}"
        r.mensaje = "ok"
        return r
    monkeypatch.setattr(sap_crear, "crear_entrega", falso)
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4950", "ensayo": False}).json()["id"])
    assert t["estado"] == "ok", str(t)[:300]
    ents1 = [e for e in _estado(c)["entregas"] if e["pedido"] == "4950"]
    assert len(ents1) == n_cam1 and {e["suministro"] for e in ents1} == {1}

    def analizar(unidades):
        monkeypatch.setattr(sap, "leer_pedido", lambda p, pu, f: sap.Lectura(pedido=p, posiciones=[
            sap.Posicion("900081624", unidades, unidades + 100)]))       # lo liberado ahora, sobre un pedido más grande
        tid = c.post("/api/analisis/4950", json={"puesto": "PN01", "cliente": "PARIS"}).json()["id"]
        return _esperar_job(c, tid)

    # 1) se libera el resto: el pedido pasa al suministro 2 y el primero queda guardado tal cual
    t = analizar(12)
    assert t["estado"] == "ok" and t["datos"]["suministro"] == 2 and t["datos"]["suministro_nuevo"] is True
    assert c.get("/api/analisis/4950").json()["suministro"] == 2
    cub2 = c.get("/api/cubicaje/4950").json()
    assert cub2["suministro"] == 2 and cub2["unidades"] == 12                    # el cubicaje en curso es solo lo liberado ahora
    viejo = c.get("/api/cubicaje/4950?suministro=1").json()
    assert viejo["suministro"] == 1 and len(viejo["camiones"]) == n_cam1 and viejo["unidades"] == cub1["unidades"]
    with SessionLocal() as s:
        assert json.loads(s.get(Config, "analisis:4950:s1").valor)["suministro"] == 1
    assert c.get("/api/cubicaje/4950?suministro=7").status_code == 404

    # 2) las entregas del primero siguen siendo del suministro 1; las nuevas nacen en el 2
    t = _esperar_job(c, c.post("/api/sap/crear_entregas", json={"pedido": "4950", "ensayo": False}).json()["id"])
    assert t["estado"] == "ok", str(t)[:300]
    todas = [e for e in _estado(c)["entregas"] if e["pedido"] == "4950"]
    assert sorted({e["suministro"] for e in todas}) == [1, 2]
    assert {e["entrega"] for e in todas if e["suministro"] == 1} == {e["entrega"] for e in ents1}
    assert sum(sum(l["qty"] for l in e["lineas"]) for e in todas) == cub1["unidades"] + 12        # nada se mezcla ni se pierde

    # 3) volver a analizar sin nada liberado (carga 0) no abre otro suministro
    t = analizar(0)
    assert t["estado"] == "ok" and t["datos"]["suministro"] == 2 and t["datos"]["suministro_nuevo"] is False
    # 4) analizar de nuevo con carga mientras el 2 ya tiene sus entregas abre el 3
    t = analizar(5)
    assert t["datos"]["suministro"] == 3 and t["datos"]["suministro_nuevo"] is True
    # 5) pero si el suministro en curso aún no tiene entregas, solo se actualiza
    t = analizar(6)
    assert t["datos"]["suministro"] == 3 and t["datos"]["suministro_nuevo"] is False
    # una entrega creada a mano toma el suministro en curso
    r = c.put("/api/entregas/8999999", json={"entrega": "8999999", "pedido": "4950", "lineas": [{"sku": "900081624", "qty": 1}]})
    assert r.status_code in (200, 201)
    assert next(e for e in _estado(c)["entregas"] if e["entrega"] == "8999999")["suministro"] == 3


def test_el_cubicaje_dice_cuantas_unidades_y_bultos_lleva_cada_camion_y_pallet(c, tmp_path):
    from app.config import settings
    _medidas_con_caja_master(c, tmp_path)
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    # 10 unidades de una caja de 4: 2 cajas + 2 sueltas = 4 bultos y 10 unidades en un pallet
    d = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1001", "qty": 10}], "modo": "SDA STOCK"}).json()
    cam = d["carga_por_camion"][0]
    assert (cam["unidades"], cam["bultos"]) == (10, 4) and d["bultos"] == 4 and d["unidades"] == 10
    assert len(cam["pallets"]) == 1 and (cam["pallets"][0]["unidades"], cam["pallets"][0]["bultos"]) == (10, 4)
    # los kilos salen del peso de la Base de Medidas: 2 cajas master de 20 kg + 2 sueltas de 5 kg
    assert cam["kilos"] == cam["pallets"][0]["kilos"] == d["kilos"] == 50.0
    assert cam["pallets"][0]["lineas"] == [{"sku": "1001", "descripcion": cam["pallets"][0]["lineas"][0]["descripcion"],
                                            "sucursal": "", "bultos": 4, "unidades": 10}]
    # por sucursal: cada pallet dice de qué sucursal es y cuánto lleva. Por defecto cada sucursal queda en su pallet
    # (mono sucursal); compartirlo es cosa del marcador Mix
    r = c.post("/api/cubicaje-libre/reparto", json={"texto": "SUC A\t1001\t10\nSUC B\t1001\t3\n", "modo": "SDA PREDISTRIBUIDO"}).json()
    pal = {p["sucursal"]: (p["unidades"], p["bultos"]) for p in r["carga_por_camion"][0]["pallets"]}
    assert pal == {"SUC A": (10, 4), "SUC B": (3, 3)}
    por_suc = {}
    for f in r["filas04"]:                                                                          # cada fila conserva su sucursal
        por_suc[f["sucursal"]] = por_suc.get(f["sucursal"], 0) + f["unidades"]
    assert por_suc == {"SUC A": 10, "SUC B": 3}
    # a piso: cada unidad es un bulto
    m = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "1001", "qty": 10}], "modo": "MDA"}).json()
    assert (m["carga_por_camion"][0]["unidades"], m["carga_por_camion"][0]["bultos"]) == (10, 10)
    assert m["carga_por_camion"][0]["kilos"] == 50.0                                  # a piso: 10 unidades de 5 kg
    # lo guardado también trae el resumen
    g = c.get("/api/cubicaje-libre").json()
    assert g["carga_por_camion"] and g["bultos"] == 10


# ---------- Etiquetas (DIMARSA) ----------
_PRN_DIMARSA = "L-2600000000028_584-etiquetas_ZPL_2xfila_1.prn"
_TXT_DIMARSA = "N00481284.txt"


def _subir_etiquetas(c, nombre=_PRN_DIMARSA, datos=None):
    from pathlib import Path
    if datos is None:
        datos = (Path(__file__).parent / "datos" / nombre).read_bytes()
    return c.post("/api/etiquetas/dimarsa/analizar", files={"archivo": (nombre, datos)})


def test_etiquetas_dimarsa_prn_se_lee_etiqueta_por_etiqueta(c, monkeypatch):
    from app.integrations import maestra
    monkeypatch.setattr(maestra, "homologacion", lambda cliente="": {"1183609": "900276900", "1458164": "900081700"})
    r = _subir_etiquetas(c)
    assert r.status_code == 200, r.text
    d = r.json()
    # 584 etiquetas, como dice el nombre del archivo; 292 filas impresas de dos etiquetas
    assert d["formato"] == "PRN" and d["total_etiquetas"] == 584 and d["etiquetas_esperadas"] == 584 and d["filas_impresas"] == 292
    assert d["lote"] == "L-2600000000028" and len(d["filas"]) == 35
    assert sum(f["cantidad"] for f in d["filas"]) == 584
    por_cod = {f["cod_interno"]: f for f in d["filas"]}
    # un producto que aparece en varias filas, también en las que comparte con otro, se junta
    f = por_cod["01167226"]
    assert f["cantidad"] == 35 and f["cod_proveedor"] == "240086033" and f["nombre"] == "LAVADORA MADEMSA 9,5KG BZG" and f["marca"] == "MADEMSA"
    assert (f["rubro"], f["linea"], f["familia"]) == ("00002", "00010", "00030")        # la ubicación «002 - 010 - 030»
    assert por_cod["01349063"]["nombre"] == "REFRIGERADOR SIDE BY SIDE 426LT MAS430B"        # descripción en dos líneas
    assert d["avisos"] == ["El PRN no trae el número de orden de compra ni la serie: si los necesitas en el Excel, escríbelos en la tabla."]


def test_etiquetas_dimarsa_txt_se_lee_por_columnas_fijas(c, monkeypatch):
    from app.integrations import maestra
    monkeypatch.setattr(maestra, "homologacion", lambda cliente="": {})
    d = _subir_etiquetas(c, _TXT_DIMARSA).json()
    assert d["formato"] == "TXT" and len(d["filas"]) == 29 and d["total_etiquetas"] == 566 and d["orden_compra"] == "481284"
    f = d["filas"][0]
    assert (f["cod_interno"], f["nombre"], f["marca"], f["atributo"], f["orden_compra"], f["serie"], f["cod_proveedor"]) == \
        ("01456479", "COCINA GAS 4PL FM4ES", "MADEMSA", "000000", "481284", "DHABHD", "240094099")
    assert (f["cantidad"], f["local"], f["rubro"], f["linea"], f["familia"]) == (30, "1006", "00002", "00010", "00010")
    assert d["filas"][-1]["cantidad"] == 12 and d["filas"][-1]["familia"] == "00002"           # cantidad de un dígito: no corre las demás columnas
    assert sorted(f["cod_interno"] for f in d["filas"] if f["cod_proveedor"] in ("M300D", "MDWMT18S")) == ["01183609", "01458164"]
    assert len(d["avisos"]) == 2 and "M300D" in " ".join(d["avisos"])


def test_etiquetas_dimarsa_excel_es_igual_al_que_armaba_power_query(c):
    """El Excel que se baja tiene las mismas 16 columnas y los mismos valores que el libro que se hacía a mano."""
    import io
    from pathlib import Path

    from openpyxl import load_workbook
    datos = Path(__file__).parent / "datos"
    d = _subir_etiquetas(c, _TXT_DIMARSA).json()
    r = c.post("/api/etiquetas/dimarsa/excel", json={"filas": d["filas"], "archivo": _TXT_DIMARSA})
    assert r.status_code == 200 and "Etiquetas_DIMARSA_481284.xlsx" in r.headers["content-disposition"]
    mio = list(load_workbook(io.BytesIO(r.content)).worksheets[0].iter_rows(values_only=True))
    ref = list(load_workbook(datos / "Etiquetas_Dimarsa.xlsx").worksheets[0].iter_rows(values_only=True))
    norm = lambda v: None if v in ("", None) else v          # noqa: E731
    assert len(mio) == len(ref)
    assert [[norm(x) for x in f] for f in mio] == [[norm(x) for x in f] for f in ref]
    # lo que se edita en la tabla sale en el Excel
    d["filas"][0].update(cantidad=7, nombre="OTRO NOMBRE", orden_compra="999999")
    mio = list(load_workbook(io.BytesIO(c.post("/api/etiquetas/dimarsa/excel", json={"filas": d["filas"]}).content)).worksheets[0].iter_rows(values_only=True))
    assert mio[1][1].strip() == "OTRO NOMBRE" and mio[1][4] == "999999" and mio[1][15] == "71006000200100010"
    assert c.post("/api/etiquetas/dimarsa/excel", json={"filas": []}).status_code == 422


def test_etiquetas_dimarsa_prn_tambien_baja_a_excel(c):
    import io

    from openpyxl import load_workbook
    d = _subir_etiquetas(c).json()
    filas = list(load_workbook(io.BytesIO(c.post("/api/etiquetas/dimarsa/excel", json={"filas": d["filas"], "archivo": _PRN_DIMARSA}).content)).worksheets[0].iter_rows(values_only=True))
    assert len(filas) == 36 and filas[0][0] == "Código Atríbuto Interno"
    uno = next(f for f in filas[1:] if f[0] == "01167226")
    assert uno[6].strip() == "240086033" and (uno[9], uno[10], uno[11]) == ("00002", "00010", "00030") and uno[15] == "351006000200100030"


def test_etiquetas_dimarsa_rechaza_lo_que_no_es_suyo(c):
    assert _subir_etiquetas(c, datos=b"esto no es una etiqueta").status_code == 422
    assert _subir_etiquetas(c, datos=b"").status_code == 422
    d2 = _subir_etiquetas(c, nombre="L-2600000000028_999-etiquetas.prn", datos=(__import__("pathlib").Path(__file__).parent / "datos" / _PRN_DIMARSA).read_bytes()).json()
    assert any("999" in a and "584" in a for a in d2["avisos"])


def test_etiquetas_dimarsa_se_cuadran_con_las_entregas(c, monkeypatch):
    from app.integrations import maestra
    monkeypatch.setattr(maestra, "homologacion", lambda cliente="": {})
    c.put("/api/pedidos/6100", json={"pedido": "6100", "cliente": "DIMARSA", "lineas": [{"sku": "240086033", "qty": 40}, {"sku": "240086764", "qty": 10}]})
    c.put("/api/entregas/8800000001", json={"entrega": "8800000001", "pedido": "6100", "lineas": [{"sku": "240086033", "qty": 30}, {"sku": "999000111", "qty": 4}]})
    c.put("/api/entregas/8800000002", json={"entrega": "8800000002", "pedido": "6100", "lineas": [{"sku": "240086033", "qty": 5}]})
    filas = [{"cod_interno": "01167226", "nombre": "LAVADORA 9,5", "cod_proveedor": "240086033", "cantidad": 35},
             {"cod_interno": "01167227", "nombre": "LAVADORA 12", "cod_proveedor": "240086764", "cantidad": 10},
             {"cod_interno": "01183609", "nombre": "sin código", "cod_proveedor": "M300D", "cantidad": 3}]
    r = c.post("/api/etiquetas/dimarsa/cuadrar", json={"filas": filas, "entregas": ["8800000001", "8800000002"]})
    assert r.status_code == 200, r.text
    d = r.json()
    est = {f["sku"]: f["estado"] for f in d["filas"]}
    assert est == {"240086033": "ok", "240086764": "sin_entrega", "999000111": "sin_etiqueta"}
    assert d["sin_codigo"] == 3 and not d["cuadra"] and d["con_diferencia"] == 2 and d["unidades"] == 39
    assert [f["estado"] for f in d["filas"]][-1] == "ok"             # lo que no cuadra va primero
    d1 = c.post("/api/etiquetas/dimarsa/cuadrar", json={"filas": filas[:1], "entregas": ["8800000001"]}).json()
    assert {f["sku"]: (f["estado"], f["diferencia"]) for f in d1["filas"]}["240086033"] == ("sobran", 5)
    assert c.post("/api/etiquetas/dimarsa/cuadrar", json={"filas": filas, "entregas": ["1"]}).status_code == 404
    assert c.post("/api/etiquetas/dimarsa/cuadrar", json={"filas": filas, "entregas": []}).status_code == 422
    assert c.post("/api/etiquetas/dimarsa/cuadrar", json={"filas": [], "entregas": ["8800000001"]}).status_code == 422


# ---------- Bases de la red (Base de Medidas y maestra) al día solas ----------
def _fijar(request, nombre, valor):
    """Cambia una opción de la configuración (que es de solo lectura) mientras dura la prueba."""
    from app.config import settings
    antes = getattr(settings, nombre)
    object.__setattr__(settings, nombre, valor)
    request.addfinalizer(lambda: object.__setattr__(settings, nombre, antes))


def test_la_base_de_medidas_de_la_red_se_actualiza_sola_cuando_cambia(c, tmp_path, monkeypatch, request):
    import os
    import time

    from app.integrations import actualizador
    ruta = _archivo_medidas(tmp_path, [["900081624", "MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4]])
    _fijar(request, "base_medidas", str(ruta))
    monkeypatch.setitem(actualizador._estado["medidas"], "mtime", None)
    # primera revisión: la lee e importa
    st = actualizador.sincronizar_medidas()
    assert st["error"] == "" and st["nuevos"] == 1 and st["leida"]
    assert c.get("/api/medidas").json()["productos"] == 1
    # sin cambios en el archivo: no lo vuelve a leer
    leida = st["leida"]
    assert actualizador.sincronizar_medidas()["leida"] == leida
    # alguien agrega un producto al archivo de la red: aparece en la revisión siguiente (y uno sin medidas se informa)
    _archivo_medidas(tmp_path, [["900081624", "MDWMT16W", 1, 60, 65, 85, 38.5, "Y", "N", "N", 90, 4],
                                ["900276671", "COCINA FM5SSC", 1, 62, 66, 90, 40, "Y", "N", "N", 80, 3],
                                ["900999000", "SIN MEDIDAS", 1, 0, 0, 0, 1, "Y", "N", "N", 0, 0]])
    os.utime(ruta, (time.time() + 5, time.time() + 5))
    st = actualizador.sincronizar_medidas()
    assert st["nuevos"] == 1 and st["ignorados"] == 1 and st["ejemplos_ignorados"] == ["900999000"]
    assert {m["sku"] for m in c.get("/api/medidas").json()["filas"]} == {"900081624", "900276671"}
    # una corrección hecha a mano en un producto que no está en el archivo se respeta
    c.put("/api/medidas/555", json={"descripcion": "A MANO", "largo": 10, "ancho": 10, "alto": 10, "peso": 1})
    os.utime(ruta, (time.time() + 9, time.time() + 9))
    actualizador.sincronizar_medidas()
    assert "555" in {m["sku"] for m in c.get("/api/medidas").json()["filas"]}


def test_si_la_red_no_responde_se_sigue_con_lo_ultimo_y_se_dice_por_que(c, tmp_path, request):
    from app.config import settings
    from app.integrations import actualizador
    _fijar(request, "base_medidas", str(tmp_path / "no_existe.xlsm"))
    st = actualizador.sincronizar_medidas()
    assert "No se puede abrir" in st["error"]
    malo = tmp_path / "malo.xlsm"; malo.write_bytes(b"no es un excel")
    _fijar(request, "base_medidas", str(malo))
    assert "No se pudo leer" in actualizador.sincronizar_medidas(forzar=True)["error"]
    # el estado y el botón «Actualizar ahora» responden igual
    r = c.post("/api/bases-red/actualizar")
    assert r.status_code == 200 and r.json()["cada_min"] == settings.actualizar_bases_min and "error" in r.json()["medidas"]
    assert c.get("/api/bases-red/estado").status_code == 200


def test_la_maestra_se_vuelve_a_leer_al_forzar(c, monkeypatch, request):
    from app.integrations import actualizador, maestra
    leidas = []
    monkeypatch.setattr(maestra, "_leer", lambda ruta: leidas.append(1) or ({"1": "uno"}, {}))
    _fijar(request, "maestra_homologacion", __file__)
    maestra._estado.update(mtime=None, revisado=0.0, datos={})
    actualizador.sincronizar_maestra()
    actualizador.sincronizar_maestra()               # mismo archivo, sin cambios: no la vuelve a leer sola
    assert len(leidas) == 1
    actualizador.sincronizar_maestra(forzar=True)    # «Actualizar ahora»: sí
    assert len(leidas) == 2 and maestra.descripciones() == {"1": "uno"}


# ---------- Ajustes hechos en la vista de un pallet ----------
def _libre_en_pallets(c, tmp_path, **extra):
    from app.config import settings
    with open(_archivo_medidas(tmp_path, [["900555001", "900555001 CAJA CHICA", 1, 30, 30, 30, 5, "Y", "N", "N", 600, 60]]), "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    c.put("/api/clientes/PARIS", json={"pallet": [120, 100, 150]})
    return c.post("/api/cubicaje-libre", json={"lineas": [{"sku": "900555001", "qty": 150}], "modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER",
                                               "cliente": "PARIS", "vista": "pallet", "pallet_n": 1, **extra}).json()


def test_los_ajustes_de_un_pallet_se_mantienen_al_ver_el_camion(c, tmp_path):
    import json
    d = _libre_en_pallets(c, tmp_path)
    assert d["pallet_visto"] == 1 and len(d["pallets_disponibles"]) >= 3 and not d.get("ajustado")
    solo = json.loads(d["visor_json"])
    cam = solo["camiones"][0]
    assert len(solo["camiones"]) == 1 and cam["tipo"] == "Pallet 1" and cam["pallets"][0]["x"] == 0
    n0, total0 = len(cam["cajas"]), d["unidades"]
    # el analista quita tres cajas del pallet y mueve otra
    cam["cajas"] = cam["cajas"][:-3]
    cam["cajas"][0]["x"] = round(cam["cajas"][0]["x"] + 1.5, 1)
    for it in cam["items"]:
        it["n"] = sum(1 for b in cam["cajas"] if b["cod"] == it["cod"])
    r = c.post("/api/cubicaje-libre/ajustes", json={"visor": json.dumps(solo)})
    assert r.status_code == 200, r.text
    aj = r.json()
    assert aj["ajustado"] and aj["vista"] == "pallet" and aj["unidades"] == total0 - 3
    assert len(json.loads(aj["visor_json"])["camiones"][0]["cajas"]) == n0 - 3
    # al ver el camión no se cubica de nuevo: están los mismos cambios, en su lugar del camión
    v = c.post("/api/cubicaje-libre/vista", json={"vista": "rampla"})
    assert v.status_code == 200, v.text
    camion = v.json()
    assert camion["vista"] == "rampla" and camion["unidades"] == total0 - 3 and camion["ajustado"]
    full = json.loads(camion["visor_json"])
    del1 = [b for k in full["camiones"] for b in k["cajas"] if b.get("pal") == 1]
    assert len(del1) == n0 - 3 and sum(len(k["cajas"]) for k in full["camiones"]) == total0 - 3
    assert any(abs(b["x"] - (cam["cajas"][0]["x"] + full["camiones"][0]["pallets"][0]["x"])) < 0.2 for b in del1)      # la movida quedó trasladada a su lugar
    # y otra vez a un pallet (el mismo y otro): siguen los cambios
    p1 = c.post("/api/cubicaje-libre/vista", json={"vista": "pallet", "pallet_n": 1}).json()
    assert len(json.loads(p1["visor_json"])["camiones"][0]["cajas"]) == n0 - 3 and p1["pallet_visto"] == 1
    p2 = c.post("/api/cubicaje-libre/vista", json={"vista": "pallet", "pallet_n": 2}).json()
    assert p2["pallet_visto"] == 2 and p2["unidades"] == total0 - 3 and p2["camiones"][0]["tipo"] == "Pallet"
    # lo guardado es lo mismo al volver a abrir
    g = c.get("/api/cubicaje-libre").json()
    assert g["ajustado"] and g["vista"] == "pallet" and g["pallet_visto"] == 2
    # volver a cubicar (volver a la sugerencia) descarta los ajustes
    entrada = {"lineas": g["lineas"], "modo": "SDA STOCK", "caja_master": "SIN CAJA MASTER", "cliente": "PARIS", "vista": "rampla"}
    nuevo = c.post("/api/cubicaje-libre", json=entrada).json()
    assert "ajustado" not in nuevo and nuevo["unidades"] == total0


def test_la_vista_de_una_carga_ajustada_solo_cambia_si_no_hay_que_cubicar_de_nuevo(c, tmp_path):
    import json
    d = _libre_en_pallets(c, tmp_path)
    # sin ajustes la vista se arma cubicando: este endpoint no aplica
    assert c.post("/api/cubicaje-libre/vista", json={"vista": "rampla"}).status_code == 409
    solo = json.loads(d["visor_json"])
    solo["camiones"][0]["cajas"] = solo["camiones"][0]["cajas"][:-1]
    assert c.post("/api/cubicaje-libre/ajustes", json={"visor": json.dumps(solo)}).status_code == 200
    # el camión 50 exige armar la carga de otra manera: se rechaza y no toca nada
    r = c.post("/api/cubicaje-libre/vista", json={"vista": "camion50"})
    assert r.status_code == 422 and "ajustes a mano" in r.json()["detail"]
    assert c.get("/api/cubicaje-libre").json()["ajustado"]
    assert c.post("/api/cubicaje-libre/vista", json={"vista": "otra"}).status_code == 422
    # ver el camión con «un pallet y todos los del camión» también conserva los cambios
    t = c.post("/api/cubicaje-libre/vista", json={"vista": "pallet", "pallet_n": 1, "pallet_camion": True}).json()
    assert t["pallet_camion"] and len(json.loads(t["visor_json"])["camiones"][0]["pallets"]) >= 2


# ---------- Cubicador VeV ----------
def _medidas_vev(c, tmp_path, n=12):
    from app.config import settings
    plantilla = tmp_path / "p.html"; plantilla.write_text("X __CUBICAJE_JSON__", encoding="utf-8")
    object.__setattr__(settings, "plantilla_visor", str(plantilla))
    filas = [[f"9009{i:02d}", f"9009{i:02d} PRODUCTO {i}", 1, 50 + i, 40 + i % 3, 30 + 5 * i, 6, "Y", "N", "N", 300, 20] for i in range(n)]
    with open(_archivo_medidas(tmp_path, filas), "rb") as fh:
        c.post("/api/medidas/importar", files={"file": ("Base de Medidas.xlsm", fh.read())})
    return [f"9009{i:02d}" for i in range(n)]


def test_el_cubicador_vev_cubica_a_piso_en_su_propia_carga(c, tmp_path):
    import json
    skus = _medidas_vev(c, tmp_path)
    # el cubicador libre tiene su propia carga: VeV no la toca
    libre = c.post("/api/cubicaje-libre", json={"lineas": [{"sku": skus[0], "qty": 5}], "vista": "rampla"}).json()
    r = c.post("/api/cubicaje-vev", json={"lineas": [{"sku": s, "qty": 2} for s in skus] + [{"sku": "NOEXISTE", "qty": 1}], "vista": "rampla"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["vev"] and d["modo"] == "MDA" and d["unidades"] == 24 and len(d["camiones"]) == 1
    assert d["desconocidos"] == ["NOEXISTE"] and d["faltantes"] and any("VeV" in a for a in d["avisos"])
    assert json.loads(d["visor_json"])["pedido"] == "VeV"
    # la indicación para el operador: los bloques en el orden en que se cargan, con la letra del visor y dónde queda cada uno desde el fondo
    oc = d["orden_carga"]
    assert [f["orden"] for f in oc] == list(range(1, 13)) and oc[0]["letra"] == "A" and oc[-1]["letra"] == "L" and sum(f["unidades"] for f in oc) == 24
    assert oc[0]["desde"] == 0 and all(f["hasta"] > f["desde"] for f in oc) and {f["sku"] for f in oc} == set(skus)
    assert c.get("/api/cubicaje-libre").json()["unidades"] == libre["unidades"] == 5
    g = c.get("/api/cubicaje-vev").json()
    assert g["vev"] and g["unidades"] == 24 and g["visor_json"] == d["visor_json"] and len(g["lineas"]) == 13
    # siempre a piso, aunque se pida otra cosa; el camión 50 sí se puede elegir
    p = c.post("/api/cubicaje-vev", json={"lineas": [{"sku": skus[0], "qty": 3}], "vista": "pallet", "modo": "SDA STOCK", "piso_pallet": "PALLET"}).json()
    assert p["modo"] == "MDA" and p["vista"] == "rampla" and not p.get("filas04")
    assert c.post("/api/cubicaje-vev", json={"lineas": [{"sku": skus[0], "qty": 3}], "vista": "camion50"}).json()["camiones"][0]["tipo"] == "Camion 50"
    assert c.get("/api/cubicaje-vev/excel").status_code == 200


def test_el_cubicador_vev_lee_el_excel_de_la_carga(c, tmp_path):
    from openpyxl import Workbook
    skus = _medidas_vev(c, tmp_path)
    wb = Workbook(); ws = wb.active; ws.title = "Carga"
    ws.append(["SKU", "Unidades", "Grupo (opcional)", "Sucursal (opcional)"])
    for s, q in [(skus[0], 1), (skus[1], 2), (skus[0], 3), (skus[2], 1)]:
        ws.append([s, q, None, None])
    ruta = tmp_path / "carga.xlsx"; wb.save(ruta)
    r = c.post("/api/cubicaje-vev/leer", files={"file": ("carga.xlsx", ruta.read_bytes())})
    assert r.status_code == 200, r.text
    d = r.json()
    assert {l["sku"]: l["qty"] for l in d["lineas"]} == {skus[0]: 4, skus[1]: 2, skus[2]: 1}      # las filas repetidas se suman
    assert d["lectura"]["leidas"] == 4 and "camiones" not in d                                       # solo lee: cubicar lo hace la pantalla
    assert c.post("/api/cubicaje-vev/leer", files={"file": ("vacio.xlsx", b"no es excel")}).status_code == 422


def test_el_cubicador_vev_cubica_cada_plantilla_como_un_grupo(c, tmp_path):
    """Cada plantilla es un grupo: no se mezclan productos entre grupos y ningún grupo se parte entre camiones."""
    import json
    skus = _medidas_vev(c, tmp_path)
    g1 = [{"sku": s, "qty": 2, "grupo": "Grupo_100"} for s in skus[:5]]
    g2 = [{"sku": s, "qty": 1, "grupo": "Grupo_200"} for s in skus[3:9]]           # comparte productos con el grupo 1
    d = c.post("/api/cubicaje-vev", json={"lineas": g1 + g2, "vista": "rampla"}).json()
    assert d["unidades"] == 10 + 6 and not d["sin_ubicar"]
    cajas = [b for cam in json.loads(d["visor_json"])["camiones"] for b in cam["cajas"]]
    assert {b["ped"] for b in cajas} == {"Grupo_100", "Grupo_200"}
    visor = json.loads(d["visor_json"])
    assert visor["vev"] is True and visor["pedido"] == "VeV"          # el PDF lee los grupos de cada camión de las cajas, no del pedido
    tramo = {g: (min(b["x"] for b in cajas if b["ped"] == g), max(b["x"] + b["dx"] for b in cajas if b["ped"] == g)) for g in ("Grupo_100", "Grupo_200")}
    a, b = sorted(tramo.values())
    assert a[1] <= b[0] + 0.01                                                      # un grupo termina antes de que empiece el otro
    assert {f["grupo"] for f in d["grupos_carga"]} == {"Grupo_100", "Grupo_200"}
    assert {f["grupo"] for f in d["orden_carga"]} == {"Grupo_100", "Grupo_200"}
    assert all(g["cabe"] for g in d["grupos_vev"])


def test_un_grupo_vev_que_no_cabe_en_un_camion_no_se_parte(c, tmp_path):
    skus = _medidas_vev(c, tmp_path)
    grande = [{"sku": s, "qty": 400, "grupo": "Enorme"} for s in skus]
    chico = [{"sku": skus[0], "qty": 1, "grupo": "Chico"}]
    d = c.post("/api/cubicaje-vev", json={"lineas": grande + chico, "vista": "camion50"}).json()
    por = {g["grupo"]: g for g in d["grupos_vev"]}
    assert por["Chico"]["cabe"] and not por["Enorme"]["cabe"] and por["Enorme"]["camiones_necesarios"] > 1
    assert all(f["grupo"] == "Chico" for f in d["grupos_carga"])                      # del grupo grande no se carga ni un pedazo
    assert any("Enorme" in a and "no cabe" in a for a in d["avisos"])


def test_los_ajustes_a_mano_del_cubicador_vev_se_guardan_aparte(c, tmp_path):
    import json
    skus = _medidas_vev(c, tmp_path)
    d = c.post("/api/cubicaje-vev", json={"lineas": [{"sku": s, "qty": 3} for s in skus], "vista": "rampla"}).json()
    c.post("/api/cubicaje-libre", json={"lineas": [{"sku": skus[0], "qty": 2}], "vista": "rampla"})
    visor = _mover_cajas_en_el_visor(d["visor_json"], 4, True)           # pasa cuatro cajas a otro camión
    r = c.post("/api/cubicaje-vev/ajustes", json={"visor": visor})
    assert r.status_code == 200, r.text
    aj = r.json()
    assert aj["ajustado"] and len(aj["camiones"]) == 2 and aj["unidades"] == 36 and aj["vev"]
    assert {f["camion"] for f in aj["orden_carga"]} == {1, 2} and sum(f["unidades"] for f in aj["orden_carga"]) == 36      # el orden se rehace con lo movido
    assert c.get("/api/cubicaje-vev").json()["ajustado"] and not c.get("/api/cubicaje-libre").json().get("ajustado")
    # volver a cubicar descarta los ajustes
    nuevo = c.post("/api/cubicaje-vev", json={"lineas": [{"sku": s, "qty": 3} for s in skus], "vista": "rampla"}).json()
    assert "ajustado" not in nuevo and len(nuevo["camiones"]) == 1 and json.loads(nuevo["visor_json"])["camiones"][0]["cajas"]


def _excel_zonas(tmp_path, filas, encabezado=("SKU", "Unidades", "Zona")):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(list(encabezado))
    for f in filas:
        ws.append(f)
    ruta = tmp_path / "zonas.xlsx"
    wb.save(ruta)
    return ruta.read_bytes()


def test_vev_lee_la_columna_zona_con_una_linea_por_fila_porque_cada_fila_es_una_entrega(c, tmp_path):
    skus = _medidas_vev(c, tmp_path)
    datos = _excel_zonas(tmp_path, [[skus[0], 3, "z1"], [skus[0], 2, "Z2"], [skus[1], 4, "1"], [skus[2], 5, "4p"], [skus[0], 1, "Z1"]])
    d = c.post("/api/cubicaje-vev/leer", files={"file": ("plantilla.xlsx", datos)}).json()
    # nada se suma: cada fila del archivo (la 2 es la primera de datos) es una línea con su número de fila
    assert [(x["fila"], x["sku"], x["qty"], x["zona"]) for x in d["lineas"]] == [
        (2, skus[0], 3, "Z1"), (3, skus[0], 2, "Z2"), (4, skus[1], 4, "Z1"), (5, skus[2], 5, "Z4P"), (6, skus[0], 1, "Z1")]
    assert d["lectura"]["columnas"]["zona"] == "Zona" and any("Zonas: Z1, Z2, Z4P" in n for n in d["lectura"]["notas"])
    # sin la columna Zona todo sigue como antes: las filas repetidas se suman
    sin = c.post("/api/cubicaje-vev/leer", files={"file": ("g.xlsx", _excel_zonas(tmp_path, [[skus[0], 3], [skus[0], 2]], ("SKU", "Unidades")))}).json()
    assert sin["lineas"] == [{"sku": skus[0], "qty": 5}]


def test_vev_con_zonas_cada_zona_con_su_color_y_sus_letras_desde_la_a(c, tmp_path):
    import json

    from app.cubicaje.visor import ZONA_COLORES
    skus = _medidas_vev(c, tmp_path)
    lineas = [{"sku": skus[0], "qty": 6, "grupo": "100", "zona": "Z1"}, {"sku": skus[1], "qty": 5, "grupo": "100", "zona": "Z1"},
              {"sku": skus[0], "qty": 4, "grupo": "100", "zona": "Z2"}, {"sku": skus[2], "qty": 3, "grupo": "100", "zona": "Z2"},
              {"sku": skus[3], "qty": 2, "grupo": "100", "zona": "z3"}]
    r = c.post("/api/cubicaje-vev", json={"lineas": lineas, "vista": "rampla"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["desconocidos"] == [] and sum(f["unidades"] for f in d["filas"]) == 20
    # el mismo SKU en dos zonas son dos productos: cada uno con la letra y el color de su zona
    det = d["detalle_lineas"]
    assert det[f"{skus[0]}@Z1"]["color"] == ZONA_COLORES["Z1"] and det[f"{skus[0]}@Z2"]["color"] == ZONA_COLORES["Z2"]
    letras = lambda *cods: sorted(det[x]["letra"] for x in cods)           # las letras siguen el orden de carga de cada zona, no el de la plantilla
    assert letras(f"{skus[0]}@Z1", f"{skus[1]}@Z1") == ["A", "B"] and letras(f"{skus[0]}@Z2", f"{skus[2]}@Z2") == ["A", "B"]
    assert det[f"{skus[3]}@Z3"]["letra"] == "A" and det[f"{skus[3]}@Z3"]["color"] == ZONA_COLORES["Z3"]
    visor = json.loads(d["visor_json"])
    assert visor["zonas"] == ["Z1", "Z2", "Z3"]
    # hacia afuera el SKU va solo, con su zona aparte
    assert {(f["sku"], f["zona"]) for f in d["filas"]} == {(skus[0], "Z1"), (skus[1], "Z1"), (skus[0], "Z2"), (skus[2], "Z2"), (skus[3], "Z3")}
    oc = d["orden_carga"]
    assert {f["zona"] for f in oc} == {"Z1", "Z2", "Z3"} and {f["sku"] for f in oc} == {skus[0], skus[1], skus[2], skus[3]}
    assert sorted(f["letra"] for f in oc if f["zona"] == "Z1") == ["A", "B"] and [f["letra"] for f in oc if f["zona"] == "Z3"] == ["A"]
    # el orden de las zonas se puede cambiar: la primera va al fondo
    lineas_o = [{**x, "grupo": "100", "qty": 80 if x["zona"] == "z3" else x["qty"]} for x in lineas]       # la zona 3 ocupa todo el ancho al fondo
    r2 = c.post("/api/cubicaje-vev", json={"lineas": lineas_o, "vista": "rampla", "orden_zonas": ["Z3", "Z2", "Z1"]}).json()
    desde = {}
    for f in r2["orden_carga"]:
        desde[f["zona"]] = min(desde.get(f["zona"], 1e9), f["desde"])
    assert desde["Z3"] == 0 and desde["Z1"] > 0


def test_la_plantilla_del_vev_trae_codigo_sap_cantidad_y_zona_y_se_puede_volver_a_subir(c, tmp_path):
    from io import BytesIO

    from openpyxl import load_workbook
    skus = _medidas_vev(c, tmp_path)
    r = c.get("/api/cubicaje-vev/plantilla")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    ws = load_workbook(BytesIO(r.content))["Carga"]
    assert [x.value for x in ws[1]] == ["Código SAP", "Cantidad", "Zona"]
    assert {ws.cell(row=i, column=3).value for i in range(2, ws.max_row + 1)} <= {"Z1", "Z2", "Z3"}
    # la plantilla se puede subir tal cual: lee las tres columnas
    d = c.post("/api/cubicaje-vev/leer", files={"file": ("p.xlsx", r.content)}).json()
    assert d["lectura"]["columnas"] == {"sku": "Código SAP", "unidades": "Cantidad", "zona": "Zona"}
    assert all(x.get("zona") in ("Z1", "Z2", "Z3") for x in d["lineas"])
    # y con el código y la zona que escribe la persona (Z1... ZN)
    mio = _excel_zonas(tmp_path, [[skus[0], 3, "Z1"], [skus[1], 2, "Z12"]], ("Código SAP", "Cantidad", "Zona"))
    d2 = c.post("/api/cubicaje-vev/leer", files={"file": ("mio.xlsx", mio)}).json()
    assert {(x["sku"], x["zona"]) for x in d2["lineas"]} == {(skus[0], "Z1"), (skus[1], "Z12")}


def test_vev_por_equipos_cada_fila_de_la_plantilla_queda_en_un_equipo_y_se_baja_la_asignacion(c, tmp_path):
    from io import BytesIO

    from openpyxl import load_workbook
    skus = _medidas_vev(c, tmp_path)
    datos = _excel_zonas(tmp_path, [[skus[i % 6], 2, z] for i, z in enumerate(["Z1"] * 4 + ["Z2"] * 4 + ["Z3"] * 2)])
    lineas = c.post("/api/cubicaje-vev/leer", files={"file": ("plantilla.xlsx", datos)}).json()["lineas"]
    assert [l["fila"] for l in lineas] == list(range(2, 12))
    # sin número de grupo ni nada más: la plantilla tal cual se cubica y los camiones salen como equipos
    d = c.post("/api/cubicaje-vev", json={"lineas": [{**l, "origen": f"plantilla.xlsx|{l['fila']}"} for l in lineas], "vista": "rampla"}).json()
    assert d["equipos"] and all(e["grupo"].startswith("Equipo ") for e in d["equipos"])
    filas = sorted(f for e in d["equipos"] for f in e["filas"])
    assert filas == list(range(2, 12))                           # cada entrega en un equipo, una sola vez
    zonas_por_equipo = [set(e["zonas"]) for e in d["equipos"]]
    assert set().union(*zonas_por_equipo) == {"Z1", "Z2", "Z3"} and all(len(a & b) == 0 for i, a in enumerate(zonas_por_equipo) for b in zonas_por_equipo[i + 1:])
    assert d["equipos"][0]["camiones"] == [1] and d["unidades"] == 20
    r = c.get("/api/cubicaje-vev/asignacion.xlsx")
    assert r.status_code == 200
    wb = load_workbook(BytesIO(r.content))
    filas_x = list(wb["Entregas por equipo"].iter_rows(min_row=2, values_only=True))
    assert len(filas_x) == 10 and all(f[0].startswith("Equipo ") and f[6] == "plantilla.xlsx" for f in filas_x)
    assert {f[5] for f in filas_x} == set(range(2, 12)) and wb["Equipos"].max_row == 1 + len(d["equipos"])


def test_vev_por_equipos_se_puede_ajustar_a_mano_en_el_3d_y_conserva_zonas_y_equipos(c, tmp_path):
    import json
    skus = _medidas_vev(c, tmp_path)
    lineas = [{"sku": skus[i % 6], "qty": 2, "zona": z, "fila": 2 + i} for i, z in enumerate(["Z1"] * 4 + ["Z2"] * 4)]
    d = c.post("/api/cubicaje-vev", json={"lineas": lineas, "vista": "rampla"}).json()
    assert d["equipos"] and d["unidades"] == 16
    visor = json.loads(d["visor_json"])
    cam = visor["camiones"][0]
    quitada = cam["cajas"].pop()                                  # el analista quita una caja y corre otra
    cam["cajas"][0]["x"] = round(cam["cajas"][0]["x"] + 5, 1)
    r = c.post("/api/cubicaje-vev/ajustes", json={"visor": json.dumps(visor)})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["ajustado"] and a["unidades"] == 15
    assert {f["zona"] for f in a["filas"]} >= {quitada["zona"]} and all("zona" in f for f in a["filas"])
    assert [e["grupo"] for e in a["equipos"]] == [e["grupo"] for e in d["equipos"]]      # los equipos siguen: son lo que sugirió el cálculo
    assert a["orden_carga"] and all(f["zona"] for f in a["orden_carga"])
