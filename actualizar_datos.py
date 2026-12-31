"""Genera data.json para la app móvil. Solo librería estándar.
Uso: python actualizar_datos.py
Datos de la API pública de XM y resoluciones del Gestor Normativo de la CREG. No genera valores de relleno."""
import html, json, re, socket, sys, urllib.parse, urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

AQUI = Path(__file__).resolve().parent
SALIDA = AQUI / "data.json"
RECURSO = "TEC1"
socket.setdefaulttimeout(40)
API = "https://servapibi.xm.com.co/"
FIN = date.today()
INI = FIN - timedelta(days=39)


def post(ruta, cuerpo, espera=40):
    req = urllib.request.Request(API + ruta, data=json.dumps(cuerpo).encode(),
                                 headers={"Content-Type": "application/json"})
    for intento in range(3):  # XM a veces tarda o corta la conexión: se reintenta con espera corta
        try:
            with urllib.request.urlopen(req, timeout=espera) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            if intento == 2:
                raise
            print(f"[REINTENTO] {ruta}: {e!r}")


def pedir(ruta, metrica, entidad):
    items = []
    a = INI
    while a <= FIN:  # la API admite máximo 30 días por consulta
        b = min(a + timedelta(days=29), FIN)
        items += post(ruta, {"MetricId": metrica, "Entity": entidad,
                             "StartDate": a.isoformat(), "EndDate": b.isoformat()}).get("Items", [])
        a = b + timedelta(days=1)
    return items


def horas(v):
    return [float(v[f"Hour{h:02d}"]) for h in range(1, 25) if v.get(f"Hour{h:02d}") not in (None, "")]


def serie_horaria(metrica, promedio=False, divisor=1.0):
    out = {}
    for it in pedir("hourly", metrica, "Sistema"):
        for e in it.get("HourlyEntities", []):
            x = horas(e["Values"])
            if len(x) == 24:  # día incompleto no se publica
                out[it["Date"][:10]] = round((sum(x) / 24 if promedio else sum(x)) / divisor, 2)
    return sorted(out.items())


def diario(metrica, entidad, filtro=None, escala=1.0):
    """Serie diaria. Los ceros se descartan: XM los usa en los días que aún no ha publicado."""
    out, a = {}, INI
    while a <= FIN:
        b = min(a + timedelta(days=29), FIN)
        cuerpo = {"MetricId": metrica, "Entity": entidad, "StartDate": a.isoformat(), "EndDate": b.isoformat()}
        if filtro:
            cuerpo["Filter"] = [filtro]
        for it in post("daily", cuerpo).get("Items", []):
            for e in it.get("DailyEntities", []):
                if filtro and e.get("Code") != filtro:
                    continue
                v = float(e.get("Value") or 0)
                if v:
                    out[it["Date"][:10]] = round(v * escala, 2)
        a = b + timedelta(days=1)
    return sorted(out.items())


def maximo_horario(metrica):
    out = {}
    for it in pedir("hourly", metrica, "Sistema"):
        for e in it.get("HourlyEntities", []):
            x = horas(e["Values"])
            if len(x) == 24:
                out[it["Date"][:10]] = round(max(x), 2)
    return sorted(out.items())


def reserva():
    out = {}
    for it in pedir("daily", "PorcVoluUtilDiar", "Sistema"):
        for e in it.get("DailyEntities", []):
            v = float(e["Value"])
            out[it["Date"][:10]] = round(v * 100 if v <= 1.5 else v, 2)
    return sorted(out.items())


def mezcla():
    tipos = {}
    for it in post("lists", {"MetricId": "ListadoRecursos", "Entity": "Sistema"}).get("Items", []):
        for e in it.get("ListEntities", []):
            v = e["Values"]
            tipos[v.get("Code")] = v.get("Type", "OTROS")
    dias = defaultdict(lambda: defaultdict(float))
    for it in pedir("hourly", "Gene", "Recurso"):
        for e in it.get("HourlyEntities", []):
            v = e["Values"]
            dias[it["Date"][:10]][tipos.get(v.get("code"), "OTROS")] += sum(horas(v)) / 1e6
    if not dias:
        return None
    f = max(dias)
    return {"fecha": f, "gwh": {k: round(x, 2) for k, x in dias[f].items()}}


def pedir_recurso(metrica, entidad):
    """Horas por día del recurso TEC1: {(fecha, combustible): [valores]}."""
    out = {}
    a = INI
    while a <= FIN:
        b = min(a + timedelta(days=9), FIN)  # tramos cortos: por planta XM responde lento
        cuerpo = {"MetricId": metrica, "Entity": entidad,
                  "StartDate": a.isoformat(), "EndDate": b.isoformat()}
        if entidad == "Recurso":
            cuerpo["Filter"] = [RECURSO]
        for it in post("hourly", cuerpo, espera=100).get("Items", []):
            for e in it.get("HourlyEntities", []):
                v = e["Values"]
                if RECURSO not in (v.get("code"), v.get("Name")):
                    continue
                out[(it["Date"][:10], v.get("FuelType") or "")] = horas(v)
        a = b + timedelta(days=1)
    if not out:
        raise ValueError("respuesta sin datos")
    return out


def por_dia(metrica, funcion, parcial=False):
    # parcial=True: en el despacho programado las horas sin unidad despachada vienen en blanco (= 0 MWh)
    return sorted((f, round(funcion(x), 2))
                  for (f, _), x in pedir_recurso(metrica, "Recurso").items() if len(x) == 24 or (parcial and x))


def combustible():
    dias = defaultdict(lambda: defaultdict(float))
    for (f, comb), x in pedir_recurso("ConsCombustibleMBTU", "Combustible").items():
        dias[f][comb] += sum(x)
    return dias


def plantas(sistema, previo):
    """Detalle por planta de los últimos días: generación (MWh), disponibilidad (MW) y combustible (MBTU)."""
    recursos = {}
    for it in post("lists", {"MetricId": "ListadoRecursos", "Entity": "Sistema"}).get("Items", []):
        for e in it.get("ListEntities", []):
            v = e["Values"]
            recursos[v.get("Code")] = [v.get("Name") or v.get("Code"), v.get("Type") or "OTROS"]
    rango = {"StartDate": (FIN - timedelta(days=11)).isoformat(), "EndDate": FIN.isoformat()}

    def filas(metrica, entidad):
        for it in post("hourly", {"MetricId": metrica, "Entity": entidad, **rango}).get("Items", []):
            for e in it.get("HourlyEntities", []):
                yield it["Date"][:10], e["Values"]

    gen, disp, comb = defaultdict(dict), defaultdict(dict), defaultdict(list)
    for f, v in filas("Gene", "Recurso"):
        x = horas(v)
        if x:
            gen[f][v.get("code")] = round(sum(x) / 1000, 1)
    # un día se publica solo si la suma de plantas cuadra con el total del SIN
    gen = {f: g for f, g in gen.items() if f in sistema and sum(g.values()) / 1000 >= 0.95 * sistema[f]}
    if not gen:
        raise ValueError("sin días completos de generación por planta")
    for f, v in filas("DispoReal", "Recurso"):
        x = horas(v)
        if len(x) == 24:
            disp[f][v.get("code")] = round(sum(x) / 24 / 1000, 1)
    try:
        muestra = None
        for f, v in filas("ConsCombustibleMBTU", "Combustible"):
            muestra = muestra or {k: x for k, x in v.items() if not k.startswith("Hour")}
            a, b = v.get("code"), v.get("Name")
            planta, otro = (a, b) if a in recursos else (b, a)
            total = sum(horas(v))
            if planta in recursos and total:
                comb[f].append([planta, v.get("FuelType") or otro or "SIN DATO", round(total, 1)])
        if not comb:
            print(f"[AVISO] combustible por planta sin coincidencias; ejemplo de campos: {muestra}")
    except Exception as e:
        print(f"[ERROR] combustible por planta: {e!r} (se conserva el dato anterior)")
        for f, d in previo.get("dias", {}).items():
            comb[f] = d.get("comb", [])
    fechas = sorted(set(gen) | set(disp) | {f for f in comb if comb[f]})[-10:]
    dias = {f: {"gen": gen.get(f, {}), "disp": disp.get(f, {}), "comb": comb.get(f, [])} for f in fechas}
    usados = {c for d in dias.values() for c in [*d["gen"], *d["disp"], *(x[0] for x in d["comb"])]}
    print("     plantas: " + ", ".join(f"{f} gen={len(d['gen'])} disp={len(d['disp'])} comb={len(d['comb'])}"
                                       for f, d in dias.items()))
    return {"fecha": max(gen), "recursos": {c: recursos.get(c, [c, "OTROS"]) for c in usados}, "dias": dias}


CREG = "https://gestornormativo.creg.gov.co/gestor/entorno/"


# Temas que Mao pidió seguir; se buscan en el epígrafe oficial
TEMAS = (
    ("Fenómeno del Niño", r"fen[oó]meno del ni[ñn]o|desabastecimiento|estrechez energ|baja hidrolog|"
                          r"confiabilidad del suministro|asegurar el abastecimiento|excedentaria"),
    ("Generación térmica", r"t[eé]rmic|cumplimiento de las obligaciones del cargo por confiabilidad|"
                           r"desviaciones de las obligaciones de energ[ií]a firme|precio de escasez|"
                           r"despacho de las plantas de generaci"),
    ("Demanda del SIN", r"demanda no atendida|participaci[oó]n( activa)? de la demanda|reducci[oó]n de la demanda|"
                        r"abastecimiento de energ|energ[ií]a(?: el[eé]ctrica)? excedentaria|excedentaria al sistema|racionamiento"),
)


CREG_DESDE = 2026  # Mao pidió conservar las de 2026 junto con las de los años siguientes


def filtrar(lista):
    """Resoluciones generales (serie 101) de esos temas, más las que modifican alguna de ellas."""
    generales = []
    for r in sorted(lista, key=lambda x: x["fecha"]):
        m = re.search(r"\b101[ -](\d{3}\w?)", r["titulo"])
        if m:
            generales.append(((m.group(1), r["fecha"][:4]), r))  # la numeración se repite entre años
    elegidas = {}
    for numero, r in generales:
        temas = [t for t, patron in TEMAS if re.search(patron, r["detalle"], re.I)]
        if re.search(r"\bmodifica", r["detalle"], re.I):
            for otro in re.findall(r"\b101[ -](\d{3}\w?) de (\d{4})", r["detalle"], re.I):
                temas += [t for t in elegidas.get(otro, {}).get("temas", []) if t not in temas]
        if temas:
            elegidas[numero] = {**r, "temas": temas}
    return sorted(elegidas.values(), key=lambda x: x["fecha"], reverse=True)


def resoluciones(previas=()):
    """Resoluciones CREG desde 2026 sobre los temas seguidos: número, epígrafe oficial y enlace."""
    req = urllib.request.Request(CREG + "novedades_regulacion_servicio_energia_electrica.html",
                                 headers={"User-Agent": "xm-mobile (consulta de novedades, una vez por hora)"})
    with urllib.request.urlopen(req, timeout=40) as r:
        pagina = r.read().decode("utf-8", "replace")

    def texto(patron, bloque):
        m = re.search(patron, bloque, re.S)
        return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split()) if m else ""

    lista, vistos = [], set()
    for b in re.split(r'(?=<div id="PU\d{8})', pagina)[1:]:
        f = re.match(r'<div id="PU(\d{4})(\d{2})(\d{2})', b)
        enlace = re.search(r'<a href="([^"]+)"', b)
        titulo = texto(r'class="id-documento">(.*?)</div>', b)
        if not (f and enlace and titulo.startswith("Resoluci")) or titulo in vistos:
            continue
        vistos.add(titulo)
        url = CREG + urllib.parse.quote(html.unescape(enlace.group(1)))
        detalle = texto(r'class="descripcion-documento">(.*?)</div>', b)
        lista.append({"fecha": "-".join(f.groups()), "titulo": titulo,
                      "detalle": detalle if detalle.startswith("Por ") else "", "url": url})
    if not lista:
        raise ValueError("no se reconoció ninguna resolución en la página")
    anio = str(CREG_DESDE) if FIN.year == CREG_DESDE else f"{CREG_DESDE} a {FIN.year}"
    # se conservan las ya guardadas por si la página de la CREG deja de listarlas
    juntas = {r["titulo"]: r for r in previas}
    juntas.update({r["titulo"]: r for r in filtrar([r for r in lista if r["fecha"] >= str(CREG_DESDE)])})
    elegidas = sorted(juntas.values(), key=lambda x: x["fecha"], reverse=True)
    return {"fecha": max(r["fecha"] for r in lista), "anio": anio, "lista": elegidas}


def main():
    previo = json.loads(SALIDA.read_text(encoding="utf-8")) if SALIDA.exists() else {}
    sin, t = previo.get("sin", {}), previo.get("tec1", {})
    exitos = 0

    def guardar(destino, nombre, funcion):
        nonlocal exitos
        try:
            valor = funcion()
            if not valor:
                raise ValueError("respuesta sin datos")
            destino[nombre] = valor
            exitos += 1
            print(f"[OK] {nombre}: {valor['fecha'] if isinstance(valor, dict) else valor[-1]}")
        except Exception as e:
            print(f"[ERROR] {nombre}: {e!r} (se conserva el dato anterior)")

    guardar(sin, "reserva", reserva)
    guardar(sin, "precio", lambda: serie_horaria("PrecBolsNaci", promedio=True))
    guardar(sin, "demanda", lambda: serie_horaria("DemaReal", divisor=1e6))
    guardar(sin, "generacion", lambda: serie_horaria("Gene", divisor=1e6))
    guardar(sin, "mezcla", mezcla)
    guardar(sin, "aportes", lambda: diario("AporEner", "Sistema", escala=1e-6))
    guardar(sin, "aportes_pct", lambda: diario("PorcApor", "Sistema", escala=100))
    guardar(sin, "escasez", lambda: diario("PrecEscaAct", "Sistema"))
    guardar(sin, "bolsa_max", lambda: maximo_horario("PrecBolsNaci"))
    # XM publica la demanda de los últimos días incompleta: se omiten esos días (no se estiman)
    g = dict(sin.get("generacion", []))
    sin["demanda"] = [[f, v] for f, v in sin.get("demanda", []) if f in g and v >= 0.85 * g[f]]
    guardar(t, "gen", lambda: por_dia("Gene", lambda x: sum(x) / 1000))
    guardar(t, "prog", lambda: por_dia("GeneProgDesp", lambda x: sum(x) / 1000, parcial=True))
    guardar(t, "disp", lambda: por_dia("DispoReal", lambda x: sum(x) / len(x) / 1000))
    guardar(t, "redesp", lambda: por_dia("GeneProgRedesp", lambda x: sum(x) / 1000, parcial=True))
    guardar(t, "oef", lambda: diario("ObligEnerFirme", "Recurso", RECURSO, escala=1e-3))
    # disponibilidad 0 en un día con generación (o sin ella publicada) es un dato que XM aún no carga
    real = dict(t.get("gen", []))
    t["disp"] = [[f, v] for f, v in t.get("disp", []) if v or real.get(f) == 0]
    # Fuera de servicio: XM declara disponibilidad 0 las 24 h. Es un dato real (no un retraso de publicación):
    # los días sin dato de generación/despacho/disponibilidad se completan con 0 solo en esos días.
    try:
        decl = {f: x for (f, _), x in pedir_recurso("DispoDeclarada", "Recurso").items() if len(x) == 24}
        fuera = sorted(f for f, x in decl.items() if not any(x))
        t["fuera"] = fuera
        print(f"[OK] fuera de servicio (declarada 0): {fuera[0] + ' a ' + fuera[-1] + ' (' + str(len(fuera)) + ' dias)' if fuera else 'ninguno'}")
        # generación real parcial en un día fuera de servicio (p. ej. 9-dic: pocas horas antes del paro): se suma tal cual
        parciales = {f: round(sum(x) / 1000, 2) for (f, _), x in pedir_recurso("Gene", "Recurso").items()
                     if f in fuera and x and len(x) < 24}
        if parciales:
            g = dict(t.get("gen", []))
            g.update(parciales)
            t["gen"] = [[f, v] for f, v in sorted(g.items())]
            print(f"[OK] generacion parcial en dias fuera de servicio: {parciales}")
        for nombre in ("gen", "prog", "redesp", "disp"):
            d = dict(t.get(nombre, []))
            for f in fuera:
                d.setdefault(f, 0.0)
            t[nombre] = [[f, v] for f, v in sorted(d.items())]
    except Exception as e:
        print(f"[ERROR] fuera de servicio: {e!r} (se conserva el dato anterior)")
    try:
        comb = combustible()
        mbtu = {f: sum(c.values()) for f, c in comb.items()}
        guardar(t, "liquido", lambda: sorted((f, round(c.get("ACPM", 0) / mbtu[f] * 100, 2))
                                             for f, c in comb.items() if mbtu[f]))
        gen = dict(t.get("gen", []))
        guardar(t, "heat", lambda: sorted((f, round(m * 1e6 / (gen[f] * 1000), 2))
                                          for f, m in mbtu.items() if m and gen.get(f)))
    except Exception as e:
        print(f"[ERROR] combustible: {e!r} (se conserva el dato anterior)")

    guardar(previo, "plantas", lambda: plantas(dict(sin.get("generacion", [])), previo.get("plantas", {})))

    if not exitos:  # sin respuesta de XM no se toca el archivo ni la hora de consulta
        print("[ERROR] XM no respondio. data.json queda como estaba.")
        sys.exit(1)
    creg = previo.get("creg", {})
    try:  # fuente distinta de XM: no cuenta para la hora de consulta a XM
        creg = {**resoluciones(creg.get("lista", [])), "consultado": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        print(f"[OK] resoluciones CREG: {creg['fecha']} ({len(creg['lista'])})")
    except Exception as e:
        print(f"[ERROR] resoluciones CREG: {e!r} (se conserva la lista anterior)")
    datos = {"generado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sin": sin, "tec1": t,
             "plantas": previo.get("plantas", {}), "creg": creg}
    SALIDA.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
