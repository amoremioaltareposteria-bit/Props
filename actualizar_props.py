"""
Genera props_jugadores.json para la calculadora de props (repo de GitHub Pages "props").

Es la versión INDEPENDIENTE de exportar_props.py del proyecto NFL_Modelo: mismo formato, misma regla
de QB titular (el del partido más reciente) y la misma regla de 3 semanas para RB/WR/TE, pero no usa
config.py, datos_nfl.py, ajustes.py ni la caché: descarga de nflverse directo (nflreadpy) y el clima
de Open-Meteo (urllib, sin llave). Todo lo que viene del proyecto está COPIADO aquí, con un comentario
"COPIA DE ..." para mantenerlo sincronizado; tests/test_actualizar_props.py del proyecto avisa si dejan
de coincidir.

Ajustes de la semana (17 dic 2026, llave nueva "ajustes_semana" del JSON; las demás llaves no cambian):
  - QB1 de la semana (depth chart de nflverse) y bajas del reporte oficial de lesionados de esa semana,
    con la misma regla de semana_nflverse.py / exportar_props.py (cambian los titulares del JSON).
  - Clima: pronóstico de Open-Meteo a la hora del kickoff, con la lógica de analisis/clima_pronostico.py
    (estadios en estadios.csv junto a este archivo) y los factores de v1_clima (config.AJUSTES["clima"]).
    Los factores NO se aplican a los juegos históricos: van por prop en "ajustes_semana" para que la
    calculadora los multiplique.
  - Si una fuente de ajustes falla (nflverse depth charts / lesionados, Open-Meteo, estadios.csv), el
    robot NO se cae: sigue sin ese ajuste y lo anota en ajustes_semana.fuentes y en la columna nota.
    Si fallan las estadísticas o el calendario (sin ellos no hay nada que publicar), sí se detiene y el
    JSON publicado se queda como estaba.

Uso:
    python actualizar_props.py                      # escribe props_jugadores.json en la carpeta actual
    python actualizar_props.py --salida otro.json
    python actualizar_props.py --temporadas 2       # la actual y la anterior
    python actualizar_props.py --forzar             # escribe aunque solo cambie la hora
    python actualizar_props.py --semana 16          # ajustes de la semana 16 (por defecto, la actual)
    python actualizar_props.py --sin-semana-nflverse --sin-clima   # el JSON de antes, sin ajustes
    python actualizar_props.py --lineas                            # + líneas de The Odds API (gasta créditos)
    python actualizar_props.py --lineas --lineas-partidos KC,LA@SF # solo esos partidos
    python actualizar_props.py --lineas --lineas-antes-del-domingo # solo jueves/viernes/sábado (miércoles)

Líneas de mercado (18 dic, lineas_mercado.py, llave en la variable de entorno ODDS_API_KEY): llave nueva
"lineas_mercado". Sin --lineas no se consulta, y si el JSON anterior trae líneas de la MISMA semana se
conservan. Si la API falla o no hay llave, el JSON queda igual que sin líneas y se anota en fuentes.
--lineas-antes-del-domingo (22 dic, corrida del miércoles): solo los partidos pendientes de la semana que se
juegan ANTES de su domingo (jueves, viernes, sábado, Navidad), para cuidar los créditos; si no hay, no consulta.

Si el JSON nuevo es igual al que ya existe (sin contar la llave "generado"), NO se reescribe:
así GitHub Actions solo hace commit cuando hay datos nuevos (el pronóstico del clima cambia seguido).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lineas_mercado                     # noqa: E402  (módulo del robot, junto a este archivo; no es del proyecto)

# ---------------------------------------------------------------------------
# Configuración (valores iniciales; los argumentos de terminal los cambian).
# Son COPIA de config.py del proyecto; tests/test_actualizar_props.py avisa si dejan de coincidir.
# ---------------------------------------------------------------------------
TEMPORADAS = 3                          # = config.TEMPORADAS_PROPS: la actual y las 2 anteriores
SALIDA = "props_jugadores.json"         # junto a index.html en el repo de GitHub Pages
TITULARES = {                           # = config.TITULARES (regla de ajustes.titulares_de_equipo)
    "ultimas_semanas": 3,
    "qb_ultimas_semanas": 1,
    "qb": ("QB", "attempts", 1),
    "otros": [("RB", "carries", 2), ("WR", "targets", 3), ("TE", "targets", 1)],
}
ESTATUS_BAJA = {"Out", "Doubtful", "Injured Reserve", "Suspension"}   # = config.ESTATUS_BAJA
DIAS_MAX_DEPTH = 10                     # = config.SEMANA_NFLVERSE["dias_max_depth"]
MAX_DIAS_REPORTE_LESIONES = 3           # = config.MAX_DIAS_REPORTE_LESIONES
UMBRAL_PROB_LLUVIA = 60                 # = config.UMBRAL_PROB_LLUVIA (% de prob. de precipitación → lluvia = 1)
DIAS_PRONOSTICO = 16                    # = config.DIAS_PRONOSTICO
CLIMA = {                               # = config.AJUSTES["clima"] (los factores de v1_clima)
    "lluvia_factor_puntos": 0.8755,
    "lluvia_factor_yardas_pase": 0.8629,
    "lluvia_factor_intentos_pase": 0.9330,
    "lluvia_factor_acarreos": 1.0698,
    "viento_umbral_mph": 15,            # escalón: viento ≥ esto → puntos × viento_factor_puntos
    "viento_factor_puntos": 0.9487,
}
ESTADIOS = Path(__file__).resolve().parent / "estadios.csv"   # COPIA de datos/estadios.csv (config.RUTA_ESTADIOS)

# ---------------------------------------------------------------------------
# Constantes de formato (no se calibran; iguales a exportar_props.py)
# ---------------------------------------------------------------------------
TIPO_PARTIDO = "REG"                       # temporada regular en nflverse
LLAVE_HORA = "generado"                    # la única llave que cambia en cada corrida
ZONA_MEXICO = "America/Mexico_City"
ZONA_NFLVERSE = "America/New_York"         # gameday/gametime del calendario vienen en hora del Este
POSICIONES_PROPS = ("QB", "RB", "WR", "TE")

COLUMNAS_SALIDA = ["pid", "season", "week", "team", "opp", "cmp", "att", "pyd", "ptd", "int",
                   "car", "ryd", "rtd", "tgt", "rec", "recyd", "rectd"]
COLUMNAS_TEXTO = {"pid", "team", "opp"}
COLUMNAS_JUGADAS = ("att", "car", "tgt", "rec")

# nombre corto → columnas posibles en nflreadpy (nflverse cambia nombres entre versiones)
CANDIDATOS = {
    "pid": ("player_id", "gsis_id"),
    "nombre": ("player_display_name", "player_name"),
    "posicion": ("position",),
    "season": ("season",),
    "week": ("week",),
    "season_type": ("season_type",),
    "team": ("team", "recent_team"),
    "opp": ("opponent_team", "opponent"),
    "cmp": ("completions",),
    "att": ("attempts", "passing_attempts"),
    "pyd": ("passing_yards",),
    "ptd": ("passing_tds",),
    "int": ("passing_interceptions", "interceptions"),
    "car": ("carries", "rushing_attempts"),
    "ryd": ("rushing_yards",),
    "rtd": ("rushing_tds",),
    "tgt": ("targets",),
    "rec": ("receptions",),
    "recyd": ("receiving_yards",),
    "rectd": ("receiving_tds",),
}

# ---- COPIA de semana_nflverse.py (constantes de formato) ----
POSICION_QB = "QB"
FORMACION_OFENSIVA = "Offense"
SUFIJOS_NOMBRE = {"jr", "sr", "ii", "iii", "iv", "v"}
CANDIDATOS_LESIONES = {
    "equipo": ("team",),
    "semana": ("week",),
    "tipo": ("game_type", "season_type"),
    "nombre": ("full_name", "player_name"),
    "pid": ("gsis_id", "player_id"),
    "estatus": ("report_status",),
}
OBLIGATORIAS_LESIONES = ("equipo", "semana", "nombre", "estatus")
CANDIDATOS_DEPTH = {
    "equipo": ("team", "club_code"),
    "nombre": ("player_name", "full_name"),
    "pid": ("gsis_id",),
    "posicion": ("pos_abb", "depth_position", "position"),
    "rango": ("pos_rank", "depth_team"),
    "semana": ("week",),
    "fecha": ("dt",),
    "formacion": ("formation",),
}
OBLIGATORIAS_DEPTH = ("equipo", "nombre", "posicion", "rango")
# Fecha de cada registro del reporte de lesionados (vigencia y aviso de reporte viejo)
CANDIDATOS_FECHA_REPORTE = ("date_modified", "last_modified")    # = semana_nflverse.CANDIDATOS_FECHA_REPORTE
# Un registro del reporte con fecha de más de estos días ANTES del partido no está vigente (bajas_reporte)
DIAS_VIGENCIA_REPORTE = 7               # = config.SEMANA_NFLVERSE["dias_vigencia_reporte"]

# ---- COPIA de analisis/clima_pronostico.py (constantes de formato) ----
URL_OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
VARIABLES_HORARIAS = ("precipitation_probability", "precipitation", "temperature_2m", "wind_speed_10m")
TIMEOUT_DESCARGA = 30
AGENTE = "nfl-modelo-clima/1.0"                     # nombre genérico del cliente (sin datos personales)
SEDE_NEUTRAL = "Neutral"
MAPA_TECHO = {"abierto": "outdoors", "cerrado": "dome", "retractil": "closed"}
FUENTE_CLIMA = "Open-Meteo (pronóstico)"            # = clima_pronostico.FUENTE

# ---- Solo del robot: qué factor de clima le toca a cada prop y qué props salen por posición ----
# Lluvia: yardas de pase, intentos de pase, acarreos y puntos (las TD); viento ≥ 15 mph: solo puntos.
FACTOR_DE_PROP = {"pyd": "yardas_pase", "att": "intentos_pase", "car": "acarreos",
                  "ptd": "puntos", "rtd": "puntos", "rectd": "puntos"}
PROPS_POR_POSICION = {"QB": ("att", "cmp", "pyd", "ptd", "int", "car", "ryd"),
                      "RB": ("car", "ryd", "rtd", "tgt", "rec", "recyd"),
                      "WR": ("tgt", "rec", "recyd", "rectd"),
                      "TE": ("tgt", "rec", "recyd", "rectd")}
LLAVE_LINEAS = "lineas_mercado"          # líneas de The Odds API (lineas_mercado.py), solo con --lineas
DIA_DOMINGO = 6                          # date.weekday(): lunes 0 … domingo 6 (formato, no se calibra)
LLAVE_AJUSTES = "ajustes_semana"
# 18 dic: clima_aplicado y qb_cambio son verdadero/falso (los lee index.html); los textos van en
# clima_detalle y nota. qb_semana / jugador_fuera / companero_fuera quedan vacíos ("") cuando no aplica.
# jugador_fuera = ESE jugador en el reporte vigente ("Nombre · Out · reporte AAAA-MM-DD");
# companero_fuera = titulares del equipo (regla de siempre) que están fuera, sin contarlo a él.
COLUMNAS_AJUSTES = ["pid", "jugador", "posicion", "team", "opp", "semana", "prop",
                    "qb_semana", "qb_cambio", "jugador_fuera", "companero_fuera",
                    "clima_aplicado", "factor_clima", "clima_detalle", "nota"]


# ===========================================================================
# Limpieza de estadísticas (igual que exportar_props.py)
# ===========================================================================

def detectar_columnas(columnas) -> dict:
    presentes = set(columnas)
    mapa, faltan = {}, []
    for corto, candidatos in CANDIDATOS.items():
        hay = [c for c in candidatos if c in presentes]
        if hay:
            mapa[corto] = hay
        else:
            faltan.append(f"{corto} ({' / '.join(candidatos)})")
    if faltan:
        raise ValueError("a las estadísticas de nflreadpy les faltan columnas: " + ", ".join(faltan))
    return mapa


def normalizar(stats: pl.DataFrame) -> pl.DataFrame:
    mapa = detectar_columnas(stats.columns)
    expr = []
    for corto, origen in mapa.items():
        col = pl.coalesce([pl.col(c) for c in origen]) if len(origen) > 1 else pl.col(origen[0])
        if corto in ("season", "week"):
            col = col.cast(pl.Int64)
        elif corto in COLUMNAS_SALIDA and corto not in COLUMNAS_TEXTO:
            col = col.cast(pl.Float64).fill_null(0).round(0).cast(pl.Int64)
        else:
            col = col.cast(pl.Utf8)
        expr.append(col.alias(corto))
    return stats.select(expr)


def filtrar_juegos(norm: pl.DataFrame) -> pl.DataFrame:
    jugadas = pl.sum_horizontal([pl.col(c) for c in COLUMNAS_JUGADAS])
    return (norm.filter((pl.col("season_type") == TIPO_PARTIDO)
                        & pl.col("posicion").is_in(POSICIONES_PROPS)
                        & pl.col("pid").is_not_null()
                        & (jugadas > 0))
            .sort(["season", "week", "pid"]))


def temporadas_props(temporada_actual: int, n: int) -> list[int]:
    if n < 1:
        raise ValueError("--temporadas debe ser 1 o más")
    return list(range(temporada_actual - n + 1, temporada_actual + 1))


# ===========================================================================
# Calendario
# ===========================================================================

def semana_actual(cal: pl.DataFrame) -> int | None:
    """La semana con partidos pendientes (es la que usa el robot en GitHub, sin --semana):
    la semana más baja que tenga algún partido de temporada regular SIN marcador. Así, si la semana
    actual aún tiene partidos por jugarse, es esa; si ya se jugaron todos, la siguiente. Sin pendientes
    (temporada regular terminada): la última semana. Ojo: un partido viejo pospuesto y sin marcador
    haría que regrese esa semana vieja."""
    reg = cal.filter(pl.col("game_type") == TIPO_PARTIDO)
    if reg.height == 0:
        return None
    pendientes = reg.filter(pl.col("home_score").is_null())
    if pendientes.height:
        return int(pendientes["week"].min())
    return int(reg["week"].max())


def fecha_partido(gameday, gametime) -> str | None:
    if not gameday:
        return None
    dia = str(gameday)[:10]
    if not gametime:
        return dia
    inicio = datetime.strptime(f"{dia} {str(gametime)[:5]}", "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(ZONA_NFLVERSE))
    return inicio.astimezone(ZoneInfo(ZONA_MEXICO)).isoformat(timespec="seconds")


def partidos_proximos(cal: pl.DataFrame, semana: int | None) -> list[dict]:
    if semana is None:
        return []
    reg = (cal.filter((pl.col("game_type") == TIPO_PARTIDO) & pl.col("week").is_in([semana, semana + 1]))
           .sort(["week", "gameday", "gametime", "home_team"], nulls_last=True))
    return [{"semana": int(p["week"]), "local": p["home_team"], "visitante": p["away_team"],
             "fecha": fecha_partido(p.get("gameday"), p.get("gametime"))} for p in reg.to_dicts()]


# ===========================================================================
# COPIA de semana_nflverse.py: QB1 de la semana (depth chart) y bajas del reporte oficial
# (normalizar_nombre, _mapa, qb_semana, bajas_reporte, semana_para_props). Si cambias allá, cambia aquí.
# ===========================================================================

def normalizar_nombre(nombre) -> str:
    """'Kenneth Walker III' → 'kenneth walker'; 'D.J. Moore' → 'dj moore'."""
    s = unicodedata.normalize("NFD", str(nombre or ""))
    s = "".join(c for c in s if unicodedata.category(c) != "Mn").lower().replace(".", "").replace("'", "")
    s = re.sub(r"[^a-z ]", " ", s)
    return " ".join(p for p in s.split() if p not in SUFIJOS_NOMBRE)


def _mapa(df: pl.DataFrame, candidatos: dict, obligatorias, que: str) -> dict:
    mapa = {}
    for corto, opciones in candidatos.items():
        hay = [c for c in opciones if c in df.columns]
        if hay:
            mapa[corto] = hay[0]
    faltan = [c for c in obligatorias if c not in mapa]
    if faltan:
        raise ValueError(f"a {que} de nflverse le faltan columnas: "
                         + ", ".join(f"{c} ({' / '.join(candidatos[c])})" for c in faltan))
    return mapa


def qb_semana(depth: pl.DataFrame | None, equipo: str, semana, fecha_partido=None,
              dias_max: int = DIAS_MAX_DEPTH) -> dict | None:
    """QB1 del depth chart de ESA semana: {nombre, pid, rango}, o None si no hay depth chart que sirva."""
    if depth is None or depth.height == 0:
        return None
    m = _mapa(depth, CANDIDATOS_DEPTH, OBLIGATORIAS_DEPTH, "los depth charts")
    df = depth.filter((pl.col(m["equipo"]) == equipo) & (pl.col(m["posicion"]) == POSICION_QB))
    if "formacion" in m:
        df = df.filter(pl.col(m["formacion"]).is_null() | (pl.col(m["formacion"]) == FORMACION_OFENSIVA))
    con_semana = "semana" in m and df.filter(pl.col(m["semana"]).is_not_null()).height > 0
    if con_semana:
        if semana is None:
            return None
        df = df.filter(pl.col(m["semana"]).cast(pl.Int64, strict=False) == int(semana))
    elif "fecha" in m:
        df = df.with_columns(pl.col(m["fecha"]).cast(pl.Utf8).str.slice(0, 10).alias("_dia"))
        if fecha_partido:
            fin = str(fecha_partido)[:10]
            ini = (date.fromisoformat(fin) - timedelta(days=dias_max)).isoformat()
            df = df.filter((pl.col("_dia") <= fin) & (pl.col("_dia") >= ini))
        if df.height == 0:
            return None
        df = df.filter(pl.col("_dia") == df["_dia"].max())
    else:
        return None
    rango = pl.col(m["rango"]).cast(pl.Utf8).str.extract(r"(\d+)").cast(pl.Int64, strict=False)
    df = df.with_columns(rango.alias("_rango")).filter(pl.col("_rango").is_not_null()).sort("_rango")
    if df.height == 0:
        return None
    r = df.row(0, named=True)
    return {"nombre": r[m["nombre"]], "pid": r[m["pid"]] if "pid" in m else None, "rango": r["_rango"]}


def bajas_reporte(lesiones: pl.DataFrame | None, equipo: str, semana, fecha_partido=None,
                  dias_vigencia: int = DIAS_VIGENCIA_REPORTE) -> tuple[list[dict] | None, list[str]]:
    """COPIA de semana_nflverse.bajas_reporte (el proyecto es la fuente; tests/test_robot_ajustes.py revisa que
    den lo mismo). Bajas VIGENTES del equipo en el reporte de ESA semana, con estatus y fecha:
      1) si un jugador tiene varios registros en la semana, manda el MÁS RECIENTE: si lo pasaron de Out a
         Questionable, ya no es baja;
      2) un registro con fecha de más de `dias_vigencia` días antes del partido no está vigente (un registro
         viejo que se quedó pegado, como el de Darnold del 13 nov por costillas).
    Regresa (bajas, descartados): bajas = [{nombre, pid, estatus, fecha}] o None si nflverse no trae esa
    semana; descartados = textos de las bajas que no se cuentan por viejas (van a los avisos)."""
    if lesiones is None or lesiones.height == 0 or semana is None:
        return None, []
    m = _mapa(lesiones, CANDIDATOS_LESIONES, OBLIGATORIAS_LESIONES, "los lesionados")
    col_f = next((c for c in CANDIDATOS_FECHA_REPORTE if c in lesiones.columns), None)
    df = lesiones
    if "tipo" in m:
        df = df.filter(pl.col(m["tipo"]) == TIPO_PARTIDO)
    df = df.filter(pl.col(m["semana"]).cast(pl.Int64, strict=False) == int(semana))
    if df.height == 0:
        return None, []
    orden = pl.col(col_f).cast(pl.Utf8) if col_f else pl.lit(None, dtype=pl.Utf8)
    nombre = pl.col(m["nombre"]).cast(pl.Utf8)
    llave = pl.coalesce([pl.col(m["pid"]).cast(pl.Utf8), nombre]) if "pid" in m else nombre
    df = (df.filter(pl.col(m["equipo"]) == equipo)
            .with_columns(orden.alias("_orden"), orden.str.slice(0, 10).alias("_fecha"), llave.alias("_llave"))
            .sort("_orden", nulls_last=False, maintain_order=True)          # sin fecha primero, la más nueva al final
            .unique("_llave", keep="last", maintain_order=True)             # regla 1: el registro más reciente
            .filter(pl.col(m["estatus"]).is_in(sorted(ESTATUS_BAJA))))
    dia = str(fecha_partido or "")[:10]
    try:
        limite = (date.fromisoformat(dia) - timedelta(days=dias_vigencia)).isoformat()
    except ValueError:
        limite = None                                                       # sin fecha del partido: sin regla 2
    bajas, descartados = [], []
    for r in df.to_dicts():
        j = {"nombre": r[m["nombre"]], "pid": r[m["pid"]] if "pid" in m else None,
             "estatus": r[m["estatus"]], "fecha": r["_fecha"]}
        if limite and j["fecha"] and j["fecha"] < limite:                   # regla 2: registro viejo
            descartados.append(f"{j['nombre']} ({equipo}, {j['estatus']}, reporte del {j['fecha']})")
        else:
            bajas.append(j)
    return bajas, descartados


def semana_para_props(depth, lesiones, partidos: list[dict], semana,
                      dias_max: int = DIAS_MAX_DEPTH, dias_vigencia: int = DIAS_VIGENCIA_REPORTE) -> tuple[dict, list]:
    """COPIA de semana_nflverse.semana_para_props: {EQUIPO: {"qb", "hay_reporte", "fuera_pids", "fuera_nombres",
    "fuera_detalle"}} de los equipos de `semana` y avisos. Lo único extra del robot: las bajas pasan además por
    bajas_vigentes (regreso estimado; hoy no descarta a nadie porque nflverse no trae esa columna)."""
    out, sin_depth, sin_reporte, descartados = {}, [], [], []
    for p in partidos:
        if p.get("semana") != semana:
            continue
        fecha = str(p.get("fecha") or "")[:10] or None
        for eq in (p["local"], p["visitante"]):
            qb1 = qb_semana(depth, eq, semana, fecha, dias_max)
            fuera, viejos = bajas_reporte(lesiones, eq, semana, fecha, dias_vigencia)
            descartados += viejos
            if qb1 is None:
                sin_depth.append(eq)
            if fuera is None:
                sin_reporte.append(eq)
            else:
                fuera = bajas_vigentes(fuera, fecha)
            out[eq] = {"qb": qb1, "hay_reporte": fuera is not None,
                       "fuera_pids": {j["pid"] for j in fuera or [] if j.get("pid")},
                       "fuera_nombres": {normalizar_nombre(j["nombre"]) for j in fuera or []},
                       "fuera_detalle": list(fuera or [])}
    avisos = []
    if descartados:
        avisos.append(f"AVISO: no se cuentan como baja (su registro es de más de {dias_vigencia} días antes del "
                      f"partido): {', '.join(descartados)}.")
    if sin_depth:
        avisos.append(f"AVISO: nflverse no trae depth chart de la semana {semana} de {', '.join(sorted(sin_depth))}: "
                      "su QB titular sale de la regla de siempre (el del último partido).")
    if sin_reporte:
        avisos.append(f"AVISO: nflverse no trae el reporte de lesionados de la semana {semana} de "
                      f"{', '.join(sorted(sin_reporte))}: sus titulares no se filtran por bajas.")
    return out, avisos


# ===========================================================================
# COPIA de ajustes.py: estatus_vigentes y aviso_reporte_viejo (adaptadas al reporte de nflverse).
# ===========================================================================

def estatus_vigentes(filas_lesiones, fecha_partido) -> tuple[dict, list]:
    """COPIA de ajustes.estatus_vigentes: {jugador: estatus} que SIGUE vigente para el partido y los
    descartados. Una baja con regreso_estimado ANTES del día del partido ya no cuenta (caso Josh Jacobs)."""
    dia = str(fecha_partido or "")[:10]
    vigentes, descartados = {}, []
    for r in filas_lesiones:
        regreso = str(r.get("regreso_estimado") or "")[:10]
        if dia and regreso and r.get("estatus") in ESTATUS_BAJA and regreso < dia:
            descartados.append(f"{r['jugador']} ({r['estatus']}, regreso estimado {regreso})")
            continue
        vigentes[r["jugador"]] = r.get("estatus")
    return vigentes, descartados


def bajas_vigentes(fuera: list[dict], fecha_partido) -> list[dict]:
    """Solo del robot: pasa las bajas de bajas_reporte por estatus_vigentes. El reporte semanal de nflverse
    no trae regreso estimado, así que hoy no descarta a nadie; la regla queda lista si algún día lo trae
    (columna regreso_estimado en las filas)."""
    filas = [{"jugador": j["nombre"], "estatus": j["estatus"], "regreso_estimado": j.get("regreso_estimado")}
             for j in fuera]
    vigentes, _ = estatus_vigentes(filas, fecha_partido)
    return [j for j in fuera if j["nombre"] in vigentes]


def aviso_reporte_viejo(filas_lesiones, hoy, max_dias: int = MAX_DIAS_REPORTE_LESIONES) -> str | None:
    """COPIA de ajustes.aviso_reporte_viejo (mismo cálculo; el texto dice nflverse en vez del cuaderno):
    aviso si la fecha más reciente del reporte (fecha_consulta 'AAAA-MM-DD…') tiene más de max_dias días."""
    fechas = [str(r.get("fecha_consulta") or "")[:10] for r in filas_lesiones]
    fechas = [f for f in fechas if len(f) == 10]
    if not fechas:
        return None
    ultima = date.fromisoformat(max(fechas))
    dias = (hoy - ultima).days
    if dias <= max_dias:
        return None
    return (f"AVISO: el reporte de lesionados de nflverse es del {ultima.isoformat()} ({dias} días): puede marcar "
            "fuera a jugadores que ya regresaron. Revisa el reporte oficial antes de usar las props.")


def filas_reporte_semana(lesiones: pl.DataFrame | None, semana) -> list[dict]:
    """Solo del robot: [{fecha_consulta}] del reporte de ESA semana (date_modified) para aviso_reporte_viejo."""
    if lesiones is None or semana is None:
        return []
    col = next((c for c in CANDIDATOS_FECHA_REPORTE if c in lesiones.columns), None)
    if col is None or "week" not in lesiones.columns:
        return []
    df = lesiones.filter(pl.col("week").cast(pl.Int64, strict=False) == int(semana))
    return [{"fecha_consulta": str(v)} for v in df[col].drop_nulls().to_list()]


# ===========================================================================
# COPIA de analisis/clima_pronostico.py: estadios y pronóstico de Open-Meteo
# (leer_estadios, url_pronostico, descargar_json, hora_kickoff, valores_a_la_hora, fila_clima).
# ===========================================================================

def leer_estadios(ruta) -> dict:
    """{equipo: {estadio, latitud, longitud, techo}}. El robot además ignora las líneas que empiezan con
    '#' (comentarios, ej. BUF pendiente de verificar)."""
    lineas = [l for l in Path(ruta).read_text(encoding="utf-8-sig").splitlines() if not l.lstrip().startswith("#")]
    out = {}
    for f in csv.DictReader(lineas):
        techo = (f.get("techo") or "").strip().lower()
        if techo not in MAPA_TECHO:
            raise ValueError(f"{ruta}: techo '{techo}' de {f.get('equipo')} no es {' / '.join(MAPA_TECHO)}")
        out[f["equipo"].strip().upper()] = {"estadio": f["estadio"].strip(), "latitud": float(f["latitud"]),
                                            "longitud": float(f["longitud"]), "techo": techo}
    return out


def url_pronostico(latitud: float, longitud: float, dias: int = DIAS_PRONOSTICO) -> str:
    params = {"latitude": f"{latitud:.4f}", "longitude": f"{longitud:.4f}",
              "hourly": ",".join(VARIABLES_HORARIAS), "temperature_unit": "fahrenheit",
              "wind_speed_unit": "mph", "precipitation_unit": "mm", "timezone": ZONA_NFLVERSE,
              "forecast_days": dias}
    return f"{URL_OPEN_METEO}?{urllib.parse.urlencode(params)}"


def descargar_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": AGENTE})
    with urllib.request.urlopen(req, timeout=TIMEOUT_DESCARGA) as r:
        return json.loads(r.read().decode("utf-8"))


def hora_kickoff(gameday, gametime) -> str | None:
    if not gameday or not gametime:
        return None
    return f"{str(gameday)[:10]}T{str(gametime)[:2]}:00"


def valores_a_la_hora(respuesta: dict, hora: str | None) -> dict | None:
    horaria = (respuesta or {}).get("hourly") or {}
    horas = horaria.get("time") or []
    if hora is None or hora not in horas:
        return None
    i = horas.index(hora)
    dato = lambda clave: (horaria.get(clave) or [None] * len(horas))[i]
    return {"prob": dato("precipitation_probability"), "precip": dato("precipitation"),
            "temp": dato("temperature_2m"), "viento": dato("wind_speed_10m")}


def _r(x, d=0):
    return None if x is None else round(float(x), d)


def fila_clima(partido: dict, estadio: dict | None, obtener=descargar_json,
               umbral: float = UMBRAL_PROB_LLUVIA) -> dict:
    """Clima de un partido de nflverse (home_team, away_team, gameday, gametime, location)."""
    local, visitante = partido["home_team"], partido["away_team"]
    hora = hora_kickoff(partido.get("gameday"), partido.get("gametime"))
    base = {"visitante": visitante, "local": local, "kickoff_et": hora or "", "fuente": ""}
    if partido.get("location") == SEDE_NEUTRAL:
        return {**base, "nota": "sede neutral: el estadio no es el del local; captura el clima a mano"}
    if estadio is None:
        return {**base, "nota": f"{local} no está en estadios.csv; captura el clima a mano"}
    base["estadio"] = estadio["estadio"]
    techo = MAPA_TECHO[estadio["techo"]]
    if estadio["techo"] == "cerrado":
        return {**base, "lluvia": 0, "techo": techo, "nota": "techo cerrado: sin ajuste de clima"}
    if estadio["techo"] == "retractil":
        return {**base, "lluvia": 0, "techo": techo,
                "nota": "techo retráctil: se asume cerrado (sin ajuste); si abre, pon techo open y captura el clima"}
    v = valores_a_la_hora(obtener(url_pronostico(estadio["latitud"], estadio["longitud"])), hora)
    if v is None or v["prob"] is None:
        return {**base, "techo": techo,
                "nota": "sin pronóstico para la hora del kickoff (muy lejos o sin hora): captúralo a mano"}
    return {**base, "techo": techo, "lluvia": 1 if v["prob"] >= umbral else 0,
            "viento_mph": _r(v["viento"]), "temp_f": _r(v["temp"]), "prob_precip_pct": _r(v["prob"]),
            "precip_mm": _r(v["precip"], 1), "fuente": FUENTE_CLIMA,
            "nota": f"pronóstico (lluvia = 1 si prob. ≥ {umbral:g}%): confirmar al kickoff"}


# ===========================================================================
# Solo del robot: factores de clima por prop (factores de v1_clima = config.AJUSTES["clima"])
# ===========================================================================

def factores_clima(fila: dict, cfg: dict = CLIMA) -> tuple[dict, bool, str]:
    """({yardas_pase, intentos_pase, acarreos, puntos}, se_aplicó, descripción) de un partido.
    Lluvia (prob. ≥ umbral): los 4 factores de lluvia. Viento ≥ viento_umbral_mph: puntos × viento_factor.
    Sin pronóstico, techo cerrado o retráctil, sede neutral: todo 1.0 y la nota de fila_clima."""
    f = {"yardas_pase": 1.0, "intentos_pase": 1.0, "acarreos": 1.0, "puntos": 1.0}
    if fila.get("fuente") != FUENTE_CLIMA:
        return f, False, fila.get("nota") or "sin clima"
    partes = []
    if fila.get("lluvia") == 1:
        f["yardas_pase"] *= cfg["lluvia_factor_yardas_pase"]
        f["intentos_pase"] *= cfg["lluvia_factor_intentos_pase"]
        f["acarreos"] *= cfg["lluvia_factor_acarreos"]
        f["puntos"] *= cfg["lluvia_factor_puntos"]
        partes.append(f"lluvia (prob. {fila.get('prob_precip_pct'):g}%)")
    viento = fila.get("viento_mph")
    if viento is not None and viento >= cfg["viento_umbral_mph"]:
        f["puntos"] *= cfg["viento_factor_puntos"]
        partes.append(f"viento {viento:g} mph")
    if not partes:
        return f, False, (f"sin ajuste (prob. lluvia {fila.get('prob_precip_pct'):g}%, "
                          f"viento {viento if viento is not None else '—'} mph)")
    return f, True, " + ".join(partes) + " (pronóstico; confirmar al kickoff)"


def clima_de_la_semana(cal: pl.DataFrame, semana, ruta_estadios=ESTADIOS, obtener=descargar_json,
                       umbral: float = UMBRAL_PROB_LLUVIA) -> tuple[dict, str]:
    """({EQUIPO: (factores, aplicado, descripción)} de los dos equipos de cada partido de la semana, estado).
    Nada de esto tumba al robot: un partido sin pronóstico queda con factores 1.0 y la razón."""
    try:
        estadios = leer_estadios(ruta_estadios)
    except Exception as e:
        return {}, f"falló ({type(e).__name__}: no pude leer {Path(ruta_estadios).name}): sin ajuste de clima"
    partidos = cal.filter((pl.col("game_type") == TIPO_PARTIDO) & (pl.col("week") == semana)).to_dicts()
    out, fallas = {}, 0
    for p in partidos:
        try:
            fila = fila_clima(p, estadios.get(p["home_team"]), obtener, umbral)
        except Exception as e:
            fallas += 1
            fila = {"nota": f"Open-Meteo falló ({type(e).__name__}): sin ajuste de clima"}
        clima = factores_clima(fila)
        out[p["home_team"]] = out[p["away_team"]] = clima
    estado = f"Open-Meteo: {len(partidos) - fallas} de {len(partidos)} partidos sin error"
    if fallas:
        estado += f"; {fallas} fallaron (sin ajuste de clima en esos partidos)"
    return out, estado


# ===========================================================================
# Titulares y jugadores
# ===========================================================================

def titulares_de_equipo(stats: pl.DataFrame, equipo: str, titulares: dict | None = None):
    """Copia de ajustes.titulares_de_equipo: (qb, [otros]) por NOMBRE, por uso en las últimas
    TITULARES["ultimas_semanas"] semanas jugadas del equipo."""
    t = titulares or TITULARES
    df = stats.filter(pl.col("team") == equipo)
    if len(df) == 0:
        return None, []
    semanas = sorted(df["week"].unique().to_list())

    def top(pos, col, n, ventana):
        agg = df.filter(pl.col("week").is_in(semanas[-ventana:])).group_by(["player_display_name", "position"]).agg(
            pl.col("attempts").sum(), pl.col("carries").sum(), pl.col("targets").sum())
        return agg.filter(pl.col("position") == pos).sort(col, descending=True).head(n)["player_display_name"].to_list()
    # QB: su propia ventana (qb_ultimas_semanas; si la config no la trae, ultimas_semanas)
    qb = (top(*t["qb"], t.get("qb_ultimas_semanas", t["ultimas_semanas"])) or [None])[0]
    otros = [n for pos, col, cuantos in t["otros"] for n in top(pos, col, cuantos, t["ultimas_semanas"])]
    return qb, otros


def qb_del_ultimo_partido(juegos_equipo: pl.DataFrame) -> str | None:
    """QB con más pases intentados en el partido MÁS RECIENTE del equipo (caso de cambio de QB)."""
    if juegos_equipo.height == 0:
        return None
    ultima = juegos_equipo["week"].max()
    qbs = (juegos_equipo.filter((pl.col("week") == ultima) & (pl.col("posicion") == "QB") & (pl.col("att") > 0))
           .sort(["att", "pid"], descending=[True, False]))
    return qbs["pid"][0] if qbs.height else None


def titulares_por_equipo(juegos_actual: pl.DataFrame, semana_nfl: dict | None = None) -> dict:
    """COPIA de exportar_props.titulares_por_equipo. semana_nfl (semana_para_props), solo para los equipos
    que trae: QB = QB1 del depth chart de la semana si tiene juegos en el archivo; se quitan los RB/WR/TE
    que el reporte de la semana marca como baja."""
    if juegos_actual.height == 0:
        return {}
    para_ajustes = juegos_actual.select(
        "team", "week", "pid", pl.col("nombre").alias("player_display_name"),
        pl.col("posicion").alias("position"), pl.col("att").alias("attempts"),
        pl.col("car").alias("carries"), pl.col("tgt").alias("targets"))
    out = {}
    for equipo in sorted(para_ajustes["team"].drop_nulls().unique().to_list()):
        qb, otros = titulares_de_equipo(para_ajustes, equipo)
        ids = (para_ajustes.filter(pl.col("team") == equipo)
               .group_by("player_display_name", "pid").len()
               .sort("len", descending=True).unique("player_display_name", keep="first"))
        id_de = dict(zip(ids["player_display_name"].to_list(), ids["pid"].to_list()))
        qb_id = qb_del_ultimo_partido(juegos_actual.filter(pl.col("team") == equipo)) or id_de.get(qb)
        otros = [n for n in otros if n in id_de]
        s = (semana_nfl or {}).get(equipo)
        if s:
            qb1 = s.get("qb")
            if qb1:
                por_nombre = {normalizar_nombre(n): p for n, p in id_de.items()}
                pid = qb1.get("pid") if qb1.get("pid") in id_de.values() else por_nombre.get(normalizar_nombre(qb1["nombre"]))
                qb_id = pid or qb_id
            if s.get("hay_reporte"):
                otros = [n for n in otros if id_de[n] not in s["fuera_pids"]
                         and normalizar_nombre(n) not in s["fuera_nombres"]]
        out[equipo] = ([qb_id] if qb_id else []) + [id_de[n] for n in otros]
    return out


def jugadores_de(juegos: pl.DataFrame) -> dict:
    ultimos = juegos.sort(["season", "week"]).unique("pid", keep="last").sort("pid")
    return {r["pid"]: {"n": r["nombre"], "p": r["posicion"], "t": r["team"]} for r in ultimos.to_dicts()}


def armar_json(stats: pl.DataFrame, cal: pl.DataFrame, temporada_actual: int, ahora: datetime,
               semana_nfl: dict | None = None) -> dict:
    juegos = filtrar_juegos(normalizar(stats))
    semana = semana_actual(cal)
    return {
        "generado": ahora.astimezone(ZoneInfo(ZONA_MEXICO)).isoformat(timespec="seconds"),
        "temporada_actual": temporada_actual,
        "semana_actual": semana,
        "partidos": partidos_proximos(cal, semana),
        "titulares": titulares_por_equipo(juegos.filter(pl.col("season") == temporada_actual), semana_nfl),
        "jugadores": jugadores_de(juegos),
        "cols": list(COLUMNAS_SALIDA),
        "juegos": juegos.select(COLUMNAS_SALIDA).rows(),
    }


# ===========================================================================
# Ajustes de la semana por prop (llave "ajustes_semana")
# ===========================================================================

def _texto_baja(j: dict) -> str:
    """'Rashee Rice · Out · reporte 2026-12-02' (columna jugador_fuera)."""
    return f"{j['nombre']} · {j['estatus']} · reporte {j.get('fecha') or 'sin fecha'}"


def _pid_de_baja(j: dict, equipo: str, jugadores: dict) -> str | None:
    """player_id de una baja del reporte: su gsis_id si está en el archivo; si no, por nombre entre los
    jugadores de ESE equipo (uno solo; ambiguo → None)."""
    if j.get("pid") and j["pid"] in jugadores:
        return j["pid"]
    n = normalizar_nombre(j["nombre"])
    hay = [pid for pid, x in jugadores.items() if x.get("t") == equipo and normalizar_nombre(x.get("n")) == n]
    return hay[0] if len(hay) == 1 else None


def filas_ajustes(datos: dict, cal: pl.DataFrame, semana, semana_nfl: dict | None, clima: dict | None,
                  titulares_regla: dict | None = None) -> list[list]:
    """Una fila por titular y prop de los equipos que juegan en `semana` (COLUMNAS_AJUSTES), más las filas de
    los jugadores del equipo que el reporte vigente marca fuera (para que la calculadora diga que ESE jugador
    está fuera aunque ya no sea titular; se llega a ellos con el buscador).
    titulares_regla: titulares SIN los datos de la semana; si el QB cambió contra esa regla, qb_cambio = True,
    y sus bajas son las que salen como companero_fuera (un titular fuera mueve las props de los demás)."""
    partidos = cal.filter((pl.col("game_type") == TIPO_PARTIDO) & (pl.col("week") == semana)).to_dicts()
    jugadores = datos["jugadores"]
    filas = []
    for p in sorted(partidos, key=lambda g: (str(g.get("gameday") or ""), str(g.get("gametime") or ""), g["home_team"])):
        for eq, opp in ((p["away_team"], p["home_team"]), (p["home_team"], p["away_team"])):
            notas, qb_txt, qb_cambio, bajas = [], "", False, {}
            regla = (titulares_regla or {}).get(eq, [])
            if semana_nfl is None:
                notas.append("QB y lesionados de la semana apagados")
            else:
                s = semana_nfl.get(eq)
                if s and s.get("qb"):
                    qb_txt = s["qb"]["nombre"]
                else:
                    notas.append("sin depth chart de la semana: QB por la regla de siempre")
                if s and s.get("hay_reporte"):
                    # {pid: baja} de las bajas vigentes que están en el archivo (las demás no tienen props)
                    for b in s.get("fuera_detalle", []):
                        pid_b = _pid_de_baja(b, eq, jugadores)
                        if pid_b:
                            bajas[pid_b] = b
                else:
                    notas.append("sin reporte de lesionados de la semana: no se filtran bajas")
                final = datos["titulares"].get(eq, [])
                qb_cambio = bool(final and regla and final[0] != regla[0])
            # Compañeros que importan: los titulares de la regla de siempre que están fuera
            importan = [pid_b for pid_b in bajas if pid_b in regla] if titulares_regla is not None else list(bajas)
            if clima is None:
                factores, aplicado, desc = None, False, "clima apagado"
            else:
                factores, aplicado, desc = clima.get(eq, (None, False, "sin datos de clima"))
            pids = list(datos["titulares"].get(eq, []))
            pids += [pid_b for pid_b in bajas if pid_b not in pids]
            for pid in pids:
                j = jugadores.get(pid, {})
                fuera_txt = _texto_baja(bajas[pid]) if pid in bajas else ""
                companero_txt = ", ".join(f"{bajas[c]['nombre']} ({bajas[c]['estatus']})" for c in importan if c != pid)
                for prop in PROPS_POR_POSICION.get(j.get("p"), ()):
                    clave = FACTOR_DE_PROP.get(prop)
                    factor = round(factores[clave], 4) if factores and clave else 1.0
                    # clima_aplicado solo en las props que sí cambian (factor ≠ 1)
                    con_clima = bool(aplicado and factor != 1.0)
                    detalle = desc if (con_clima or not aplicado) else "no afecta a esta prop"
                    if con_clima and clave != "puntos":
                        # el viento solo mueve los puntos (TD): en las demás props no se menciona (etiqueta Viento)
                        detalle = re.sub(r" \+ viento \S+ mph", "", detalle)
                    filas.append([pid, j.get("n"), j.get("p"), eq, opp, semana, prop, qb_txt, qb_cambio,
                                  fuera_txt, companero_txt, con_clima, factor, detalle, "; ".join(notas)])
    return filas


def _descargar_seguro(descargar, temporada, nombre) -> tuple:
    """(DataFrame o None, estado). Ningún error sale de aquí: el robot sigue sin ese ajuste."""
    try:
        return descargar([temporada]), f"{nombre}: nflverse sin error"
    except Exception as e:
        return None, f"{nombre}: falló ({type(e).__name__}); sigo sin este ajuste"


# ===========================================================================
# Descarga y escritura
# ===========================================================================

def descargar_por_temporada(descargar, temporadas) -> pl.DataFrame:
    """Una descarga por temporada y se juntan como datos_nfl.py (columnas que faltan → vacías)."""
    partes = [descargar([t]) for t in sorted(set(temporadas))]
    if not partes:
        raise ValueError("No se pidió ninguna temporada")
    return pl.concat(partes, how="diagonal_relaxed")


def texto_json(datos: dict) -> str:
    return json.dumps(datos, ensure_ascii=False, separators=(",", ":"))


def sin_hora(datos: dict) -> dict:
    return {k: v for k, v in datos.items() if k != LLAVE_HORA}


def escribir_si_cambio(datos: dict, ruta, forzar: bool = False) -> bool:
    """Escribe el JSON solo si cambió algo además de "generado". Regresa True si lo escribió."""
    ruta = Path(ruta)
    if ruta.exists() and not forzar:
        try:
            anterior = json.loads(ruta.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            anterior = None                       # archivo dañado: se reescribe
        # se compara por texto para que tuplas (filas de polars) y listas (JSON leído) cuenten igual
        if anterior is not None and texto_json(sin_hora(anterior)) == texto_json(sin_hora(datos)):
            return False
    ruta.parent.mkdir(parents=True, exist_ok=True)
    temporal = ruta.with_suffix(ruta.suffix + ".tmp")   # si algo falla, el JSON anterior queda intacto
    temporal.write_text(texto_json(datos), encoding="utf-8")
    temporal.replace(ruta)
    return True


def generar(ruta=SALIDA, n_temporadas: int = TEMPORADAS, temporada_actual: int | None = None,
            ahora: datetime | None = None, descargar_stats=None, descargar_calendario=None,
            forzar: bool = False, semana_nflverse: bool = True, clima: bool = True, semana: int | None = None,
            descargar_depth=None, descargar_lesiones=None, obtener_clima=None, ruta_estadios=ESTADIOS,
            lineas: bool = False, lineas_partidos=None, llave_odds: str | None = None, descargar_odds=None,
            lineas_antes_domingo: bool = False) -> dict:
    """Descarga, arma y (si cambió) escribe el JSON. descargar_* / obtener_clima: para pruebas sin internet.
    semana_nflverse / clima: ajustes de la semana (False los dos = el JSON de antes, sin "ajustes_semana").
    semana: semana de los ajustes (por defecto, la semana actual del calendario).
    lineas: consulta The Odds API (gasta créditos; la llave sale de ODDS_API_KEY). Sin lineas, si el JSON
    anterior ya trae lineas_mercado de la MISMA semana, se conservan (la corrida diaria no gasta créditos).
    lineas_partidos: ["KC", "LA@KC"] para limitar los partidos consultados.
    lineas_antes_domingo: con lineas, solo los partidos pendientes antes del domingo de la semana (miércoles)."""
    necesita_nfl = (temporada_actual is None or descargar_stats is None or descargar_calendario is None
                    or (semana_nflverse and (descargar_depth is None or descargar_lesiones is None)))
    if necesita_nfl:
        import nflreadpy as nfl
        temporada_actual = temporada_actual or nfl.get_current_season()
        descargar_stats = descargar_stats or nfl.load_player_stats
        descargar_calendario = descargar_calendario or nfl.load_schedules
        descargar_depth = descargar_depth or nfl.load_depth_charts
        descargar_lesiones = descargar_lesiones or nfl.load_injuries
    temporadas = temporadas_props(temporada_actual, n_temporadas)
    stats = descargar_por_temporada(descargar_stats, temporadas)
    cal = descargar_por_temporada(descargar_calendario, [temporada_actual])
    ahora = ahora or datetime.now().astimezone()
    sem = semana or semana_actual(cal)

    semana_nfl, avisos, fuentes = None, [], {}
    if semana_nflverse:
        depth, estado_d = _descargar_seguro(descargar_depth, temporada_actual, "depth charts")
        lesiones, estado_l = _descargar_seguro(descargar_lesiones, temporada_actual, "lesionados")
        fuentes["depth_charts"], fuentes["lesionados"] = estado_d, estado_l
        try:
            semana_nfl, avs = semana_para_props(depth, lesiones, partidos_proximos(cal, sem), sem)
            avisos += avs
            viejo = aviso_reporte_viejo(filas_reporte_semana(lesiones, sem), ahora.date())
            if viejo:
                avisos.append(viejo)
        except Exception as e:          # columnas que nflverse cambió, etc.: regla de siempre
            semana_nfl = {}
            fuentes["semana_nflverse"] = f"falló ({type(e).__name__}: {e}); titulares por la regla de siempre"
    datos = armar_json(stats, cal, temporada_actual, ahora, semana_nfl)
    if not datos["juegos"]:
        # mejor fallar (el JSON publicado se queda como estaba) que subir un archivo vacío
        raise RuntimeError("nflverse no regresó ningún juego: no se escribe el JSON")

    if semana_nflverse or clima:
        clima_eq = None
        if clima:
            clima_eq, fuentes["clima"] = clima_de_la_semana(cal, sem, ruta_estadios, obtener_clima or descargar_json)
        # Titulares con la regla de siempre (sin datos de la semana), para marcar qb_cambio
        regla = (titulares_por_equipo(filtrar_juegos(normalizar(stats)).filter(pl.col("season") == temporada_actual))
                 if semana_nflverse else None)
        datos[LLAVE_AJUSTES] = {
            "semana": sem, "cols": list(COLUMNAS_AJUSTES),
            "filas": filas_ajustes(datos, cal, sem, semana_nfl if semana_nflverse else None, clima_eq, regla),
            "fuentes": fuentes, "avisos": avisos}

    # Líneas de mercado (The Odds API): si algo falla, el JSON queda igual que sin ellas y se anota en fuentes
    if lineas:
        de_la_semana = cal.filter((pl.col("game_type") == TIPO_PARTIDO) & (pl.col("week") == sem)).to_dicts()
        # El domingo se calcula con TODOS los partidos de la semana (también los ya jugados)
        elegidos = partidos_antes_del_domingo(de_la_semana) if lineas_antes_domingo else de_la_semana
        pendientes = [{"local": p["home_team"], "visitante": p["away_team"]} for p in elegidos
                      if p.get("home_score") is None]
        if lineas_antes_domingo and not pendientes:
            lm, estado = None, "ningún partido pendiente antes del domingo: no se consultó (0 créditos)"
        else:
            try:
                lm, estado = lineas_mercado.obtener_lineas(pendientes, datos["jugadores"], llave=llave_odds,
                                                          limitar=lineas_partidos,
                                                          descargar=descargar_odds or lineas_mercado.descargar)
            except Exception as e:    # obtener_lineas no debería lanzar; por si acaso, sin texto que traiga la llave
                lm, estado = None, f"falló ({type(e).__name__}): sin líneas de mercado"
        fuentes["lineas_mercado"] = estado
        if lm is not None:
            datos[LLAVE_LINEAS] = {"semana": sem, **lm, "estado": estado}
        elif (previo := _lineas_previas(ruta, sem)) is not None:
            datos[LLAVE_LINEAS] = previo
            fuentes["lineas_mercado"] = estado + "; se conservan las de la corrida anterior (misma semana)"
    else:
        previo = _lineas_previas(ruta, sem)
        if previo is not None:
            datos[LLAVE_LINEAS] = previo
            fuentes["lineas_mercado"] = "sin consulta (no gasta créditos): se conservan las de la corrida anterior"
    cambio = escribir_si_cambio(datos, ruta, forzar)
    aj = datos.get(LLAVE_AJUSTES, {})
    return {"ruta": str(ruta), "cambio": cambio, "temporadas": temporadas,
            "semana_actual": datos["semana_actual"], "jugadores": len(datos["jugadores"]),
            "juegos": len(datos["juegos"]), "equipos_titulares": len(datos["titulares"]),
            "partidos": len(datos["partidos"]), "semana_ajustes": aj.get("semana"),
            "filas_ajustes": len(aj.get("filas", [])), "fuentes": fuentes,
            "avisos": aj.get("avisos", []), "filas_lineas": len(datos.get(LLAVE_LINEAS, {}).get("filas", []))}


def partidos_antes_del_domingo(partidos: list[dict]) -> list[dict]:
    """Los partidos de UNA semana que se juegan antes de su domingo (jueves, viernes, sábado, Navidad).
    El domingo de la semana = el primer domingo desde el partido más temprano (la semana va de jueves a lunes),
    así el partido del lunes nunca cuenta como "antes". Partidos sin fecha: no cuentan."""
    def fecha(p):
        return date.fromisoformat(str(p["gameday"])[:10]) if p.get("gameday") else None
    fechas = [f for f in map(fecha, partidos) if f]
    if not fechas:
        return []
    inicio = min(fechas)
    domingo = inicio + timedelta(days=(DIA_DOMINGO - inicio.weekday()) % 7)
    return [p for p in partidos if fecha(p) and fecha(p) < domingo]


def _lineas_previas(ruta, semana):
    """lineas_mercado del JSON que ya existe, solo si son de la misma semana (si no, None)."""
    try:
        previo = json.loads(Path(ruta).read_text(encoding="utf-8")).get(LLAVE_LINEAS)
    except (OSError, ValueError, AttributeError):
        return None
    return previo if isinstance(previo, dict) and previo.get("semana") == semana else None


def main(argv=None):
    p = argparse.ArgumentParser(description="Genera props_jugadores.json descargando de nflverse.")
    p.add_argument("--temporadas", type=int, default=TEMPORADAS,
                   help=f"cuántas temporadas (la actual y las anteriores); por defecto {TEMPORADAS}")
    p.add_argument("--salida", default=SALIDA, help=f"archivo JSON; por defecto {SALIDA}")
    p.add_argument("--forzar", action="store_true", help="escribe aunque solo cambie la hora de generado")
    p.add_argument("--semana", type=int, default=None, help="semana de los ajustes (por defecto, la actual)")
    p.add_argument("--sin-semana-nflverse", action="store_true", help="sin QB1 ni lesionados de la semana")
    p.add_argument("--sin-clima", action="store_true", help="sin ajuste de clima")
    p.add_argument("--lineas", action="store_true",
                   help=f"consulta líneas de mercado en The Odds API (gasta créditos; llave en {lineas_mercado.VARIABLE_LLAVE})")
    p.add_argument("--lineas-partidos", default=None,
                   help='limita los partidos de --lineas: "KC" (equipo) o "LA@KC" (visitante@local), separados por coma')
    p.add_argument("--lineas-antes-del-domingo", action="store_true",
                   help="con --lineas: solo los partidos pendientes antes del domingo de la semana "
                        "(jueves, viernes, sábado; corrida del miércoles)")
    a = p.parse_args(argv)
    if a.lineas_antes_del_domingo and not a.lineas:
        p.error("--lineas-antes-del-domingo va junto con --lineas")
    limitar = [t.strip().upper() for t in (a.lineas_partidos or "").split(",") if t.strip()] or None
    r = generar(a.salida, a.temporadas, forzar=a.forzar, semana=a.semana,
                semana_nflverse=not a.sin_semana_nflverse, clima=not a.sin_clima,
                lineas=a.lineas, lineas_partidos=limitar, lineas_antes_domingo=a.lineas_antes_del_domingo)
    estado = "actualizado" if r["cambio"] else "sin cambios (no se reescribió)"
    print(f"{r['ruta']}: {estado}")
    print(f"Temporadas {r['temporadas']} · semana actual {r['semana_actual']} · "
          f"{r['jugadores']:,} jugadores · {r['juegos']:,} juegos · "
          f"titulares de {r['equipos_titulares']} equipos · {r['partidos']} partidos próximos")
    if r.get("semana_ajustes") is not None:
        print(f"Ajustes de la semana {r['semana_ajustes']}: {r['filas_ajustes']} filas (jugador × prop)")
    if r.get("filas_lineas"):
        print(f"Líneas de mercado: {r['filas_lineas']} props")
    for fuente, estado_f in r.get("fuentes", {}).items():
        print(f"  {fuente}: {estado_f}")
    for aviso in r.get("avisos", []):
        print(f"  {aviso}")
    return r


if __name__ == "__main__":
    main()
