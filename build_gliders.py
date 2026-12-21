"""
build_gliders.py — RapidWatch "Live Sensor Systems"
================================================================================
Fetch the active Gulf-of-Mexico Slocum glider missions from the IOOS National
Glider Data Assembly Center (ERDDAP) and emit ONE compact GeoJSON the map reads.

Per glider it writes two features:
  - a "track"  LineString (subsampled path) with per-vertex NEAR-SURFACE values
    of all four variables, so the map can colour the track by any of them;
  - a "now"    Point at the latest position, with the latest surface readings,
    dive stats, and the most-recent depth profile (depth vs the four variables).

Variables: temperature (C), salinity, density (kg/m3), electrical conductivity (S/m).
Source: https://gliders.ioos.us/erddap  (IOOS National Glider DAC)

Run:  python build_gliders.py
Refreshable — re-run any time to pull the latest fixes.
"""
import json, csv, io, re, ssl, pathlib, urllib.request
from datetime import datetime, timedelta, timezone

DIR = pathlib.Path(__file__).parent
OUT = DIR / 'data' / 'gliders' / 'gliders_gulf.geojson'
OUT.parent.mkdir(parents=True, exist_ok=True)

ERDDAP = ("https://gliders.ioos.us/erddap/tabledap/{id}.csv"
          "?time,latitude,longitude,depth,temperature,salinity,density,conductivity")

# Active missions are found in the DAC catalog on every run (2026-12-21). Before that they were a
# hand-kept list, which went stale four times as missions ended without notice.
CATALOG = ("https://gliders.ioos.us/erddap/tabledap/allDatasets.csv"
           "?datasetID%2Cinstitution%2CminTime%2CmaxTime%2CminLatitude%2CmaxLatitude%2CminLongitude%2CmaxLongitude"
           "&maxTime%3E=")
LASTFIX = "https://gliders.ioos.us/erddap/tabledap/{id}.csv?time%2Clatitude%2Clongitude&time%3E={since}"
ACTIVE_DAYS = 14      # a mission silent for longer than this is dropped from the map
MAX_GLIDERS = 8
COLORS = ["#ff8a3d", "#46cfd6", "#c98bff", "#5ee68a", "#ff6b9d", "#ffd166", "#8fb8ff", "#f2f2f2"]
OPERATORS = {"Naval Oceanographic Office": "US Navy (NAVOCEANO)"}
VARS   = ["temperature", "salinity", "density", "conductivity"]
NBINS  = 300      # track vertices (subsample the dense profile stream)
SURF_M = 15.0     # "near surface" depth cutoff (m) for track colouring / surface readings

_CTX = ssl.create_default_context()

# Generous Gulf-of-Mexico + approaches box. Only Gulf missions are fetched
# (see discover() below) — a fix outside this box is a bad GPS row from the DAC
# feed (observed once for ng1260: a single trailing fix near 144E, 13N —
# physically impossible for a ~1 kt Slocum glider to reach), not real transit.
GULF_BBOX = {"lat": (16.0, 31.0), "lon": (-99.0, -78.0)}

def in_gulf(la, lo):
    """Inside the box and not on Florida's Atlantic side, which the box also covers."""
    return (GULF_BBOX["lat"][0] <= la <= GULF_BBOX["lat"][1]
            and GULF_BBOX["lon"][0] <= lo <= GULF_BBOX["lon"][1]
            and not (la > 25.0 and lo > -81.0))

def get_csv(url, timeout=90):
    with urllib.request.urlopen(url, timeout=timeout, context=_CTX) as r:
        return list(csv.reader(io.StringIO(r.read().decode("utf-8"))))[2:]      # skip names + units rows

def discover():
    """Missions that reported in the last ACTIVE_DAYS and whose recent fixes are in the Gulf."""
    since = (datetime.now(timezone.utc) - timedelta(days=ACTIVE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = []
    for gid, inst, t0, t1, la0, la1, lo0, lo1 in (r for r in get_csv(CATALOG + since) if len(r) == 8):
        if gid.endswith("-delayed") or not re.fullmatch(r"[\w-]+-\d{8}T\d{4}", gid):
            continue
        try:       # cheap first pass: does the mission's whole extent touch the Gulf box at all?
            if (float(la0) > GULF_BBOX["lat"][1] or float(la1) < GULF_BBOX["lat"][0]
                    or float(lo0) > GULF_BBOX["lon"][1] or float(lo1) < GULF_BBOX["lon"][0]):
                continue
        except ValueError:
            continue
        day = (datetime.fromisoformat(t1.replace("Z", "+00:00")) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            fixes = [(float(r[1]), float(r[2])) for r in get_csv(LASTFIX.format(id=gid, since=day))
                     if r[1] not in ("", "NaN") and r[2] not in ("", "NaN")]
        except Exception as e:
            print(f"  {gid}: last fixes unreadable ({e}), skipped")
            continue
        # majority of the last day, so one bad GPS row cannot add or remove a mission
        if fixes and sum(in_gulf(*f) for f in fixes) > len(fixes) / 2:
            found.append((t1, t0, gid, inst))
    found = sorted(sorted(found, reverse=True)[:MAX_GLIDERS], key=lambda f: (f[1], f[2]))   # oldest mission first
    return [{"id": gid, "name": re.sub(r"-\d{8}T\d{4}$", "", gid), "operator": OPERATORS.get(inst, inst),
             "color": COLORS[i]} for i, (_, _, gid, inst) in enumerate(found)]

def fetch_rows(gid):
    with urllib.request.urlopen(ERDDAP.format(id=gid), timeout=240, context=_CTX) as r:
        text = r.read().decode('utf-8')
    rows = list(csv.reader(io.StringIO(text)))
    out = []
    for row in rows[2:]:                       # rows[0]=names, rows[1]=units
        if len(row) < 8:
            continue
        def fv(x):
            try:
                v = float(x)
                return None if v != v else v      # v != v  ->  NaN
            except (ValueError, TypeError):
                return None
        la, lo, dp = fv(row[1]), fv(row[2]), fv(row[3])
        if la is None or lo is None:
            continue
        if not (GULF_BBOX["lat"][0] <= la <= GULF_BBOX["lat"][1]
                and GULF_BBOX["lon"][0] <= lo <= GULF_BBOX["lon"][1]):
            continue
        out.append({"t": row[0], "la": la, "lo": lo, "dp": dp,
                    "temperature": fv(row[4]), "salinity": fv(row[5]),
                    "density": fv(row[6]), "conductivity": fv(row[7])})
    out.sort(key=lambda r: r["t"])
    return out

def mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None

def r3(x):
    return round(x, 3) if x is not None else None

def shallowest(rows, frac=0.2):
    """The shallowest fraction of a set of fixes — robust 'near surface' sample
    even when a bin lands mid-dive (avoids deep values leaking into surface stats)."""
    rr = sorted((r for r in rows if r["dp"] is not None), key=lambda r: r["dp"])
    if not rr:
        return rows
    return rr[:max(1, int(len(rr) * frac))]

def build_glider(g):
    rows = fetch_rows(g["id"])
    n = len(rows)
    if not n:
        raise RuntimeError(f"no rows for {g['id']}")

    # normalise conductivity to S/m — some operators report mS/cm (~10x); detect by magnitude
    cvals = sorted(r["conductivity"] for r in rows if r["conductivity"] is not None)
    cond_unit = "S m-1"
    if cvals and cvals[len(cvals) // 2] > 20:          # median > 20 -> mS/cm
        cond_unit = "mS/cm -> S m-1 (/10)"
        for r in rows:
            if r["conductivity"] is not None:
                r["conductivity"] /= 10.0

    # ── track: bin the time-ordered stream into ~NBINS vertices ──
    coords, vals, times = [], {v: [] for v in VARS}, []
    step = max(1, n // NBINS)
    for i in range(0, n, step):
        chunk = rows[i:i + step]
        la, lo = mean([c["la"] for c in chunk]), mean([c["lo"] for c in chunk])
        if la is None or lo is None:
            continue
        coords.append([round(lo, 4), round(la, 4)])
        times.append(chunk[len(chunk) // 2]["t"][:16])      # representative fix time for this point
        surf = shallowest(chunk)
        for v in VARS:
            vals[v].append(r3(mean([c[v] for c in surf])))

    # ── most-recent dive: last ~600 fixes binned by 5 m depth ──
    prof_rows = rows[-600:]
    profile = {"depth": [], **{v: [] for v in VARS}}
    for d in sorted(set(int(r["dp"] // 5) * 5 for r in prof_rows if r["dp"] is not None)):
        seg = [r for r in prof_rows if r["dp"] is not None and int(r["dp"] // 5) * 5 == d]
        profile["depth"].append(d)
        for v in VARS:
            profile[v].append(r3(mean([r[v] for r in seg])))

    surf_latest = shallowest(prof_rows)
    surface = {v: r3(mean([r[v] for r in surf_latest])) for v in VARS}
    last = rows[-1]
    max_depth = max((r["dp"] for r in rows if r["dp"] is not None), default=None)

    track = {"type": "Feature",
             "geometry": {"type": "LineString", "coordinates": coords},
             "properties": {"kind": "track", "id": g["name"], "operator": g["operator"],
                            "color": g["color"], "dataset": g["id"], "vals": vals, "times": times}}
    now = {"type": "Feature",
           "geometry": {"type": "Point", "coordinates": [round(last["lo"], 4), round(last["la"], 4)]},
           "properties": {"kind": "now", "id": g["name"], "operator": g["operator"],
                          "color": g["color"], "dataset": g["id"], "time": last["t"],
                          "n": n, "maxDepth": round(max_depth, 1) if max_depth else None,
                          "surface": surface, "profile": profile}}
    return track, now, {"id": g["name"], "n": n, "time": last["t"]}

def main():
    print("Finding active Gulf gliders in the IOOS DAC catalog ...")
    gliders = discover()
    if not gliders:
        # keep the last file: its age then shows as a glider warning/failure in check_health.py
        print(f"No Gulf mission has reported in {ACTIVE_DAYS} days; keeping the previous file.")
        return
    try:
        old = json.loads(OUT.read_text(encoding="utf-8"))["features"]
    except Exception:
        old = []
    feats, fresh = [], 0
    for g in gliders:
        try:
            tr, nw, s = build_glider(g)
            feats += [tr, nw]
            fresh += 1
            print(f"  {s['id']:12s}  {s['n']:6d} fixes   latest {s['time']}")
        except Exception as e:      # one mission failing must not cost the others
            kept = [f for f in old if f["properties"].get("dataset") == g["id"]]
            feats += kept
            print(f"  {g['id']}: fetch failed ({e}); {'kept its previous track' if kept else 'left out'}")
    if not fresh:
        raise SystemExit("every glider fetch failed; previous file left as it was")
    fc = {"type": "FeatureCollection", "features": feats}
    OUT.write_text(json.dumps(fc), encoding='utf-8')
    print(f"Written -> {OUT}  ({OUT.stat().st_size // 1024} KB)")

if __name__ == "__main__":
    main()
