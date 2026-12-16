"""
Genera props_jugadores.json para la calculadora de props (repo de GitHub Pages "props").

Es la versión INDEPENDIENTE de exportar_props.py del proyecto NFL_Modelo: mismo formato, misma regla
de QB titular (el del partido más reciente) y la misma regla de 3 semanas para RB/WR/TE, pero no usa
config.py, datos_nfl.py, ajustes.py ni la caché: descarga de nflverse directo (nflreadpy).
La prueba tests/test_actualizar_props.py del proyecto comprueba que las dos dan EXACTAMENTE lo mismo.

Uso:
    python actualizar_props.py                      # escribe props_jugadores.json en la carpeta actual
    python actualizar_props.py --salida otro.json
    python actualizar_props.py --temporadas 2       # la actual y la anterior
    python actualizar_props.py --forzar             # escribe aunque solo cambie la hora

Si el JSON nuevo es igual al que ya existe (sin contar la llave "generado"), NO se reescribe:
así GitHub Actions solo hace commit cuando hay datos nuevos.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl

# ---------------------------------------------------------------------------
# Configuración (valores iniciales; los argumentos de terminal los cambian).
# Son COPIA de config.py del proyecto; tests/test_actualizar_props.py avisa si dejan de coincidir.
# ---------------------------------------------------------------------------
TEMPORADAS = 3                          # = config.TEMPORADAS_PROPS: la actual y las 2 anteriores
SALIDA = "props_jugadores.json"         # junto a index.html en el repo de GitHub Pages
TITULARES = {                           # = config.TITULARES (regla de ajustes.titulares_de_equipo)
    "ultimas_semanas": 3,
    "qb": ("QB", "attempts", 1),
    "otros": [("RB", "carries", 2), ("WR", "targets", 3), ("TE", "targets", 1)],
}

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
# Titulares y jugadores
# ===========================================================================

def titulares_de_equipo(stats: pl.DataFrame, equipo: str, titulares: dict | None = None):
    """Copia de ajustes.titulares_de_equipo: (qb, [otros]) por NOMBRE, por uso en las últimas
    TITULARES["ultimas_semanas"] semanas jugadas del equipo."""
    t = titulares or TITULARES
    df = stats.filter(pl.col("team") == equipo)
    if len(df) == 0:
        return None, []
    sem = sorted(df["week"].unique().to_list())[-t["ultimas_semanas"]:]
    agg = df.filter(pl.col("week").is_in(sem)).group_by(["player_display_name", "position"]).agg(
        pl.col("attempts").sum(), pl.col("carries").sum(), pl.col("targets").sum())
    top = lambda pos, col, n: agg.filter(pl.col("position") == pos).sort(col, descending=True).head(n)["player_display_name"].to_list()
    qb = (top(*t["qb"]) or [None])[0]
    otros = [n for pos, col, cuantos in t["otros"] for n in top(pos, col, cuantos)]
    return qb, otros


def qb_del_ultimo_partido(juegos_equipo: pl.DataFrame) -> str | None:
    """QB con más pases intentados en el partido MÁS RECIENTE del equipo (caso de cambio de QB)."""
    if juegos_equipo.height == 0:
        return None
    ultima = juegos_equipo["week"].max()
    qbs = (juegos_equipo.filter((pl.col("week") == ultima) & (pl.col("posicion") == "QB") & (pl.col("att") > 0))
           .sort(["att", "pid"], descending=[True, False]))
    return qbs["pid"][0] if qbs.height else None


def titulares_por_equipo(juegos_actual: pl.DataFrame) -> dict:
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
        out[equipo] = ([qb_id] if qb_id else []) + [id_de[n] for n in otros if n in id_de]
    return out


def jugadores_de(juegos: pl.DataFrame) -> dict:
    ultimos = juegos.sort(["season", "week"]).unique("pid", keep="last").sort("pid")
    return {r["pid"]: {"n": r["nombre"], "p": r["posicion"], "t": r["team"]} for r in ultimos.to_dicts()}


def armar_json(stats: pl.DataFrame, cal: pl.DataFrame, temporada_actual: int, ahora: datetime) -> dict:
    juegos = filtrar_juegos(normalizar(stats))
    semana = semana_actual(cal)
    return {
        "generado": ahora.astimezone(ZoneInfo(ZONA_MEXICO)).isoformat(timespec="seconds"),
        "temporada_actual": temporada_actual,
        "semana_actual": semana,
        "partidos": partidos_proximos(cal, semana),
        "titulares": titulares_por_equipo(juegos.filter(pl.col("season") == temporada_actual)),
        "jugadores": jugadores_de(juegos),
        "cols": list(COLUMNAS_SALIDA),
        "juegos": juegos.select(COLUMNAS_SALIDA).rows(),
    }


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
            forzar: bool = False) -> dict:
    """Descarga, arma y (si cambió) escribe el JSON. descargar_*: para pruebas sin internet."""
    if temporada_actual is None or descargar_stats is None or descargar_calendario is None:
        import nflreadpy as nfl
        temporada_actual = temporada_actual or nfl.get_current_season()
        descargar_stats = descargar_stats or nfl.load_player_stats
        descargar_calendario = descargar_calendario or nfl.load_schedules
    temporadas = temporadas_props(temporada_actual, n_temporadas)
    stats = descargar_por_temporada(descargar_stats, temporadas)
    cal = descargar_por_temporada(descargar_calendario, [temporada_actual])
    datos = armar_json(stats, cal, temporada_actual, ahora or datetime.now().astimezone())
    if not datos["juegos"]:
        # mejor fallar (el JSON publicado se queda como estaba) que subir un archivo vacío
        raise RuntimeError("nflverse no regresó ningún juego: no se escribe el JSON")
    cambio = escribir_si_cambio(datos, ruta, forzar)
    return {"ruta": str(ruta), "cambio": cambio, "temporadas": temporadas,
            "semana_actual": datos["semana_actual"], "jugadores": len(datos["jugadores"]),
            "juegos": len(datos["juegos"]), "equipos_titulares": len(datos["titulares"]),
            "partidos": len(datos["partidos"])}


def main(argv=None):
    p = argparse.ArgumentParser(description="Genera props_jugadores.json descargando de nflverse.")
    p.add_argument("--temporadas", type=int, default=TEMPORADAS,
                   help=f"cuántas temporadas (la actual y las anteriores); por defecto {TEMPORADAS}")
    p.add_argument("--salida", default=SALIDA, help=f"archivo JSON; por defecto {SALIDA}")
    p.add_argument("--forzar", action="store_true", help="escribe aunque solo cambie la hora de generado")
    a = p.parse_args(argv)
    r = generar(a.salida, a.temporadas, forzar=a.forzar)
    estado = "actualizado" if r["cambio"] else "sin cambios (no se reescribió)"
    print(f"{r['ruta']}: {estado}")
    print(f"Temporadas {r['temporadas']} · semana actual {r['semana_actual']} · "
          f"{r['jugadores']:,} jugadores · {r['juegos']:,} juegos · "
          f"titulares de {r['equipos_titulares']} equipos · {r['partidos']} partidos próximos")
    return r


if __name__ == "__main__":
    main()
