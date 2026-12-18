"""
Líneas de mercado de props de jugadores con The Odds API (v4). Módulo del robot de props: autocontenido
(solo librería estándar), lo usa actualizar_props.py con --lineas.

La llave sale SOLO de la variable de entorno ODDS_API_KEY (en GitHub, de los secrets del repo).
Nunca se escribe en el código, en el JSON ni en mensajes: los errores solo dicen el tipo y el código HTTP.

Créditos (plan gratis: 500 al mes):
  - La lista de eventos (/events) no cuesta créditos; sirve para leer cuántos quedan.
  - Odds de un evento = (mercados que regresan) × (regiones). Con 6 mercados y región us, hasta 6 por partido.
  - Antes de consultar se calcula lo necesario para TODOS los partidos elegidos; si no alcanza, no se
    consulta nada y se anota (limita con --lineas-partidos). Después de cada consulta se imprimen los
    créditos usados y restantes (headers x-requests-used / x-requests-remaining / x-requests-last).

Consenso por jugador y prop:
  - linea: mediana BAJA de las líneas de las casas (siempre es una línea que alguna casa ofrece).
  - momio_mas / momio_menos: promedio en DECIMAL de las casas con esa misma línea, pasado a americano
    (promediar americanos directo da números falsos: −110 y +100 no promedian −5).
  - prob_mas_sin_vig: promedio, entre esas casas, de la prob. del Más sin comisión (cada casa con sus dos lados).
  - casas: cuántas casas tienen esa línea.
  - player_anytime_td no tiene línea: Más = "Yes", Menos = "No" (si la casa lo da).
"""

from __future__ import annotations

import json
import os
import re
import statistics
import unicodedata
import urllib.parse
import urllib.request

# ---------------------------------------------------------------------------
# Configuración del robot (valores iniciales; --lineas-partidos limita los partidos)
# ---------------------------------------------------------------------------
VARIABLE_LLAVE = "ODDS_API_KEY"                 # nombre de la variable de entorno (la llave nunca va aquí)
MERCADOS = ("player_pass_yds", "player_pass_tds", "player_rush_yds",
            "player_receptions", "player_reception_yds", "player_anytime_td")
REGIONES = "us"

# ---------------------------------------------------------------------------
# Constantes de formato (no se calibran)
# ---------------------------------------------------------------------------
URL_BASE = "https://api.the-odds-api.com/v4"
DEPORTE = "americanfootball_nfl"
FORMATO = "american"
TIMEOUT_DESCARGA = 30
AGENTE = "nfl-modelo-props/1.0"                 # nombre genérico del cliente (sin datos personales)
# mercado de The Odds API → estadística de la calculadora (columnas del JSON); anytime TD no tiene columna
PROP_DE_MERCADO = {"player_pass_yds": "pyd", "player_pass_tds": "ptd", "player_rush_yds": "ryd",
                   "player_receptions": "rec", "player_reception_yds": "recyd", "player_anytime_td": "td"}
LADO_MAS, LADO_MENOS = ("Over", "Yes"), ("Under", "No")
COLUMNAS = ["pid", "jugador", "team", "partido", "prop", "mercado", "linea",
            "momio_mas", "momio_menos", "prob_mas_sin_vig", "casas"]
# Nombre completo en The Odds API → abreviatura de nflverse
EQUIPOS = {
    "Arizona Cardinals": "ARI", "Atlanta Falcons": "ATL", "Baltimore Ravens": "BAL", "Buffalo Bills": "BUF",
    "Carolina Panthers": "CAR", "Chicago Bears": "CHI", "Cincinnati Bengals": "CIN", "Cleveland Browns": "CLE",
    "Dallas Cowboys": "DAL", "Denver Broncos": "DEN", "Detroit Lions": "DET", "Green Bay Packers": "GB",
    "Houston Texans": "HOU", "Indianapolis Colts": "IND", "Jacksonville Jaguars": "JAX", "Kansas City Chiefs": "KC",
    "Los Angeles Rams": "LA", "Los Angeles Chargers": "LAC", "Las Vegas Raiders": "LV", "Miami Dolphins": "MIA",
    "Minnesota Vikings": "MIN", "New England Patriots": "NE", "New Orleans Saints": "NO", "New York Giants": "NYG",
    "New York Jets": "NYJ", "Philadelphia Eagles": "PHI", "Pittsburgh Steelers": "PIT", "Seattle Seahawks": "SEA",
    "San Francisco 49ers": "SF", "Tampa Bay Buccaneers": "TB", "Tennessee Titans": "TEN",
    "Washington Commanders": "WAS",
}
SUFIJOS_NOMBRE = {"jr", "sr", "ii", "iii", "iv", "v"}   # COPIA de semana_nflverse.py (vía actualizar_props.py)


# ---------------------------------------------------------------------------
# Descarga (la llave solo vive en la URL de la petición; nunca se guarda ni se imprime)
# ---------------------------------------------------------------------------
def url_eventos(llave: str) -> str:
    return f"{URL_BASE}/sports/{DEPORTE}/events?" + urllib.parse.urlencode({"apiKey": llave})


def url_odds_evento(evento_id: str, llave: str, mercados=MERCADOS, regiones: str = REGIONES) -> str:
    params = {"apiKey": llave, "regions": regiones, "markets": ",".join(mercados), "oddsFormat": FORMATO}
    return f"{URL_BASE}/sports/{DEPORTE}/events/{urllib.parse.quote(str(evento_id))}/odds?" + urllib.parse.urlencode(params)


def descargar(url: str) -> tuple:
    """(json, headers en minúsculas)."""
    req = urllib.request.Request(url, headers={"User-Agent": AGENTE})
    with urllib.request.urlopen(req, timeout=TIMEOUT_DESCARGA) as r:
        return json.loads(r.read().decode("utf-8")), {k.lower(): v for k, v in r.headers.items()}


def error_seguro(e: Exception) -> str:
    """Texto del error SIN la URL (que trae la llave): tipo y, si hay, código HTTP."""
    codigo = getattr(e, "code", None)
    return f"{type(e).__name__}{f' {codigo}' if codigo else ''}"


def creditos(headers: dict) -> dict:
    """{usados, restantes, ultimo} de los headers de The Odds API (None si no vienen)."""
    def num(clave):
        try:
            return int(float(headers.get(clave)))
        except (TypeError, ValueError):
            return None
    return {"usados": num("x-requests-used"), "restantes": num("x-requests-remaining"),
            "ultimo": num("x-requests-last")}


def costo_por_evento(mercados=MERCADOS, regiones: str = REGIONES) -> int:
    """Lo MÁS que puede costar un evento: mercados × regiones."""
    return len(mercados) * len([r for r in regiones.split(",") if r.strip()])


# ---------------------------------------------------------------------------
# Momios y consenso
# ---------------------------------------------------------------------------
def momio_decimal(momio) -> float:
    """COPIA de funciones.momio_decimal (sin la validación de −100 a +100: la casa no da esos)."""
    momio = float(momio)
    return 1 + 100 / -momio if momio < 0 else 1 + momio / 100


def americano(decimal: float) -> int:
    """Decimal → americano redondeado: 2.5 → +150, 1.909 → −110."""
    return round((decimal - 1) * 100) if decimal >= 2 else round(-100 / (decimal - 1))


def prob_sin_vig(mas, menos) -> float:
    """COPIA de funciones.quitar_comision (lado Más)."""
    pm, pn = 1 / momio_decimal(mas), 1 / momio_decimal(menos)
    return pm / (pm + pn)


def consenso(por_casa: list[dict]) -> dict:
    """por_casa: [{casa, linea, mas, menos}] de UN jugador y mercado → línea, momios, prob. y casas."""
    lineas = [c["linea"] for c in por_casa if c.get("linea") is not None]
    linea = statistics.median_low(lineas) if lineas else None
    usadas = [c for c in por_casa if c.get("linea") == linea]
    prom = lambda vals: americano(statistics.fmean(momio_decimal(v) for v in vals)) if vals else None
    probs = [prob_sin_vig(c["mas"], c["menos"]) for c in usadas
             if c.get("mas") is not None and c.get("menos") is not None]
    return {"linea": linea,
            "momio_mas": prom([c["mas"] for c in usadas if c.get("mas") is not None]),
            "momio_menos": prom([c["menos"] for c in usadas if c.get("menos") is not None]),
            "prob_mas_sin_vig": round(statistics.fmean(probs), 4) if probs else None,
            "casas": len({c["casa"] for c in usadas})}


def props_de_evento(respuesta: dict, mercados=MERCADOS) -> dict:
    """{(jugador, mercado): [{casa, linea, mas, menos}]} de la respuesta de odds de un evento."""
    juntos = {}
    for casa in (respuesta or {}).get("bookmakers") or []:
        for m in casa.get("markets") or []:
            if m.get("key") not in mercados:
                continue
            for o in m.get("outcomes") or []:
                jugador, lado = o.get("description"), o.get("name")
                if not jugador or lado not in LADO_MAS + LADO_MENOS:
                    continue
                clave = (jugador, m["key"], casa.get("key"), o.get("point"))
                d = juntos.setdefault(clave, {"casa": casa.get("key"), "linea": o.get("point"), "mas": None, "menos": None})
                d["mas" if lado in LADO_MAS else "menos"] = o.get("price")
    out = {}
    for (jugador, mercado, _, _), d in juntos.items():
        out.setdefault((jugador, mercado), []).append(d)
    return out


# ---------------------------------------------------------------------------
# Nombres: The Odds API ↔ nflverse
# ---------------------------------------------------------------------------
def normalizar_nombre(nombre) -> str:
    """COPIA de semana_nflverse.normalizar_nombre."""
    s = unicodedata.normalize("NFD", str(nombre or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower().replace(".", "").replace("'", "")
    s = re.sub(r"[^a-z ]", " ", s)
    return " ".join(p for p in s.split() if p not in SUFIJOS_NOMBRE)


def empatar(nombre: str, equipos, jugadores: dict) -> str | None:
    """player_id de nflverse para un nombre de The Odds API: primero entre los jugadores de los dos equipos
    del partido; si no, uno solo en todo el archivo con ese nombre. Ambiguo o ninguno → None."""
    n = normalizar_nombre(nombre)
    candidatos = [pid for pid, j in jugadores.items() if normalizar_nombre(j.get("n")) == n]
    del_partido = [pid for pid in candidatos if jugadores[pid].get("t") in set(equipos)]
    if len(del_partido) == 1:
        return del_partido[0]
    return candidatos[0] if len(candidatos) == 1 and not del_partido else None


def filtrar_partidos(partidos: list[dict], limitar) -> list[dict]:
    """limitar: ["KC", "LA@KC"] (equipo, o visitante@local). None o vacío = todos."""
    if not limitar:
        return list(partidos)
    fichas = [t.strip().upper() for t in limitar if t and t.strip()]
    return [p for p in partidos
            if f"{p['visitante']}@{p['local']}" in fichas or p["local"] in fichas or p["visitante"] in fichas]


# ---------------------------------------------------------------------------
# Todo junto
# ---------------------------------------------------------------------------
def obtener_lineas(partidos: list[dict], jugadores: dict, llave: str | None = None, limitar=None,
                   mercados=MERCADOS, regiones: str = REGIONES, descargar=descargar, avisar=print) -> tuple:
    """(datos para la llave lineas_mercado o None, estado en texto). Nunca lanza error.
    partidos: [{local, visitante}] de la semana pendiente (abreviaturas de nflverse)."""
    llave = llave if llave is not None else os.environ.get(VARIABLE_LLAVE)
    if not llave:
        return None, f"sin llave ({VARIABLE_LLAVE} vacía): no se consultó"
    partidos = filtrar_partidos(partidos, limitar)
    if not partidos:
        return None, "ningún partido pendiente que consultar (revisa --lineas-partidos)"
    try:
        eventos, h = descargar(url_eventos(llave))
    except Exception as e:
        return None, f"falló al pedir los eventos ({error_seguro(e)}): no se consultó"
    cred = creditos(h)
    avisar(f"The Odds API · créditos usados {cred['usados']}, restantes {cred['restantes']} (lista de eventos)")
    por_equipos = {(EQUIPOS.get(ev.get("home_team")), EQUIPOS.get(ev.get("away_team"))): ev for ev in eventos or []}
    a_consultar = [(p, por_equipos[(p["local"], p["visitante"])]) for p in partidos
                   if (p["local"], p["visitante"]) in por_equipos]
    sin_evento = [f"{p['visitante']}@{p['local']}" for p in partidos if (p["local"], p["visitante"]) not in por_equipos]
    costo = costo_por_evento(mercados, regiones)
    necesario = costo * len(a_consultar)
    if not a_consultar:
        return None, "The Odds API no trae eventos de esos partidos: no se consultó"
    if cred["restantes"] is not None and cred["restantes"] < necesario:
        return None, (f"créditos insuficientes: se necesitan hasta {necesario} ({len(a_consultar)} partidos × {costo}) "
                      f"y quedan {cred['restantes']}: no se consultó (limita con --lineas-partidos)")

    filas, sin_empate, consultados, fallas = [], set(), [], []
    for p, ev in a_consultar:
        etiqueta = f"{p['visitante']}@{p['local']}"
        try:
            resp, h = descargar(url_odds_evento(ev["id"], llave, mercados, regiones))
        except Exception as e:
            fallas.append(f"{etiqueta} ({error_seguro(e)})")
            continue
        cred = creditos(h)
        avisar(f"The Odds API · {etiqueta}: esta consulta {cred['ultimo']}, usados {cred['usados']}, "
               f"restantes {cred['restantes']}")
        consultados.append(etiqueta)
        for (nombre, mercado), casas in sorted(props_de_evento(resp, mercados).items()):
            pid = empatar(nombre, (p["local"], p["visitante"]), jugadores)
            if pid is None:
                sin_empate.add((nombre, etiqueta))
                continue
            c = consenso(casas)
            filas.append([pid, jugadores[pid].get("n"), jugadores[pid].get("t"), etiqueta, PROP_DE_MERCADO[mercado],
                          mercado, c["linea"], c["momio_mas"], c["momio_menos"], c["prob_mas_sin_vig"], c["casas"]])
    datos = {"cols": list(COLUMNAS), "filas": filas,
             "sin_empate": [{"jugador": n, "partido": e} for n, e in sorted(sin_empate)],
             "partidos_consultados": consultados, "creditos": cred,
             "mercados": list(mercados), "regiones": regiones}
    estado = (f"The Odds API: {len(consultados)} de {len(a_consultar)} partidos, {len(filas)} props, "
              f"{len(sin_empate)} jugadores sin empate; créditos usados {cred['usados']}, restantes {cred['restantes']}")
    if sin_evento:
        estado += f"; sin evento en la API: {', '.join(sin_evento)}"
    if fallas:
        estado += f"; fallaron: {', '.join(fallas)}"
    return datos, estado
