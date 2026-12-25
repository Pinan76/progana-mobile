"""Loader Motor 2 (clubes) — API-Football -> Supabase PROGANA Fantasy.

Reusa el patrón de api_football.py de PROGANA Predict (urllib + 'x-apisports-key').
Escribe en Supabase con psycopg2 (autocommit para REFRESH MATERIALIZED VIEW CONCURRENTLY).

Flujo:
  1. Asegura la competición (competiciones) por api_football_id.
  2. Trae equipos (GET /teams) -> UPSERT en clubes -> mapa {api_team_id: clube_id}.
  3. Trae fixtures (GET /fixtures) -> UPSERT en partidos_liga (mapea equipos).
  4. Partidos terminados (FT) -> goles -> resultado L/E/V lo calcula la BD.
  5. REFRESH MATERIALIZED VIEW CONCURRENTLY mv_ranking_liga.
  6. SELECT actualizar_estados_quinielas_liga().

Variables de entorno:
  API_FOOTBALL_KEY   -> tu key de API-Sports (la misma de PROGANA Predict)
  SUPABASE_DB_URL    -> conexión DIRECTA a Postgres (puerto 5432, NO el pooler 6543)
                        ej: postgresql://postgres:[PASS]@db.zqqylkabzlqhtfhmbxse.supabase.co:5432/postgres

Uso:
  python loader_clubes.py --liga ligamx --season 2026 --round Apertura --dry-run
  python loader_clubes.py --liga ligamx --season 2026 --round Apertura
  python loader_clubes.py --liga all --season 2026 --dry-run   # verifica IDs sin escribir
  python loader_clubes.py --liga all --season 2026             # carga todo el set
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime

import psycopg2
from psycopg2.extras import execute_values

BASE_URL = "https://v3.football.api-sports.io"

# ─────────────────────────── Registro de ligas ─────────────────────────────
# IDs de liga en API-Football. VERIFICADOS (ya estaban en el loader y cargan OK):
#   ligamx 262, epl 39, laliga 140, brasileirao 71, ligaarg 128, ucl 2.
# El resto son IDs estándar de API-Football; se validan con --dry-run (si una
# liga sale con 0 equipos/fixtures o nombres que no cuadran, su ID está mal).
#
# ORDEN IMPORTANTE: copas PRIMERO y ligas locales AL FINAL. Un club solo puede
# estar en UNA competición (clubes.api_team_id es único), así que al cargar al
# final las ligas locales, cada equipo queda asignado a su liga local (el
# ranking por liga sale bien). Los PARTIDOS de copa quedan correctos igual
# porque partidos_liga filtra por su propia competicion_id.
LEAGUES: list[dict] = [
    # key, id (API-Football), nombre, pais, tipo
    # --- Copas (primero) ---
    {"key": "ucl",          "id": 2,   "nombre": "Champions League",   "pais": "Europa",        "tipo": "copa"},
    {"key": "uel",          "id": 3,   "nombre": "Europa League",      "pais": "Europa",        "tipo": "copa"},
    {"key": "uecl",         "id": 848, "nombre": "Conference League",  "pais": "Europa",        "tipo": "copa"},
    {"key": "libertadores", "id": 13,  "nombre": "Copa Libertadores", "pais": "Sudamérica",    "tipo": "copa"},
    {"key": "sudamericana", "id": 11,  "nombre": "Copa Sudamericana", "pais": "Sudamérica",    "tipo": "copa"},
    # --- Ligas de Europa ---
    {"key": "epl",          "id": 39,  "nombre": "Premier League",     "pais": "Inglaterra",    "tipo": "liga"},
    {"key": "laliga",       "id": 140, "nombre": "La Liga",            "pais": "España",        "tipo": "liga"},
    {"key": "seriea",       "id": 135, "nombre": "Serie A",            "pais": "Italia",        "tipo": "liga"},
    {"key": "bundesliga",   "id": 78,  "nombre": "Bundesliga",         "pais": "Alemania",      "tipo": "liga"},
    {"key": "ligue1",       "id": 61,  "nombre": "Ligue 1",            "pais": "Francia",       "tipo": "liga"},
    {"key": "primeira",     "id": 94,  "nombre": "Primeira Liga",      "pais": "Portugal",      "tipo": "liga"},
    {"key": "eredivisie",   "id": 88,  "nombre": "Eredivisie",        "pais": "Países Bajos",  "tipo": "liga"},
    {"key": "belgica",      "id": 144, "nombre": "Jupiler Pro League", "pais": "Bélgica",       "tipo": "liga"},
    {"key": "escocia",      "id": 179, "nombre": "Scottish Premiership", "pais": "Escocia",     "tipo": "liga"},
    {"key": "championship", "id": 40,  "nombre": "Championship",       "pais": "Inglaterra",    "tipo": "liga"},
    {"key": "serieb",       "id": 136, "nombre": "Serie B",            "pais": "Italia",        "tipo": "liga"},
    # --- Ligas de América ---
    {"key": "ligamx",       "id": 262, "nombre": "Liga MX",            "pais": "México",        "tipo": "liga"},
    {"key": "brasileirao",  "id": 71,  "nombre": "Brasileirão",        "pais": "Brasil",        "tipo": "liga"},
    {"key": "ligaarg",      "id": 128, "nombre": "Liga Argentina",     "pais": "Argentina",     "tipo": "liga"},
    {"key": "mls",          "id": 253, "nombre": "MLS",                "pais": "Estados Unidos","tipo": "liga"},
    {"key": "colombia",     "id": 239, "nombre": "Primera A",          "pais": "Colombia",      "tipo": "liga"},
    {"key": "chile",        "id": 265, "nombre": "Primera División",   "pais": "Chile",         "tipo": "liga"},
    # --- Asia ---
    {"key": "arabia",       "id": 307, "nombre": "Saudi Pro League",   "pais": "Arabia Saudita","tipo": "liga"},
    {"key": "japon",        "id": 98,  "nombre": "J1 League",          "pais": "Japón",         "tipo": "liga"},
]

LEAGUE_BY_KEY: dict[str, dict] = {e["key"]: e for e in LEAGUES}
# Compatibilidad con el modo de una sola liga:
LEAGUE_IDS: dict[str, int] = {e["key"]: e["id"] for e in LEAGUES}

# Estado API-Football -> estado_partido (enum de tu BD)
STATUS_MAP = {
    "NS": "programado", "TBD": "programado", "PST": "programado",
    "1H": "en_juego", "2H": "en_juego", "HT": "en_juego", "ET": "en_juego",
    "BT": "en_juego", "P": "en_juego", "LIVE": "en_juego", "INT": "en_juego",
    "FT": "finalizado", "AET": "finalizado", "PEN": "finalizado",
    "CANC": "cancelado", "ABD": "cancelado", "AWD": "finalizado", "WO": "finalizado",
}
FINISHED = {"FT", "AET", "PEN", "AWD", "WO"}


@dataclass
class Fixture:
    fixture_id: int
    date: str
    status: str
    round: str
    home_id: int
    home: str
    away_id: int
    away: str
    home_goals: int | None
    away_goals: int | None


# ─────────────────────────── HTTP (aislado) ────────────────────────────────
def _get(path: str, params: dict, api_key: str, timeout: int = 20) -> dict:
    url = f"{BASE_URL}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url, headers={"x-apisports-key": api_key, "User-Agent": "progana-fantasy-loader/0.1"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


# ─────────────────────────── Parseo (puro) ─────────────────────────────────
def parse_teams(data: dict) -> list[dict]:
    out = []
    for it in data.get("response", []):
        t = it.get("team", {})
        if t.get("id"):
            out.append({
                "api_team_id": t["id"],
                "nombre": t.get("name"),
                "nombre_corto": (t.get("code") or (t.get("name") or "")[:3]).upper(),
                "escudo_url": t.get("logo"),
                "ciudad": (it.get("venue") or {}).get("city"),
            })
    return out


def parse_fixtures(data: dict) -> list[Fixture]:
    out = []
    for it in data.get("response", []):
        fx, lg = it.get("fixture", {}), it.get("league", {})
        tm, gl = it.get("teams", {}), it.get("goals", {})
        h, a = tm.get("home") or {}, tm.get("away") or {}
        if not h.get("id") or not a.get("id"):
            continue
        out.append(Fixture(
            fixture_id=fx.get("id"),
            date=fx.get("date", ""),
            status=(fx.get("status") or {}).get("short", ""),
            round=lg.get("round", "") or "",
            home_id=h["id"], home=h.get("name"),
            away_id=a["id"], away=a.get("name"),
            home_goals=gl.get("home"), away_goals=gl.get("away"),
        ))
    return out


# ─────────────────────────── Escritura (Supabase) ──────────────────────────
def ensure_competicion(cur, nombre, nombre_corto, api_id, pais, tipo, temporada) -> int:
    cur.execute(
        """
        INSERT INTO competiciones (nombre, nombre_corto, api_football_id, pais, tipo, temporada)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (api_football_id) DO UPDATE
          SET nombre = EXCLUDED.nombre, tipo = EXCLUDED.tipo,
              temporada = EXCLUDED.temporada, updated_at = now()
        RETURNING id
        """,
        (nombre, nombre_corto, api_id, pais, tipo, temporada),
    )
    return cur.fetchone()[0]


def upsert_clubes(cur, competicion_id: int, teams: list[dict]) -> dict[int, int]:
    rows = [(competicion_id, t["api_team_id"], t["nombre"], t["nombre_corto"],
             t["escudo_url"], t["ciudad"]) for t in teams]
    execute_values(
        cur,
        """
        INSERT INTO clubes (competicion_id, api_team_id, nombre, nombre_corto, escudo_url, ciudad)
        VALUES %s
        ON CONFLICT (api_team_id) DO UPDATE
          SET nombre = EXCLUDED.nombre, escudo_url = EXCLUDED.escudo_url,
              competicion_id = EXCLUDED.competicion_id, updated_at = now()
        """,
        rows,
    )
    cur.execute("SELECT api_team_id, id FROM clubes WHERE competicion_id = %s", (competicion_id,))
    return {api: cid for api, cid in cur.fetchall()}


def upsert_fixtures(cur, competicion_id: int, fixtures: list[Fixture], team_map: dict[int, int]) -> int:
    rows = []
    for f in fixtures:
        local = team_map.get(f.home_id)
        visit = team_map.get(f.away_id)
        if not local or not visit:
            continue  # equipo no mapeado (faltaría cargarlo)
        estado = STATUS_MAP.get(f.status, "programado")
        # goles solo cuando está terminado (para no calcular resultado a media)
        gl = f.home_goals if f.status in FINISHED else None
        gv = f.away_goals if f.status in FINISHED else None
        try:
            fecha = datetime.fromisoformat(f.date.replace("Z", "+00:00"))
        except ValueError:
            continue
        jornada = _extract_jornada(f.round)
        rows.append((competicion_id, jornada, local, visit, fecha, fecha,
                     estado, gl, gv, f.fixture_id))
    if not rows:
        return 0
    execute_values(
        cur,
        """
        INSERT INTO partidos_liga
          (competicion_id, jornada, equipo_local_id, equipo_visit_id,
           fecha_hora, fecha_cierre_predicciones, estado, goles_local, goles_visit, api_fixture_id)
        VALUES %s
        ON CONFLICT (api_fixture_id) DO UPDATE
          SET fecha_hora = EXCLUDED.fecha_hora,
              fecha_cierre_predicciones = EXCLUDED.fecha_cierre_predicciones,
              estado = EXCLUDED.estado,
              goles_local = EXCLUDED.goles_local,
              goles_visit = EXCLUDED.goles_visit,
              updated_at = now()
        """,
        rows,
    )
    return len(rows)


def _extract_jornada(round_str: str) -> int | None:
    # "Apertura - 5" / "Regular Season - 12" -> 5 / 12
    for tok in round_str.replace("-", " ").split():
        if tok.isdigit():
            return int(tok)
    return None


# ─────────────────────── Procesar una liga (API + escritura) ───────────────
def procesar_liga(entry: dict, season: int, round_filter: str | None,
                  api_key: str, conn, dry_run: bool) -> dict:
    """Trae equipos+fixtures de una liga y (si no es dry-run) los escribe.
    NO hace REFRESH ni actualizar_estados (eso va una sola vez al final)."""
    league_id = entry["id"]
    teams = parse_teams(_get("/teams", {"league": league_id, "season": season}, api_key))
    fixtures = parse_fixtures(_get("/fixtures", {"league": league_id, "season": season}, api_key))
    if round_filter:
        fixtures = [f for f in fixtures if round_filter.lower() in f.round.lower()]

    res = {"key": entry["key"], "equipos": len(teams), "fixtures": len(fixtures),
           "partidos": 0, "muestra": [f"{f.home} vs {f.away}" for f in fixtures[:3]]}

    if dry_run or conn is None:
        return res

    with conn.cursor() as cur:
        comp_id = ensure_competicion(
            cur, entry["nombre"], entry["key"].upper(), league_id,
            entry["pais"], entry["tipo"], f"{round_filter or season}")
        team_map = upsert_clubes(cur, comp_id, teams)
        res["partidos"] = upsert_fixtures(cur, comp_id, fixtures, team_map)
        res["competicion_id"] = comp_id
    conn.commit()
    return res


def refrescar_vistas(conn):
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("REFRESH MATERIALIZED VIEW CONCURRENTLY mv_ranking_liga;")
        cur.execute("SELECT actualizar_estados_quinielas_liga();")
        print(f"  ranking refrescado · estados: {cur.fetchone()[0]}")


# ─────────────────────────────── Main ──────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--liga", required=True,
                    help="clave de liga (ej. laliga, ucl...) o 'all' para todo el set")
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--round", default=None, help="filtro de 'round' (ej. Apertura). Vacío = todos.")
    ap.add_argument("--dry-run", action="store_true", help="solo lee y muestra, no escribe")
    ap.add_argument("--sleep", type=float, default=4.0,
                    help="segundos entre ligas en modo 'all' (evita 429 de API-Football)")
    args = ap.parse_args()

    api_key = os.environ["API_FOOTBALL_KEY"]

    # Lista de ligas a procesar
    if args.liga == "all":
        entries = LEAGUES
    else:
        entry = LEAGUE_BY_KEY.get(args.liga)
        if not entry:
            raise SystemExit(f"Liga desconocida: {args.liga}")
        entries = [entry]

    # Conexión (una sola para todo el lote; None en dry-run)
    conn = None
    if not args.dry_run:
        conn = psycopg2.connect(os.environ["SUPABASE_DB_URL"])

    ok, fallidas = [], []
    try:
        for i, entry in enumerate(entries):
            etiqueta = f"{entry['key']} (id {entry['id']}, {entry['tipo']})"
            try:
                print(f"→ [{i+1}/{len(entries)}] {etiqueta} season={args.season}")
                res = procesar_liga(entry, args.season, args.round, api_key, conn, args.dry_run)
                print(f"  equipos={res['equipos']} fixtures={res['fixtures']} "
                      f"partidos={res['partidos']} · muestra: {res['muestra']}")
                if res["equipos"] == 0 and res["fixtures"] == 0:
                    print("  ⚠ 0 equipos y 0 fixtures: revisar el ID de esta liga.")
                ok.append(res)
            except Exception as e:  # no abortar todo el lote por una liga
                print(f"  ✗ FALLO en {etiqueta}: {e}")
                fallidas.append({"key": entry["key"], "error": str(e)})
            if args.liga == "all" and i < len(entries) - 1:
                time.sleep(args.sleep)

        if not args.dry_run and conn is not None and ok:
            refrescar_vistas(conn)
    finally:
        if conn is not None:
            conn.close()

    # Resumen
    print("\n──────── RESUMEN ────────")
    print(f"OK: {len(ok)}  ·  Fallidas: {len(fallidas)}  ·  dry_run={args.dry_run}")
    for r in ok:
        print(f"  ✓ {r['key']:14} equipos={r['equipos']:3} fixtures={r['fixtures']:4} partidos={r['partidos']:4}")
    for r in fallidas:
        print(f"  ✗ {r['key']:14} {r['error']}")
    if args.dry_run:
        print("\n[DRY-RUN] No se escribió nada en la BD.")


if __name__ == "__main__":
    main()
