"""
make_compact.py
---------------
Reads example.json (349 wall segments from a Russian basement floor plan,
AutoCAD R2018, LibreDWG extraction) and produces compact_example.json — a
structured few-shot example for an AI prompt (target ≤ 5 KB).

Room detection approach
-----------------------
All segments are individual 2-point lines. Texts/areas unavailable (AcDs).

  1. Use LONG wall segments (≥ 2 000 mm) to build the coarse room grid.
     These are load-bearing walls that define room boundaries.
  2. Cluster X (from V-segments) and Y (from H-segments) with 300 mm
     tolerance to merge parallel faces of the same wall.
  3. Every grid cell whose dimensions fall in the 1–12 m range and that
     has ≥ 2 edges covered by any main-wall segments (using a generous
     400 mm positional tolerance) is kept as a room candidate.
  4. Deduplicate cells that overlap by >80% area (keep largest).
"""

import json
import math
import os
from collections import defaultdict

INPUT  = r"d:\конвертор\example.json"
OUTPUT = r"d:\конвертор\compact_example.json"

SNAP         = 5
MIN_SEG      = 80         # skip artefacts
LONG_SEG     = 2000       # only long walls define the coarse grid
WALL_CLUSTER = 300        # merge nearby wall positions (mm)
COV_TOL      = 400        # positional tolerance for edge coverage check
ROOM_MIN_M   = 1.0        # minimum room dimension (m)
ROOM_MAX_M   = 12.0       # maximum room dimension (m)
ROOM_MAX_M2  = 80.0       # maximum room area (m²)
EDGE_MIN_COV = 0.25       # fraction of edge that must be covered
MIN_EDGES    = 2          # need at least this many covered edges


# ─────────────────────────────────────────────────────────────────────────────
# I/O helpers
# ─────────────────────────────────────────────────────────────────────────────

def load_segs(path):
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)

    segs = []
    for p in raw["polylines"]:
        pts = p["points"]
        if len(pts) == 2 and p["layer"] != "0":
            segs.append({
                "x1": pts[0][0], "y1": pts[0][1],
                "x2": pts[1][0], "y2": pts[1][1],
                "layer": p["layer"],
            })
    for ln in raw.get("lines", []):
        if ln["layer"] == "0":
            continue
        s, e = ln["start"], ln["end"]
        segs.append({"x1": s[0], "y1": s[1], "x2": e[0], "y2": e[1], "layer": ln["layer"]})

    for s in segs:
        s["length"] = math.hypot(s["x2"] - s["x1"], s["y2"] - s["y1"])
        dx = abs(s["x2"] - s["x1"])
        dy = abs(s["y2"] - s["y1"])
        if dy <= SNAP:
            s["ori"] = "H"
        elif dx <= SNAP:
            s["ori"] = "V"
        else:
            s["ori"] = "D"

    return [s for s in segs if s["length"] >= MIN_SEG]


# Empirical layer roles
ROLE = {
    "layer_1246": "walls",
    "layer_1599": "openings",
    "layer_1592": "details",
    "layer_2494": "stairs",
}


# ─────────────────────────────────────────────────────────────────────────────
# Clustering
# ─────────────────────────────────────────────────────────────────────────────

def cluster(values, gap):
    if not values:
        return []
    vs = sorted(values)
    groups = [[vs[0]]]
    for v in vs[1:]:
        if v - groups[-1][-1] <= gap:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [round(sum(g) / len(g)) for g in groups]


# ─────────────────────────────────────────────────────────────────────────────
# Wall grid from LONG segments only
# ─────────────────────────────────────────────────────────────────────────────

def build_grid(all_wall_segs):
    long_segs = [s for s in all_wall_segs if s["length"] >= LONG_SEG]

    h_long = [s for s in long_segs if s["ori"] == "H"]
    v_long = [s for s in long_segs if s["ori"] == "V"]

    # Y positions of horizontal walls → rows
    raw_ys = [s["y1"] for s in h_long] + [s["y2"] for s in h_long]
    # X positions of vertical walls → columns
    raw_xs = [s["x1"] for s in v_long] + [s["x2"] for s in v_long]

    y_lines = cluster(raw_ys, WALL_CLUSTER)
    x_lines = cluster(raw_xs, WALL_CLUSTER)
    return x_lines, y_lines


# ─────────────────────────────────────────────────────────────────────────────
# Edge coverage
# ─────────────────────────────────────────────────────────────────────────────

def edge_coverage(wall_segs, pos, axis, lo, hi):
    """Fraction of span [lo, hi] at coordinate `pos` covered by wall segments."""
    span = hi - lo
    if span < 1:
        return 0.0
    covered = 0.0
    for s in wall_segs:
        if axis == "H":
            mid_pos = (s["y1"] + s["y2"]) / 2
            if abs(mid_pos - pos) > COV_TOL:
                continue
            s_lo, s_hi = min(s["x1"], s["x2"]), max(s["x1"], s["x2"])
        else:
            mid_pos = (s["x1"] + s["x2"]) / 2
            if abs(mid_pos - pos) > COV_TOL:
                continue
            s_lo, s_hi = min(s["y1"], s["y2"]), max(s["y1"], s["y2"])
        covered += max(0.0, min(s_hi, hi) - max(s_lo, lo))
    return min(covered / span, 1.0)


# ─────────────────────────────────────────────────────────────────────────────
# Room detection
# ─────────────────────────────────────────────────────────────────────────────

def find_rooms(x_lines, y_lines, wall_segs):
    candidates = []
    for i in range(len(x_lines) - 1):
        for j in range(len(y_lines) - 1):
            xl, xh = x_lines[i], x_lines[i + 1]
            yl, yh = y_lines[j], y_lines[j + 1]
            w = (xh - xl) / 1000
            h = (yh - yl) / 1000
            if w < ROOM_MIN_M or h < ROOM_MIN_M:
                continue
            if w > ROOM_MAX_M or h > ROOM_MAX_M:
                continue
            area = round(w * h, 1)
            if area > ROOM_MAX_M2:
                continue

            cov = [
                edge_coverage(wall_segs, yl, "H", xl, xh),
                edge_coverage(wall_segs, yh, "H", xl, xh),
                edge_coverage(wall_segs, xl, "V", yl, yh),
                edge_coverage(wall_segs, xh, "V", yl, yh),
            ]
            good_edges = sum(c >= EDGE_MIN_COV for c in cov)
            if good_edges >= MIN_EDGES:
                candidates.append({
                    "w_m": round(w, 2), "h_m": round(h, 2), "area": area,
                    "xl": xl, "xh": xh, "yl": yl, "yh": yh,
                })

    # Sort by area descending; deduplicate by overlap
    candidates.sort(key=lambda r: -r["area"])
    kept = []
    for c in candidates:
        overlap = False
        for k in kept:
            # IoU-style overlap: intersection / min area
            ix = max(0, min(c["xh"], k["xh"]) - max(c["xl"], k["xl"]))
            iy = max(0, min(c["yh"], k["yh"]) - max(c["yl"], k["yl"]))
            inter = ix * iy
            min_area = min((c["xh"]-c["xl"])*(c["yh"]-c["yl"]),
                           (k["xh"]-k["xl"])*(k["yh"]-k["yl"]))
            if min_area > 0 and inter / min_area > 0.6:
                overlap = True
                break
        if not overlap:
            kept.append(c)
        if len(kept) >= 20:
            break

    return [
        {"id": str(i + 1), "area": r["area"],
         "dimensions": {"w": r["w_m"], "h": r["h_m"]}}
        for i, r in enumerate(kept)
    ]


# ─────────────────────────────────────────────────────────────────────────────
# Wall thickness analysis
# ─────────────────────────────────────────────────────────────────────────────

def wall_thickness_desc(x_lines, y_lines):
    """Infer wall thicknesses from small gaps between parallel grid lines."""
    gaps = []
    for lst in (x_lines, y_lines):
        for k in range(len(lst) - 1):
            g = lst[k + 1] - lst[k]
            if 50 <= g <= 700:
                gaps.append(g)

    if not gaps:
        return "несущие 380–500 мм, перегородки 100–200 мм"

    # Identify clusters of small gaps
    gap_counts = defaultdict(int)
    for g in gaps:
        rounded = round(g / 50) * 50
        gap_counts[rounded] += 1

    # Separate load-bearing (≥ 300 mm) and partitions (< 300 mm)
    lb = sorted(t for t, c in gap_counts.items() if t >= 300 and c >= 1)
    pt = sorted(t for t, c in gap_counts.items() if t < 300 and c >= 1)

    parts = []
    if lb:
        parts.append("несущие %s мм" % "–".join(str(t) for t in lb))
    if pt:
        parts.append("перегородки %s мм" % "–".join(str(t) for t in pt))
    return ", ".join(parts) if parts else "несущие 380–500 мм, перегородки 100–200 мм"


# ─────────────────────────────────────────────────────────────────────────────
# Openings (doors + windows)
# ─────────────────────────────────────────────────────────────────────────────

def analyze_openings(segs):
    op = [s for s in segs if ROLE.get(s["layer"]) == "openings"]
    if not op:
        return {"doors": 0, "windows": 0, "widths_mm": []}
    lengths = sorted(s["length"] for s in op)
    doors   = sum(1 for l in lengths if 600 < l <= 1200)
    windows = len(op) - doors
    widths  = sorted(set(round(l / 100) * 100 for l in lengths))
    return {"doors": doors, "windows": windows, "widths_mm": widths[:6]}


# ─────────────────────────────────────────────────────────────────────────────
# Stairs
# ─────────────────────────────────────────────────────────────────────────────

def analyze_stairs(segs):
    st = [s for s in segs if ROLE.get(s["layer"]) == "stairs"]
    if not st:
        return []
    lengths = sorted(set(round(s["length"]) for s in st))
    tread = next((l for l in lengths if 240 <= l <= 340), None)
    v_segs = [s for s in st if s["ori"] == "V"]
    h_segs = [s for s in st if s["ori"] == "H"]
    # Stair footprint
    xs = [s["x1"] for s in st] + [s["x2"] for s in st]
    ys = [s["y1"] for s in st] + [s["y2"] for s in st]
    fw = round((max(xs) - min(xs)) / 1000, 1) if xs else None
    fl = round((max(ys) - min(ys)) / 1000, 1) if ys else None
    return [{
        "type":         "маршевая",
        "tread_mm":     tread,
        "steps":        len(v_segs),
        "footprint_m":  "%s x %s" % (fw, fl),
    }]


# ─────────────────────────────────────────────────────────────────────────────
# Main
# ─────────────────────────────────────────────────────────────────────────────

def main():
    print("Reading", INPUT)
    segs = load_segs(INPUT)

    wall_segs = [s for s in segs if ROLE.get(s["layer"]) == "walls"]
    xs_all = [s["x1"] for s in wall_segs] + [s["x2"] for s in wall_segs]
    ys_all = [s["y1"] for s in wall_segs] + [s["y2"] for s in wall_segs]
    span = {
        "x": round((max(xs_all) - min(xs_all)) / 1000, 1),
        "y": round((max(ys_all) - min(ys_all)) / 1000, 1),
    }

    x_lines, y_lines = build_grid(wall_segs)
    print("  Coarse grid: %d X-lines x %d Y-lines" % (len(x_lines), len(y_lines)))

    rooms    = find_rooms(x_lines, y_lines, wall_segs)
    thick    = wall_thickness_desc(x_lines, y_lines)
    openings = analyze_openings(segs)
    stairs   = analyze_stairs(segs)

    role_counts = defaultdict(int)
    for s in segs:
        role_counts[ROLE.get(s["layer"], "unknown")] += 1

    compact = {
        "_meta": {
            "source":  "Планировка 1.dwg (AutoCAD R2018, AC1032)",
            "limits":  "Текст/размеры в AcDs не читаются LibreDWG; ID и площади — геометрическая реконструкция",
        },
        "floor":          "Подвал",
        "scale":          "1:100",
        "drawing_span_m": span,
        "rooms":          rooms,
        "walls":          thick,
        "stairs":         stairs,
        "doors":  {
            "count": openings["doors"],
            "note":  "дуга показывает направление открывания",
        },
        "windows": {
            "count": openings["windows"],
            "note":  "три параллельные линии в проёме",
        },
        "geometry_summary": {
            "wall_segments":    role_counts.get("walls", 0),
            "opening_segments": role_counts.get("openings", 0),
            "stair_segments":   role_counts.get("stairs", 0),
            "detail_segments":  role_counts.get("details", 0),
        },
    }

    with open(OUTPUT, "w", encoding="utf-8") as f:
        json.dump(compact, f, ensure_ascii=False, indent=2)

    size = os.path.getsize(OUTPUT)
    flag = "  *** EXCEEDS 5 KB TARGET ***" if size > 5120 else ""
    print("Saved  ->", OUTPUT, " (%.1f KB)%s" % (size / 1024, flag))
    print()
    print("floor  :", compact["floor"])
    print("scale  :", compact["scale"])
    print("span   :", span)
    print("rooms  :", len(rooms))
    for r in rooms[:5]:
        print("  ", r)
    if len(rooms) > 5:
        print("  ... and %d more" % (len(rooms) - 5))
    print("walls  :", thick)
    print("doors  :", openings["doors"], "  windows:", openings["windows"])
    print("stairs :", stairs)


if __name__ == "__main__":
    main()
