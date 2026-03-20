"""
extract_json.py
Reads a DWG file (Планировка_1.dwg) and extracts:
  - lines, polylines, texts, dimensions
  
Pipeline:
  1. Convert DWG -> LibreDWG JSON via dwgread.exe (LibreDWG)
  2. Parse JSON and extract entities
  3. Save to example.json

NOTE: For AutoCAD R2018 (AC1032) files, texts and dimensions may be stored
in the AcDs application data section which LibreDWG does not yet support.
"""

import json
import os
import subprocess
import sys
import tempfile

DWG_PATH = r"c:\Users\Dmitriy\Downloads\Планировка 1.dwg"
OUTPUT_PATH = r"d:\конвертор\example.json"
DWGREAD_EXE = r"C:\Users\Dmitriy\Downloads\libredwg-win64\dwgread.exe"
DWG2DXF_EXE = r"C:\Users\Dmitriy\Downloads\libredwg-win64\dwg2dxf.exe"


# ── helpers ──────────────────────────────────────────────────────────────────

def run_dwgread_json(dwg_path: str) -> dict:
    """Convert DWG to LibreDWG JSON, return parsed dict."""
    tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
    tmp.close()
    result = subprocess.run(
        [DWGREAD_EXE, "-O", "JSON", "-o", tmp.name, dwg_path],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if not os.path.exists(tmp.name) or os.path.getsize(tmp.name) == 0:
        raise RuntimeError(f"dwgread failed (exit {result.returncode}):\n{result.stderr[:400]}")
    with open(tmp.name, "r", encoding="utf-8", errors="replace") as f:
        data = json.load(f)
    os.unlink(tmp.name)
    return data


def build_layer_map(objects: list) -> dict:
    """
    Build handle_last_int -> layer name mapping.

    In LibreDWG JSON, LAYER.handle = [0, code, abs_handle]
    and entity.layer  = [5, code, abs_handle, abs_handle].
    The unique key is the absolute handle (last element).
    """
    layers = {}
    for obj in objects:
        if obj.get("object") == "LAYER":
            h = obj.get("handle", [])
            name = obj.get("name", "")
            if h:
                layers[h[-1]] = name if name else f"layer_{h[-1]}"
    return layers


def resolve_layer(layer_ref, layer_map: dict) -> str:
    if isinstance(layer_ref, str):
        return layer_ref
    if isinstance(layer_ref, list) and layer_ref:
        key = layer_ref[-1]
        return layer_map.get(key, f"layer_{key}")
    return str(layer_ref)


# ── entity extractors ─────────────────────────────────────────────────────────

def extract_from_json(raw: dict) -> dict:
    objects = raw.get("OBJECTS", [])
    layer_map = build_layer_map(objects)

    lines = []
    texts = []
    dimensions = []
    polylines = []

    for obj in objects:
        etype = obj.get("entity", obj.get("object", ""))
        layer = resolve_layer(obj.get("layer", ""), layer_map)

        if etype == "LINE":
            start = obj.get("start", [0, 0, 0])
            end = obj.get("end", [0, 0, 0])
            lines.append({
                "start": [round(float(v), 6) for v in (start + [0, 0, 0])[:3]],
                "end":   [round(float(v), 6) for v in (end   + [0, 0, 0])[:3]],
                "layer": layer,
            })

        elif etype in ("TEXT", "ATTRIB"):
            pos = obj.get("insertion_pt", obj.get("ins_pt", [0, 0, 0]))
            texts.append({
                "type": etype,
                "text": obj.get("text_value", obj.get("text", "")),
                "position": [round(float(v), 6) for v in (pos + [0, 0, 0])[:3]],
                "layer": layer,
            })

        elif etype == "MTEXT":
            pos = obj.get("insertion_pt", [0, 0, 0])
            texts.append({
                "type": "MTEXT",
                "text": obj.get("text", ""),
                "position": [round(float(v), 6) for v in (pos + [0, 0, 0])[:3]],
                "layer": layer,
            })

        elif etype == "DIMENSION":
            dim_data = {
                "layer": layer,
                "dimtype": obj.get("flag1"),
            }
            for field in ("text_midpt", "def_pt", "13_pt", "14_pt"):
                val = obj.get(field)
                if val:
                    dim_data[field] = [round(float(v), 6) for v in (val + [0])[:3]]
            dim_data["measurement"] = obj.get("actual_measurement")
            dimensions.append(dim_data)

        elif etype == "LWPOLYLINE":
            pts = obj.get("points", [])
            polylines.append({
                "type": "LWPOLYLINE",
                "closed": bool(obj.get("flag", 0) & 1),
                "points": [[round(float(p[0]), 6), round(float(p[1]), 6)] for p in pts],
                "layer": layer,
            })

        elif etype in ("POLYLINE_2D", "POLYLINE"):
            polylines.append({
                "type": etype,
                "closed": bool(obj.get("flag", 0) & 1),
                "points": [],
                "layer": layer,
                "_handle": obj.get("handle"),
            })

        elif etype == "VERTEX_2D":
            if polylines:
                pt = obj.get("point", [0, 0, 0])
                polylines[-1]["points"].append(
                    [round(float(pt[0]), 6), round(float(pt[1]), 6)]
                )

    # clean up internal helper keys, add num_points
    for pl in polylines:
        pl.pop("_handle", None)
        pl["num_points"] = len(pl["points"])

    return {
        "lines":      lines,
        "texts":      texts,
        "dimensions": dimensions,
        "polylines":  polylines,
    }


# ── also read DXF via ezdxf for cross-validation ─────────────────────────────

def read_dxf_ezdxf() -> dict | None:
    """
    Convert DWG -> DXF via dwg2dxf then read with ezdxf.
    Returns entity dict or None on failure.
    """
    try:
        import ezdxf
    except ImportError:
        return None

    tmp_dir = tempfile.mkdtemp()
    dxf_path = os.path.join(tmp_dir, "converted.dxf")
    res = subprocess.run(
        [DWG2DXF_EXE, "-y", "-o", dxf_path, DWG_PATH],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if not os.path.exists(dxf_path):
        return None

    try:
        doc = ezdxf.readfile(dxf_path)
    except Exception:
        return None

    lines, texts, dimensions, polylines = [], [], [], []
    for entity in doc.modelspace():
        dxftype = entity.dxftype()
        layer = entity.dxf.layer

        def v3(v):
            return [round(float(v[0]), 6), round(float(v[1]), 6), round(float(v[2]), 6)]

        if dxftype == "LINE":
            lines.append({"start": v3(entity.dxf.start), "end": v3(entity.dxf.end), "layer": layer})

        elif dxftype == "TEXT":
            texts.append({"type": "TEXT", "text": entity.dxf.text, "position": v3(entity.dxf.insert), "layer": layer})

        elif dxftype == "MTEXT":
            pos = v3(entity.dxf.insert) if entity.dxf.hasattr("insert") else [0, 0, 0]
            texts.append({"type": "MTEXT", "text": entity.plain_mtext(), "position": pos, "layer": layer})

        elif dxftype == "DIMENSION":
            d = {"layer": layer, "dimtype": int(entity.dxf.dimtype) if entity.dxf.hasattr("dimtype") else None}
            for attr in ("text_midpoint", "defpoint", "defpoint2", "defpoint3"):
                if entity.dxf.hasattr(attr):
                    d[attr] = v3(getattr(entity.dxf, attr))
            try:
                d["measurement"] = round(float(entity.get_measurement()), 6)
            except Exception:
                d["measurement"] = None
            dimensions.append(d)

        elif dxftype in ("LWPOLYLINE", "POLYLINE"):
            pts = []
            if dxftype == "LWPOLYLINE":
                pts = [[round(float(p[0]), 6), round(float(p[1]), 6)] for p in entity.get_points()]
            else:
                pts = [v3(vt.dxf.location) for vt in entity.vertices]
            polylines.append({"type": dxftype, "closed": bool(entity.closed), "points": pts, "layer": layer})

    return {"lines": lines, "texts": texts, "dimensions": dimensions, "polylines": polylines}


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    print(f"Input:  {DWG_PATH}")
    print(f"Output: {OUTPUT_PATH}")
    print()

    # Step 1: LibreDWG JSON extraction (primary)
    print("[1/2] dwgread -> LibreDWG JSON ...")
    raw = run_dwgread_json(DWG_PATH)
    data = extract_from_json(raw)

    # Step 2: ezdxf cross-read for additional entities
    print("[2/2] dwg2dxf -> DXF -> ezdxf ...")
    dxf_data = read_dxf_ezdxf()
    if dxf_data:
        # Merge unique entries (prefer LibreDWG but add any ezdxf extras)
        for key in ("lines", "texts", "dimensions"):
            existing = set(json.dumps(e, sort_keys=True) for e in data[key])
            for e in dxf_data[key]:
                s = json.dumps(e, sort_keys=True)
                if s not in existing:
                    data[key].append(e)
                    existing.add(s)
        # polylines already covered
    print()

    # Statistics
    total = sum(len(v) for v in data.values())
    print(f"  Lines:      {len(data['lines'])}")
    print(f"  Texts:      {len(data['texts'])}")
    print(f"  Dimensions: {len(data['dimensions'])}")
    print(f"  Polylines:  {len(data['polylines'])}")
    print(f"  TOTAL:      {total}")

    if len(data["texts"]) == 0:
        print()
        print("  NOTE: No texts/dimensions found.")
        print("  AutoCAD R2018 stores them in the AcDs section,")
        print("  which LibreDWG does not yet support fully.")

    # Save
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print()
    print(f"Saved -> {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
