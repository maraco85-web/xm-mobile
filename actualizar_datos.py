"""Genera data.json para la app móvil. Solo librería estándar.
Uso: python actualizar_datos.py
Todo se consulta directamente en la API pública de XM. No genera valores de relleno."""
import json, sys, urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

AQUI = Path(__file__).resolve().parent
SALIDA = AQUI / "data.json"
RECURSO = "TEC1"
API = "https://servapibi.xm.com.co/"
FIN = date.today()
INI = FIN - timedelta(days=39)


def post(ruta, cuerpo):
    req = urllib.request.Request(API + ruta, data=json.dumps(cuerpo).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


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
        b = min(a + timedelta(days=29), FIN)
        cuerpo = {"MetricId": metrica, "Entity": entidad,
                  "StartDate": a.isoformat(), "EndDate": b.isoformat()}
        if entidad == "Recurso":
            cuerpo["Filter"] = [RECURSO]
        for it in post("hourly", cuerpo).get("Items", []):
            for e in it.get("HourlyEntities", []):
                v = e["Values"]
                if RECURSO not in (v.get("code"), v.get("Name")):
                    continue
                out[(it["Date"][:10], v.get("FuelType") or "")] = horas(v)
        a = b + timedelta(days=1)
    if not out:
        raise ValueError("respuesta sin datos")
    return out


def por_dia(metrica, funcion):
    return sorted((f, round(funcion(x), 2))
                  for (f, _), x in pedir_recurso(metrica, "Recurso").items() if len(x) == 24)


def combustible():
    dias = defaultdict(lambda: defaultdict(float))
    for (f, comb), x in pedir_recurso("ConsCombustibleMBTU", "Combustible").items():
        dias[f][comb] += sum(x)
    return dias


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
    # XM publica la demanda de los últimos días incompleta: se omiten esos días (no se estiman)
    g = dict(sin.get("generacion", []))
    sin["demanda"] = [[f, v] for f, v in sin.get("demanda", []) if f in g and v >= 0.85 * g[f]]
    guardar(t, "gen", lambda: por_dia("Gene", lambda x: sum(x) / 1000))
    guardar(t, "prog", lambda: por_dia("GeneProgDesp", lambda x: sum(x) / 1000))
    guardar(t, "disp", lambda: por_dia("DispoReal", lambda x: sum(x) / len(x) / 1000))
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

    if not exitos:  # sin respuesta de XM no se toca el archivo ni la hora de consulta
        print("[ERROR] XM no respondio. data.json queda como estaba.")
        sys.exit(1)
    datos = {"generado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sin": sin, "tec1": t}
    SALIDA.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
