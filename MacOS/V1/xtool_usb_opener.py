#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Amon's xTool USB Opener (macOS)
===============================
Bringt alle .xcs-Projekte eines USB-Sticks oder eines lokalen Ordners auf EINE
Leinwand in xTool Studio – für den xTool S1 oder den xTool M1 Ultra.

So geht das Tool vor:
  1. Die gewählten .xcs-Dateien werden gelesen (sie sind JSON).
  2. Alle Designs werden automatisch nebeneinander angeordnet (ohne Überlappung)
     und zu einer neuen Projektdatei zusammengeführt. Optional wird eine weitere
     Leinwand begonnen, sobald die aktuelle voll ist.
     Die Bearbeitungsparameter jedes Objekts (Schneiden, Gravieren, Linien-
     gravur, Leistung, Geschwindigkeit ...) werden dabei mitgenommen.
  3. Das gewählte Gerät (S1 / M1 Ultra) und das Material (Standard:
     1/8" (3 mm) Basswood Plywood) werden in die neue Datei eingetragen.
  4. Die neue Datei wird in xTool Studio geöffnet.
Die Originaldateien werden nie verändert.
Ergebnis + Bericht liegen in  ~/Documents/Amon's xTool USB Opener/

Start:    python3 xtool_usb_opener.py
Benötigt: Python 3.9+ mit Tkinter (keine weiteren Pakete).
"""

import copy
import json
import math
import os
import plistlib
import re
import subprocess
import sys
import time
import uuid
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

APP_TITLE = "Amon's xTool USB Opener"

# Mögliche Programmnamen, werden der Reihe nach probiert.
# Falls dein Programm anders heißt: unten im Fenster auf "Programm…" klicken.
APP_NAMEN = ["xTool Studio", "xTool Creative Space", "XCS"]

CONFIG_PFAD = Path.home() / ".xtool_usb_opener.json"
AUSGABE_ORDNER = Path.home() / "Documents" / APP_TITLE
VOLUMES_PFAD = Path("/Volumes")
UEBERSPRINGEN = {
    ".Trashes", ".Spotlight-V100", ".fseventsd", ".TemporaryItems",
    "System Volume Information", "$RECYCLE.BIN",
}
POLL_MS = 2000            # So oft wird geprüft, ob ein Stick ein-/ausgesteckt wurde
STANDARD_ABSTAND = 10     # mm zwischen den Designs

# Geräte, die im Fenster wählbar sind: Erkennung in einer Datei (Feld "extName"
# bzw. Geräte-IDs) und Arbeitsfläche in mm (Laser-Modus, Herstellerangaben).
GERAETE = {
    "xTool S1": {"patterns": [r"\bs1\b"], "area": (498, 319)},
    "xTool M1 Ultra": {"patterns": [r"m1[\s_\-]*ultra"], "area": (300, 300)},
}
AUTO_GERAET = "Automatisch (Gerät aus den Dateien)"
AUTO_FLAECHE = (400, 300)

MATERIAL_BASSWOOD = '1/8" (3 mm) Basswood Plywood'
MATERIAL_UNVERAENDERT = "Wie in den Dateien (nicht ändern)"
# Woran man in einer Vorlage-Datei das Material erkennt (xTool-Materialcode / Name)
MATERIAL_HINT = re.compile(r"PL002-01|basswood", re.IGNORECASE)


# --------------------------------------------------------------------------
# Allgemeine Hilfsfunktionen
# --------------------------------------------------------------------------
def load_config():
    try:
        return json.loads(CONFIG_PFAD.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg):
    try:
        CONFIG_PFAD.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def fmt_size(num):
    if not num:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1000:
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1000
    return f"{num:.1f} PB"


def is_xcs(path: Path) -> bool:
    name = path.name
    # "._datei.xcs" sind unsichtbare macOS-Metadaten auf FAT/exFAT-Sticks
    return name.lower().endswith(".xcs") and not name.startswith(".")


def find_xcs(root: Path, recursive: bool):
    files = []
    if not recursive:
        try:
            for entry in sorted(root.iterdir()):
                if entry.is_file() and is_xcs(entry):
                    files.append(entry)
        except OSError:
            pass
        return files

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d not in UEBERSPRINGEN
        )
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            if is_xcs(p):
                files.append(p)
    return files


def app_available(name: str) -> bool:
    try:
        return subprocess.run(["open", "-Ra", name], capture_output=True).returncode == 0
    except OSError:
        return False


def resolve_app(cfg):
    saved = cfg.get("app")
    if saved and (Path(saved).exists() or app_available(saved)):
        return saved
    for name in APP_NAMEN:
        if app_available(name):
            return name
    return None


# --------------------------------------------------------------------------
# .xcs lesen, Geräte erkennen, zusammenführen
# --------------------------------------------------------------------------
# Aufbau (laut Community-Dokumentation, JSON):
#   extName / extId          -> Gerät, für das das Projekt gespeichert wurde
#   canvas[n].displays       -> Formen/Bilder/Texte (x, y, width, height, id, offsetX/Y ...)
#   device                   -> Geräteeinstellungen
#   device.data (Map)        -> Bearbeitungsparameter: [Leinwand-ID] -> displays (Map)
#                               -> [Objekt-ID] -> processingType, Leistung, Speed ...
# Das Format ist nicht offiziell dokumentiert; der Code arbeitet deshalb vorsichtig
# und schreibt einen Bericht mit allem, was auffällt.
def load_xcs(path: Path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def _num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_map(obj):
    return isinstance(obj, dict) and obj.get("dataType") == "Map" and isinstance(obj.get("value"), list)


def _is_pair(p):
    return isinstance(p, list) and len(p) == 2


def _device_id(project):
    dev = project.get("device") if isinstance(project, dict) else None
    return dev.get("id") if isinstance(dev, dict) else None


def device_text(proj):
    parts = []
    if isinstance(proj, dict):
        for key in ("extName", "extId"):
            if isinstance(proj.get(key), str):
                parts.append(proj[key])
        dev = proj.get("device")
        if isinstance(dev, dict):
            for key in ("id", "name", "model", "deviceName"):
                if isinstance(dev.get(key), str):
                    parts.append(dev[key])
    return " ".join(parts).lower()


def matches_device(proj, label):
    text = device_text(proj)
    patterns = GERAETE.get(label, {}).get("patterns", [])
    return any(re.search(pattern, text) for pattern in patterns)


def describe_device(proj):
    name = proj.get("extName") if isinstance(proj, dict) and isinstance(proj.get("extName"), str) else ""
    dev_id = _device_id(proj)
    if name and dev_id:
        return f"{name} ({dev_id})"
    return name or (str(dev_id) if dev_id else "")


def _param_ids(proj):
    """IDs aller Objekte, für die Bearbeitungsparameter gespeichert sind."""
    ids = set()
    dev = proj.get("device") if isinstance(proj, dict) else None
    dd = dev.get("data") if isinstance(dev, dict) else None
    if _is_map(dd):
        for e in dd["value"]:
            if _is_pair(e) and isinstance(e[1], dict):
                for field in ("displays", "data"):
                    m = e[1].get(field)
                    if _is_map(m):
                        ids.update(p[0] for p in m["value"] if isinstance(p, list) and p)
    return ids


def make_snapshot(proj):
    """
    Merkt sich Gerät, Lasermodul, Material und die Standard-Einstellungen je
    Bearbeitungsart einer Datei als wiederverwendbare Vorlage.
    """
    dev = proj.get("device") if isinstance(proj, dict) else None
    if not isinstance(dev, dict):
        return None
    meta = {k: v for k, v in dev.items() if k != "data"}

    # Objekt-IDs: Designs der Leinwände + Schlüssel der "displays"-Maps
    # (Einträge in "data", die keine Objekt-ID sind, z. B. Material, bleiben erhalten)
    obj_ids = set()
    for c in proj.get("canvas") or []:
        if isinstance(c, dict):
            obj_ids.update(d.get("id") for d in (c.get("displays") or []) if isinstance(d, dict))
    dd = dev.get("data")
    if _is_map(dd):
        for e in dd["value"]:
            if _is_pair(e) and isinstance(e[1], dict) and _is_map(e[1].get("displays")):
                obj_ids.update(p[0] for p in e[1]["displays"]["value"] if isinstance(p, list) and p)

    entry, blocks = {}, {}
    if _is_map(dd):
        for e in dd["value"]:
            if not (_is_pair(e) and isinstance(e[1], dict)):
                continue
            if not entry:
                # Leinwand-Einstellungen (ohne die Parameter einzelner Objekte)
                for key, val in e[1].items():
                    if key == "displays":
                        continue
                    if _is_map(val):
                        kept = [p for p in val["value"]
                                if not (isinstance(p, list) and p and p[0] in obj_ids)]
                        if val["value"] and not kept:
                            continue
                        val = {**val, "value": kept}
                    entry[key] = copy.deepcopy(val)
            for field in ("displays", "data"):
                m = e[1].get(field)
                if _is_map(m):
                    for p in m["value"]:
                        if _is_pair(p) and isinstance(p[1], dict):
                            ptype = p[1].get("processingType")
                            if isinstance(ptype, str) and ptype not in blocks:
                                blocks[ptype] = copy.deepcopy(p[1])

    if not meta and not proj.get("extName"):
        return None
    try:
        hint = bool(MATERIAL_HINT.search(json.dumps(proj, ensure_ascii=False)))
    except (TypeError, ValueError):
        hint = False
    return {
        "extId": proj.get("extId"),
        "extName": proj.get("extName"),
        "device": meta,
        "entry": entry,
        "blocks": blocks,
        "material_hint": hint,
    }


def display_bbox(d):
    """Umgebendes Rechteck (x1, y1, x2, y2) eines Designs, inkl. Drehung."""
    if not all(_num(d.get(k)) for k in ("x", "y", "width", "height")):
        return None
    x, y, w, h = d["x"], d["y"], d["width"], d["height"]
    angle = d.get("angle", 0)
    if _num(angle) and angle % 360 != 0:
        rad = math.radians(angle)
        c, s = abs(math.cos(rad)), abs(math.sin(rad))
        bw, bh = w * c + h * s, w * s + h * c
        cx, cy = x + w / 2, y + h / 2
        return (cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2)
    return (x, y, x + w, y + h)


def union_bbox(displays):
    boxes = [b for b in (display_bbox(d) for d in displays) if b]
    if not boxes:
        return None
    return (
        min(b[0] for b in boxes), min(b[1] for b in boxes),
        max(b[2] for b in boxes), max(b[3] for b in boxes),
    )


def _remap_param_keys(obj, mapping):
    """Benennt Objekt-IDs in den Parameter-Maps um (bei doppelten IDs)."""
    if _is_map(obj):
        for pair in obj["value"]:
            if _is_pair(pair):
                if pair[0] in mapping:
                    pair[0] = mapping[pair[0]]
                _remap_param_keys(pair[1], mapping)
    elif isinstance(obj, dict):
        for v in obj.values():
            _remap_param_keys(v, mapping)
    elif isinstance(obj, list):
        for v in obj:
            _remap_param_keys(v, mapping)


def _fold_device_data(dst_device, src_device, src_canvas_ids, dst_canvas_id):
    """Übernimmt die Bearbeitungsparameter einer Quelldatei in die Zieldatei."""
    if not isinstance(dst_device, dict) or not isinstance(src_device, dict):
        return
    dst_dd, src_dd = dst_device.get("data"), src_device.get("data")
    if not (_is_map(dst_dd) and _is_map(src_dd)):
        return
    dst_entries = dst_dd["value"]
    index = {e[0]: i for i, e in enumerate(dst_entries) if _is_pair(e)}

    for entry in src_dd["value"]:
        if not _is_pair(entry):
            continue
        key, val = entry
        if key in src_canvas_ids and isinstance(val, dict):
            # Parameter, die nach Leinwand gruppiert sind -> in die Zielleinwand
            if dst_canvas_id in index:
                target = dst_entries[index[dst_canvas_id]][1]
                for field in ("displays", "data"):
                    if not _is_map(val.get(field)):
                        continue
                    if _is_map(target.get(field)):
                        have = {p[0] for p in target[field]["value"] if isinstance(p, list) and p}
                        target[field]["value"].extend(
                            copy.deepcopy(p) for p in val[field]["value"]
                            if isinstance(p, list) and p and p[0] not in have
                        )
                    else:
                        target[field] = copy.deepcopy(val[field])
            else:
                dst_entries.append([dst_canvas_id, copy.deepcopy(val)])
                index[dst_canvas_id] = len(dst_entries) - 1
        elif key not in index:
            # Parameter direkt nach Objekt-ID
            dst_entries.append([key, copy.deepcopy(val)])
            index[key] = len(dst_entries) - 1


def apply_profile(merged, profile, target_id, use_material=True, apply_all=False):
    """
    Trägt das gewählte Gerät (und Material) in die zusammengeführte Datei ein.
    use_material:  Leinwand-Einstellungen/Material aus der Vorlage übernehmen
                   (sonst bleiben die Einstellungen aus den Dateien).
    apply_all:     Standard-Einstellungen des Materials je Bearbeitungsart auf
                   alle Objekte anwenden (überschreibt Leistung/Speed).
    Gibt Statistik zurück: {"replaced": n, "unmatched": [Bearbeitungsarten]}.
    """
    old_dev = merged.get("device") if isinstance(merged.get("device"), dict) else {}
    old_entry = {}
    dd = old_dev.get("data")
    if _is_map(dd):
        for e in dd["value"]:
            if _is_pair(e) and e[0] == target_id and isinstance(e[1], dict):
                old_entry = e[1]
                break

    if use_material:
        entry = copy.deepcopy(profile.get("entry") or {})
    else:
        entry = copy.deepcopy(old_entry)
        for key, val in (profile.get("entry") or {}).items():
            if key == "mode" and "mode" not in entry:
                entry["mode"] = copy.deepcopy(val)

    # Parameter der einzelnen Objekte aus den Dateien übernehmen
    for field in ("displays", "data"):
        old = old_entry.get(field)
        if not _is_map(old):
            continue
        if use_material and _is_map(entry.get(field)):
            have = {p[0] for p in entry[field]["value"] if isinstance(p, list) and p}
            entry[field]["value"].extend(
                copy.deepcopy(p) for p in old["value"]
                if isinstance(p, list) and p and p[0] not in have
            )
        else:
            entry[field] = copy.deepcopy(old)
    if "mode" not in entry and "mode" in old_entry:
        entry["mode"] = old_entry["mode"]

    stats = {"replaced": 0, "unmatched": []}
    if apply_all:
        blocks = profile.get("blocks") or {}
        unmatched = set()
        m = entry.get("displays")
        if _is_map(m):
            for pair in m["value"]:
                if _is_pair(pair) and isinstance(pair[1], dict):
                    ptype = pair[1].get("processingType")
                    if ptype in blocks:
                        pair[1] = copy.deepcopy(blocks[ptype])
                        stats["replaced"] += 1
                    else:
                        unmatched.add(str(ptype) if ptype else "unbekannt")
        stats["unmatched"] = sorted(unmatched)

    new_dev = copy.deepcopy(profile.get("device") or {})
    new_dev["data"] = {"dataType": "Map", "value": [[target_id, entry]]}
    merged["device"] = new_dev
    if profile.get("extId") is not None:
        merged["extId"] = profile["extId"]
    if profile.get("extName") is not None:
        merged["extName"] = profile["extName"]
    return stats


def _next_title(title, number):
    if isinstance(title, str) and title:
        if re.search(r"\d+\}?$", title):
            return re.sub(r"\d+(\}?)$", lambda m: f"{number}{m.group(1)}", title)
        return f"{title} {number}"
    return f"Canvas {number}"


def _distribute_params(merged, target_id):
    """Verteilt die Objekt-Parameter auf die jeweilige Leinwand (bei mehreren Leinwänden)."""
    canvases = merged.get("canvas") or []
    if len(canvases) < 2:
        return
    dev = merged.get("device")
    dd = dev.get("data") if isinstance(dev, dict) else None
    if not _is_map(dd):
        return
    main = next((e for e in dd["value"] if _is_pair(e) and e[0] == target_id), None)
    if main is None or not isinstance(main[1], dict):
        return
    main_entry = main[1]
    all_ids = {d.get("id") for c in canvases for d in (c.get("displays") or []) if isinstance(d, dict)}

    moved_ids = set()
    new_entries = []
    for canvas in canvases[1:]:
        page_ids = {d.get("id") for d in canvas.get("displays") or [] if isinstance(d, dict)}
        new_entry = {k: copy.deepcopy(v) for k, v in main_entry.items() if k not in ("displays", "data")}
        for field in ("displays", "data"):
            m = main_entry.get(field)
            if not _is_map(m):
                continue
            shared = [p for p in m["value"] if not (isinstance(p, list) and p and p[0] in all_ids)]
            own = [p for p in m["value"] if isinstance(p, list) and p and p[0] in page_ids]
            moved_ids.update(p[0] for p in own)
            meta = {k: v for k, v in m.items() if k != "value"}
            new_entry[field] = {**meta, "value": copy.deepcopy(shared) + copy.deepcopy(own)}
        new_entries.append([canvas["id"], new_entry])

    for field in ("displays", "data"):
        m = main_entry.get(field)
        if _is_map(m):
            m["value"] = [p for p in m["value"] if not (isinstance(p, list) and p and p[0] in moved_ids)]
    dd["value"].extend(new_entries)


def merge_xcs(entries, gap=STANDARD_ABSTAND, max_width=400, profile=None, profile_label=None,
              use_material=True, apply_all=False, paginate=False, page_h=None):
    """
    Führt mehrere Projekte zu einem zusammen: alle Designs nebeneinander angeordnet.
    `entries`  = Liste von (Path, geladenes JSON).
    `profile`  = Vorlage (Gerät/Material); `paginate` = neue Leinwand, wenn die
                 aktuelle (max_width x page_h mm) voll ist.
    Gibt ein Dict mit "merged", "warnings", "report", "files", "displays",
    "canvases", "without_params" zurück.
    """
    warnings, report = [], []
    usable = []
    for path, proj in entries:
        canvases = proj.get("canvas") if isinstance(proj, dict) else None
        if not isinstance(canvases, list) or not canvases or not isinstance(canvases[0], dict):
            warnings.append(f"„{path.name}“ übersprungen: unbekanntes Dateiformat.")
            continue
        usable.append((path, proj))
    if not usable:
        raise ValueError("Keine der Dateien hat ein bekanntes .xcs-Format.")

    merged = copy.deepcopy(usable[0][1])
    target = merged["canvas"][0]
    target_id = target.get("id")
    extra_base_ids = {c.get("id") for c in merged["canvas"][1:] if isinstance(c, dict)}
    base_device_id = _device_id(merged)
    arrange = len(usable) > 1

    used_ids = set()
    blocks = []  # (Pfad, Designs)

    for idx, (path, proj) in enumerate(usable):
        src = copy.deepcopy(proj)
        src_canvases = [c for c in src["canvas"] if isinstance(c, dict)]
        displays = []
        for c in src_canvases:
            displays.extend(d for d in (c.get("displays") or []) if isinstance(d, dict))

        report.append(
            f"{path.name}: Gerät {describe_device(src) or 'nicht gespeichert'}, "
            f"{len(displays)} Objekt(e), {len(_param_ids(src))} mit Bearbeitungsparametern"
        )

        # Doppelte IDs (z. B. wenn dieselbe Datei zweimal vorhanden ist)
        mapping = {}
        for d in displays:
            did = d.get("id")
            if did is None:
                continue
            if did in used_ids:
                new_id = str(uuid.uuid4()).upper()
                mapping[did] = new_id
                d["id"] = new_id
            used_ids.add(d["id"])
        if mapping:
            _remap_param_keys(src.get("device"), mapping)

        # Hinweise zu Geräten
        if profile_label:
            if device_text(src) and not matches_device(src, profile_label):
                warnings.append(
                    f"„{path.name}“ wurde für „{src.get('extName') or _device_id(src)}“ gespeichert. "
                    f"Die Bearbeitungsparameter wurden unverändert übernommen und passen "
                    f"eventuell nicht zum {profile_label}."
                )
        elif idx > 0 and _device_id(src) and base_device_id and _device_id(src) != base_device_id:
            warnings.append(
                f"„{path.name}“ ist für ein anderes Gerät gespeichert – "
                "es gelten die Geräteeinstellungen der ersten Datei."
            )

        # Bearbeitungsparameter übernehmen
        fold_ids = extra_base_ids if idx == 0 else {c.get("id") for c in src_canvases}
        _fold_device_data(merged.get("device"), src.get("device"), fold_ids, target_id)

        # Ebenen- und Gruppendaten zusammenführen
        for ci, c in enumerate(src_canvases):
            if idx == 0 and ci == 0:
                continue
            for key in ("layerData", "groupData"):
                if isinstance(c.get(key), dict):
                    if isinstance(target.get(key), dict):
                        for k, v in c[key].items():
                            target[key].setdefault(k, v)
                    else:
                        target[key] = copy.deepcopy(c[key])

        blocks.append((path, displays))

    # Anordnung: von links nach rechts, neue Reihe bzw. (optional) neue Leinwand
    pages = [[]]
    x = y = row_h = 0.0
    z_offset = 0
    for path, displays in blocks:
        if not arrange:
            pages[0].extend(displays)
            continue
        box = union_bbox(displays)
        z_values = [d["zOrder"] for d in displays if _num(d.get("zOrder"))]
        if box is None:
            if displays:
                warnings.append(
                    f"„{path.name}“: Größe nicht bestimmbar, Designs bleiben an ihrer Originalposition."
                )
            pages[-1].extend(displays)
            continue
        w, h = box[2] - box[0], box[3] - box[1]
        if x > 0 and x + w > max_width:
            x, y, row_h = 0.0, y + row_h + gap, 0.0
        if paginate and page_h and pages[-1] and y + h > page_h:
            pages.append([])
            x = y = row_h = 0.0
            z_offset = 0
        if w > max_width or (paginate and page_h and h > page_h):
            warnings.append(
                f"„{path.name}“ ({w:.0f} × {h:.0f} mm) ist größer als die eingestellte Leinwand."
            )
        dx, dy = x - box[0], y - box[1]
        for d in displays:
            # x/y = linke obere Ecke; offsetX/offsetY = Verschiebung in der Transformation
            for key, delta in (("x", dx), ("y", dy), ("offsetX", dx), ("offsetY", dy)):
                if _num(d.get(key)):
                    d[key] += delta
            if _num(d.get("zOrder")):
                d["zOrder"] += z_offset
        if z_values:
            z_offset += max(z_values)
        pages[-1].extend(displays)
        x += w + gap
        row_h = max(row_h, h)

    target["displays"] = pages[0]
    extra_canvases = []
    for number, page in enumerate(pages[1:], start=2):
        nc = {k: copy.deepcopy(v) for k, v in target.items() if k != "displays"}
        nc["id"] = str(uuid.uuid4()).upper()
        nc["title"] = _next_title(target.get("title"), number)
        nc["displays"] = page
        extra_canvases.append(nc)
    merged["canvas"] = [target] + extra_canvases
    if "canvasId" in merged:
        merged["canvasId"] = target_id

    # Parameter-Einträge der entfernten Zusatzleinwände aus der Basisdatei löschen
    dev = merged.get("device")
    dd = dev.get("data") if isinstance(dev, dict) else None
    if _is_map(dd) and extra_base_ids:
        dd["value"] = [
            e for e in dd["value"]
            if not (isinstance(e, list) and e and e[0] in extra_base_ids)
        ]

    # Gewähltes Gerät / Material eintragen
    if profile:
        stats = apply_profile(merged, profile, target_id, use_material=use_material, apply_all=apply_all)
        if use_material and not profile.get("material_hint"):
            warnings.append(
                f"In der Vorlage wurde das Material {MATERIAL_BASSWOOD} nicht erkannt. "
                "Bitte prüfe in xTool Studio das eingestellte Material."
            )
        if apply_all:
            if not profile.get("blocks"):
                warnings.append(
                    "Die Vorlage enthält keine Bearbeitungsparameter – die Material-Voreinstellungen "
                    "konnten nicht auf die Objekte angewendet werden."
                )
            elif stats["unmatched"]:
                warnings.append(
                    "Für diese Bearbeitungsarten enthält die Vorlage keine Voreinstellung, die Objekte "
                    "behalten ihre Werte aus den Dateien: " + ", ".join(stats["unmatched"]) + "."
                )
            report.append(f"Material-Voreinstellungen auf {stats['replaced']} Objekt(e) angewendet")

    # Parameter auf die Leinwände verteilen
    _distribute_params(merged, target_id)

    # Abdeckung der Parameter prüfen
    all_displays = [d for c in merged["canvas"] for d in (c.get("displays") or [])]
    have = _param_ids(merged)
    missing = [d for d in all_displays if d.get("id") not in have]
    report.append("")
    report.append(f"Ergebnis: Gerät {describe_device(merged) or 'nicht gespeichert'}")
    report.append(f"Ergebnis: {len(merged['canvas'])} Leinwand/Leinwände")
    for number, canvas in enumerate(merged["canvas"], start=1):
        report.append(f"  Leinwand {number}: {len(canvas.get('displays') or [])} Objekt(e)")
    report.append(
        f"Ergebnis: {len(all_displays)} Objekt(e), davon {len(all_displays) - len(missing)} "
        f"mit Bearbeitungsparametern, {len(missing)} ohne"
    )
    if missing:
        warnings.append(
            f"{len(missing)} von {len(all_displays)} Objekten haben keine gespeicherten "
            "Bearbeitungsparameter (Schneiden/Gravieren, Leistung, Geschwindigkeit). "
            "Diese müssen in xTool Studio noch gesetzt werden."
        )

    return {
        "merged": merged,
        "warnings": warnings,
        "report": report,
        "files": len(usable),
        "displays": len(all_displays),
        "canvases": len(merged["canvas"]),
        "without_params": len(missing),
    }


def write_merged(merged, source_name, report_lines, warnings):
    AUSGABE_ORDNER.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in source_name if ch.isalnum() or ch in " -_") or "Quelle"
    stamp = time.strftime("%Y-%m-%d %H-%M-%S")
    out = AUSGABE_ORDNER / f"Zusammengeführt - {safe} - {stamp}.xcs"
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False, separators=(",", ":"))

    report_path = out.with_name(out.stem + " - Bericht.txt")
    lines = [f"{APP_TITLE} – Bericht vom {time.strftime('%d.%m.%Y %H:%M:%S')}", ""]
    lines += report_lines
    if warnings:
        lines += ["", "Hinweise:"] + [f"- {w}" for w in warnings]
    try:
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        report_path = None
    return out, report_path


# --------------------------------------------------------------------------
# Oberfläche
# --------------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_TITLE)
        screen_h = self.winfo_screenheight()
        height = max(480, min(860, screen_h - 140))
        self.geometry(f"720x{height}+60+30")
        self.minsize(600, 420)

        self.cfg = load_config()
        self.volumes = []          # Liste von (Anzeigename, Pfad)
        self.files = []            # gefundene .xcs-Dateien
        self.folder = None         # gewählter Unterordner (Suchbereich "Unterordner")
        self.local_root = Path(self.cfg["local_root"]) if self.cfg.get("local_root") else None
        if self.local_root and not self.local_root.is_dir():
            self.local_root = None
        self.known_names = None
        self.info_cache = {}

        choices = [AUTO_GERAET] + list(GERAETE)
        saved_device = self.cfg.get("device_choice", "xTool S1")
        device = saved_device if saved_device in choices else "xTool S1"
        area = GERAETE.get(device, {}).get("area", AUTO_FLAECHE)
        materials = [MATERIAL_BASSWOOD, MATERIAL_UNVERAENDERT]
        saved_material = self.cfg.get("material", MATERIAL_BASSWOOD)

        self.source = tk.StringVar(value=self.cfg.get("source", "stick"))
        self.mode = tk.StringVar(value="root")
        self.include_sub = tk.BooleanVar(value=True)
        self.show_all = tk.BooleanVar(value=False)
        self.open_mode = tk.StringVar(value="merge")
        self.device_choice = tk.StringVar(value=device)
        self.material = tk.StringVar(value=saved_material if saved_material in materials else MATERIAL_BASSWOOD)
        self.apply_all = tk.BooleanVar(value=bool(self.cfg.get("apply_all", False)))
        self.paginate = tk.BooleanVar(value=bool(self.cfg.get("paginate", False)))
        self.gap = tk.IntVar(value=STANDARD_ABSTAND)
        self.max_width = tk.IntVar(value=area[0])
        self.page_h = tk.IntVar(value=area[1])
        self.delay = tk.IntVar(value=2)
        self.status = tk.StringVar(value="Bitte Quelle wählen.")

        self.build_ui(choices, materials)
        self.on_source_change(scan=False)
        self.on_material_change(save=False)
        self.poll()

    # ---------------------------- UI-Aufbau ----------------------------
    def build_ui(self, device_choices, materials):
        # Untere Leiste: immer sichtbar, egal wie klein das Fenster ist
        bottom = ttk.Frame(self, padding=(12, 8))
        bottom.pack(side="bottom", fill="x")
        ttk.Separator(self).pack(side="bottom", fill="x")

        btn_row = ttk.Frame(bottom)
        btn_row.pack(fill="x")
        self.open_btn = ttk.Button(
            btn_row, text="In xTool Studio öffnen", command=self.open_selected, state="disabled"
        )
        self.open_btn.pack(side="left", ipadx=10, ipady=4)
        ttk.Button(btn_row, text="Programm…", command=self.ask_for_app).pack(side="left", padx=8)
        self.status_label = ttk.Label(bottom, textvariable=self.status, foreground="gray")
        self.status_label.pack(anchor="w", pady=(6, 0), fill="x")
        bottom.bind("<Configure>", lambda e: self.status_label.config(wraplength=max(200, e.width - 24)))

        # Scrollbarer Hauptbereich
        container = ttk.Frame(self)
        container.pack(side="top", fill="both", expand=True)
        self.scroll_canvas = tk.Canvas(container, highlightthickness=0, borderwidth=0)
        vbar = ttk.Scrollbar(container, orient="vertical", command=self.scroll_canvas.yview)
        self.scroll_canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        self.scroll_canvas.pack(side="left", fill="both", expand=True)

        main = ttk.Frame(self.scroll_canvas, padding=4)
        window = self.scroll_canvas.create_window((0, 0), window=main, anchor="nw")
        main.bind(
            "<Configure>",
            lambda e: self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all")),
        )
        self.scroll_canvas.bind(
            "<Configure>", lambda e: self.scroll_canvas.itemconfigure(window, width=e.width)
        )
        self.bind_all("<MouseWheel>", self.on_mousewheel)

        pad = {"padx": 12, "pady": 6}
        ttk.Label(
            main, text=APP_TITLE, font=("Helvetica", 18, "bold")
        ).pack(anchor="w", padx=12, pady=(10, 0))
        ttk.Label(
            main, text="Alle .xcs-Projekte auf einer Leinwand in xTool Studio öffnen"
        ).pack(anchor="w", padx=12)

        # 1. Quelle
        f1 = ttk.LabelFrame(main, text=" 1. Quelle wählen ", padding=8)
        f1.pack(fill="x", **pad)
        src_row = ttk.Frame(f1)
        src_row.pack(fill="x")
        ttk.Radiobutton(
            src_row, text="USB-Stick", variable=self.source, value="stick",
            command=self.on_source_change,
        ).pack(side="left")
        ttk.Radiobutton(
            src_row, text="Lokaler Ordner auf dem Mac", variable=self.source, value="local",
            command=self.on_source_change,
        ).pack(side="left", padx=16)

        self.stick_frame = ttk.Frame(f1)
        row = ttk.Frame(self.stick_frame)
        row.pack(fill="x")
        self.vol_list = tk.Listbox(row, height=3, exportselection=False, activestyle="none")
        self.vol_list.pack(side="left", fill="x", expand=True)
        self.vol_list.bind("<<ListboxSelect>>", lambda e: self.on_volume_change())
        ttk.Button(row, text="Aktualisieren", command=self.force_refresh).pack(
            side="left", padx=(8, 0), anchor="n"
        )
        ttk.Checkbutton(
            self.stick_frame, text="Auch interne Laufwerke anzeigen",
            variable=self.show_all, command=self.force_refresh,
        ).pack(anchor="w", pady=(6, 0))

        self.local_frame = ttk.Frame(f1)
        lrow = ttk.Frame(self.local_frame)
        lrow.pack(fill="x")
        self.local_label = ttk.Label(lrow, text="(kein Ordner gewählt)", foreground="gray")
        self.local_label.pack(side="left", fill="x", expand=True)
        ttk.Button(lrow, text="Ordner wählen…", command=self.choose_local_root).pack(side="right")
        if self.local_root:
            self.local_label.config(text=str(self.local_root), foreground="black")

        # 2. Suchbereich
        f2 = ttk.LabelFrame(main, text=" 2. Wo sollen .xcs-Dateien gesucht werden? ", padding=8)
        f2.pack(fill="x", **pad)
        ttk.Radiobutton(
            f2, text="Nur im Hauptverzeichnis (oberste Ebene)",
            variable=self.mode, value="root", command=self.on_mode_change,
        ).pack(anchor="w")
        ttk.Radiobutton(
            f2, text="In einem bestimmten Unterordner",
            variable=self.mode, value="folder", command=self.on_mode_change,
        ).pack(anchor="w")
        frow = ttk.Frame(f2)
        frow.pack(fill="x", padx=(22, 0), pady=(2, 2))
        self.folder_label = ttk.Label(frow, text="(kein Unterordner gewählt)", foreground="gray")
        self.folder_label.pack(side="left", fill="x", expand=True)
        self.folder_btn = ttk.Button(frow, text="Unterordner wählen…", command=self.choose_folder)
        self.folder_btn.pack(side="right")
        self.sub_check = ttk.Checkbutton(
            f2, text="Unterordner dieses Ordners einbeziehen",
            variable=self.include_sub, command=self.scan,
        )
        self.sub_check.pack(anchor="w", padx=(22, 0))
        ttk.Radiobutton(
            f2, text="Alles (inklusive aller Unterordner)",
            variable=self.mode, value="all", command=self.on_mode_change,
        ).pack(anchor="w", pady=(2, 0))

        # 3. Dateien
        f3 = ttk.LabelFrame(main, text=" 3. Gefundene Dateien ", padding=8)
        f3.pack(fill="x", **pad)
        frame_list = ttk.Frame(f3)
        frame_list.pack(fill="x")
        self.file_list = tk.Listbox(
            frame_list, height=8, selectmode=tk.EXTENDED, exportselection=False, activestyle="none"
        )
        sb = ttk.Scrollbar(frame_list, orient="vertical", command=self.file_list.yview)
        self.file_list.configure(yscrollcommand=sb.set)
        self.file_list.pack(side="left", fill="x", expand=True)
        sb.pack(side="left", fill="y")
        self.file_list.bind("<<ListboxSelect>>", lambda e: self.update_selection_state())

        srow = ttk.Frame(f3)
        srow.pack(fill="x", pady=(6, 0))
        ttk.Button(srow, text="Alle auswählen", command=self.select_all).pack(side="left")
        ttk.Button(srow, text="Keine", command=self.select_none).pack(side="left", padx=6)
        ttk.Button(srow, text="Neu suchen", command=self.scan).pack(side="left")
        self.count_label = ttk.Label(srow, text="")
        self.count_label.pack(side="right")

        # 4. Öffnen
        f4 = ttk.LabelFrame(main, text=" 4. Öffnen ", padding=8)
        f4.pack(fill="x", **pad)
        ttk.Radiobutton(
            f4, text="Alles zusammenführen (nebeneinander angeordnet)",
            variable=self.open_mode, value="merge",
        ).pack(anchor="w")

        drow = ttk.Frame(f4)
        drow.pack(fill="x", padx=(22, 0), pady=(4, 0))
        ttk.Label(drow, text="Gerät:").pack(side="left")
        combo = ttk.Combobox(
            drow, values=device_choices, textvariable=self.device_choice,
            state="readonly", width=30,
        )
        combo.pack(side="left", padx=6)
        combo.bind("<<ComboboxSelected>>", lambda e: self.on_device_change())
        ttk.Button(drow, text="Vorlage…", command=self.set_profile_manually).pack(side="left")

        mat_row = ttk.Frame(f4)
        mat_row.pack(fill="x", padx=(22, 0), pady=(4, 0))
        ttk.Label(mat_row, text="Material:").pack(side="left")
        mat_combo = ttk.Combobox(
            mat_row, values=materials, textvariable=self.material, state="readonly", width=34,
        )
        mat_combo.pack(side="left", padx=6)
        mat_combo.bind("<<ComboboxSelected>>", lambda e: self.on_material_change())
        self.apply_all_check = ttk.Checkbutton(
            f4, text="Material-Voreinstellungen auf alle Objekte anwenden (überschreibt Leistung/Speed)",
            variable=self.apply_all, command=self.save_settings,
        )
        self.apply_all_check.pack(anchor="w", padx=(22, 0), pady=(2, 0))

        size_row = ttk.Frame(f4)
        size_row.pack(fill="x", padx=(22, 0), pady=(6, 0))
        ttk.Label(size_row, text="Leinwand:").pack(side="left")
        ttk.Spinbox(
            size_row, from_=50, to=5000, increment=10, width=5, textvariable=self.max_width
        ).pack(side="left", padx=(6, 2))
        ttk.Label(size_row, text="×").pack(side="left")
        ttk.Spinbox(
            size_row, from_=50, to=5000, increment=10, width=5, textvariable=self.page_h
        ).pack(side="left", padx=2)
        ttk.Label(size_row, text="mm      Abstand:").pack(side="left")
        ttk.Spinbox(size_row, from_=0, to=200, width=4, textvariable=self.gap).pack(side="left", padx=4)
        ttk.Label(size_row, text="mm").pack(side="left")
        ttk.Checkbutton(
            f4, text="Neue Leinwand beginnen, sobald die aktuelle voll ist (optional)",
            variable=self.paginate, command=self.save_settings,
        ).pack(anchor="w", padx=(22, 0), pady=(2, 0))

        ttk.Radiobutton(
            f4, text="Jede Datei einzeln öffnen (je ein eigenes Projekt)",
            variable=self.open_mode, value="single",
        ).pack(anchor="w", pady=(8, 0))
        srow2 = ttk.Frame(f4)
        srow2.pack(fill="x", padx=(22, 0))
        ttk.Label(srow2, text="Pause:").pack(side="left")
        ttk.Spinbox(srow2, from_=1, to=15, width=3, textvariable=self.delay).pack(side="left", padx=4)
        ttk.Label(srow2, text="Sek. zwischen den Dateien").pack(side="left")

        self.on_mode_change(scan=False)

    def on_mousewheel(self, event):
        widget = self.winfo_containing(event.x_root, event.y_root)
        if isinstance(widget, tk.Listbox):
            return  # die Listen scrollen selbst
        if self.scroll_canvas.yview() != (0.0, 1.0):
            self.scroll_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    # ---------------------------- Einstellungen ----------------------------
    def save_settings(self):
        self.cfg["device_choice"] = self.device_choice.get()
        self.cfg["source"] = self.source.get()
        self.cfg["material"] = self.material.get()
        self.cfg["apply_all"] = bool(self.apply_all.get())
        self.cfg["paginate"] = bool(self.paginate.get())
        if self.local_root:
            self.cfg["local_root"] = str(self.local_root)
        save_config(self.cfg)

    def on_device_change(self):
        # Leinwandgröße an die Arbeitsfläche des Geräts anpassen (änderbar)
        area = GERAETE.get(self.device_choice.get(), {}).get("area", AUTO_FLAECHE)
        self.max_width.set(area[0])
        self.page_h.set(area[1])
        self.save_settings()

    def on_material_change(self, save=True):
        state = "normal" if self.material.get() == MATERIAL_BASSWOOD else "disabled"
        self.apply_all_check.config(state=state)
        if save:
            self.save_settings()

    # ---------------------------- Quelle ----------------------------
    def on_source_change(self, scan=True):
        if self.source.get() == "stick":
            self.local_frame.pack_forget()
            self.stick_frame.pack(fill="x", pady=(8, 0))
        else:
            self.stick_frame.pack_forget()
            self.local_frame.pack(fill="x", pady=(8, 0))
        self.reset_subfolder()
        if scan:
            self.save_settings()
            self.scan()

    def source_root(self):
        if self.source.get() == "local":
            return self.local_root
        return self.selected_volume()

    def choose_local_root(self):
        start = self.local_root or Path.home()
        chosen = filedialog.askdirectory(
            initialdir=str(start), mustexist=True, title="Lokalen Ordner mit .xcs-Dateien wählen"
        )
        if not chosen:
            return
        self.local_root = Path(chosen)
        self.local_label.config(text=str(self.local_root), foreground="black")
        self.save_settings()
        self.reset_subfolder()
        self.scan()

    def reset_subfolder(self):
        self.folder = None
        self.folder_label.config(text="(kein Unterordner gewählt)", foreground="gray")

    # ---------------------------- Laufwerke ----------------------------
    def volume_info(self, path: Path):
        key = str(path)
        if key not in self.info_cache:
            try:
                res = subprocess.run(
                    ["diskutil", "info", "-plist", key], capture_output=True, timeout=8
                )
                self.info_cache[key] = plistlib.loads(res.stdout)
            except Exception:
                self.info_cache[key] = {}
        return self.info_cache[key]

    def is_external(self, info) -> bool:
        if not info:
            return True
        return bool(info.get("RemovableMediaOrExternalDevice")) or info.get("Internal") is False

    def poll(self):
        """Prüft regelmäßig, ob Laufwerke hinzugekommen oder entfernt worden sind."""
        try:
            names = sorted(p.name for p in VOLUMES_PFAD.iterdir())
        except OSError:
            names = []
        if names != self.known_names:
            first = self.known_names is None
            added = set(names) - set(self.known_names or [])
            self.known_names = names
            self.refresh_volumes(prefer=None if first else added)
        self.after(POLL_MS, self.poll)

    def force_refresh(self):
        self.info_cache.clear()
        self.refresh_volumes(prefer=None)

    def refresh_volumes(self, prefer):
        old = self.selected_volume()
        self.volumes = []
        try:
            entries = sorted(VOLUMES_PFAD.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if entry.is_symlink() or not entry.is_dir():
                continue  # "Macintosh HD" ist ein Symlink auf /
            info = self.volume_info(entry)
            if not self.show_all.get() and not self.is_external(info):
                continue
            size = fmt_size(info.get("TotalSize") or info.get("Size"))
            label = f"{entry.name}   ({size})" if size else entry.name
            self.volumes.append((label, entry))

        self.vol_list.delete(0, tk.END)
        for label, _ in self.volumes:
            self.vol_list.insert(tk.END, label)

        # Auswahl: neu eingesteckter Stick > bisherige Auswahl > einziger Stick
        index = None
        if prefer:
            for i, (_, path) in enumerate(self.volumes):
                if path.name in prefer:
                    index = i
        if index is None and old is not None:
            for i, (_, path) in enumerate(self.volumes):
                if path == old:
                    index = i
        if index is None and len(self.volumes) == 1:
            index = 0
        if index is not None:
            self.vol_list.selection_set(index)

        if self.source.get() != "stick":
            return
        if not self.volumes:
            self.status.set("Kein USB-Stick gefunden – bitte einstecken.")
        changed = (self.selected_volume() != old)
        if changed or index is None:
            self.on_volume_change()

    def selected_volume(self):
        sel = self.vol_list.curselection()
        if not sel or sel[0] >= len(self.volumes):
            return None
        return self.volumes[sel[0]][1]

    def on_volume_change(self):
        if self.source.get() != "stick":
            return
        self.reset_subfolder()
        self.scan()

    # ---------------------------- Suche ----------------------------
    def on_mode_change(self, scan=True):
        folder_mode = self.mode.get() == "folder"
        state = "normal" if folder_mode else "disabled"
        self.folder_btn.config(state=state)
        self.sub_check.config(state=state)
        if scan:
            self.scan()

    def choose_folder(self):
        root = self.source_root()
        if root is None:
            messagebox.showinfo("Keine Quelle", "Bitte wähle zuerst einen USB-Stick oder einen lokalen Ordner.")
            return
        chosen = filedialog.askdirectory(
            initialdir=str(root), mustexist=True, title="Unterordner wählen"
        )
        if not chosen:
            return
        chosen = Path(chosen)
        try:
            chosen.relative_to(root)
        except ValueError:
            messagebox.showwarning(
                "Falscher Ordner", "Der Unterordner muss innerhalb der gewählten Quelle liegen."
            )
            return
        self.folder = chosen
        rel = str(chosen.relative_to(root))
        self.folder_label.config(text=rel if rel != "." else "/", foreground="black")
        self.scan()

    def scan_root(self):
        root = self.source_root()
        if root is None:
            return None
        if self.mode.get() == "folder":
            return self.folder
        return root

    def scan(self):
        self.files = []
        self.file_list.delete(0, tk.END)
        root = self.scan_root()
        if root is None:
            if self.source_root() is None:
                self.status.set(
                    "Bitte einen USB-Stick auswählen." if self.source.get() == "stick"
                    else "Bitte einen lokalen Ordner wählen."
                )
            else:
                self.status.set("Bitte einen Unterordner wählen.")
            self.update_selection_state()
            return

        recursive = self.mode.get() == "all" or (
            self.mode.get() == "folder" and self.include_sub.get()
        )
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            self.files = find_xcs(root, recursive)
        finally:
            self.config(cursor="")

        for f in self.files:
            self.file_list.insert(tk.END, str(f.relative_to(root)))
        self.select_all()
        if self.files:
            self.status.set(f"{len(self.files)} .xcs-Datei(en) gefunden in „{root.name}“.")
        else:
            self.status.set(f"Keine .xcs-Dateien gefunden in „{root.name}“.")

    # ---------------------------- Auswahl ----------------------------
    def select_all(self):
        self.file_list.selection_set(0, tk.END)
        self.update_selection_state()

    def select_none(self):
        self.file_list.selection_clear(0, tk.END)
        self.update_selection_state()

    def update_selection_state(self):
        n = len(self.file_list.curselection())
        total = len(self.files)
        self.count_label.config(text=f"{n} von {total} ausgewählt" if total else "")
        self.open_btn.config(state="normal" if n else "disabled")

    # ---------------------------- Geräte-Vorlagen ----------------------------
    def learn_from_entries(self, entries):
        """Merkt sich Gerät und Lasermodul aus Dateien, die zu S1 / M1 Ultra gehören."""
        profiles = self.cfg.setdefault("profiles", {})
        changed = False
        for label in GERAETE:
            for _path, proj in entries:
                if isinstance(proj, dict) and matches_device(proj, label):
                    snap = make_snapshot(proj)
                    if snap:
                        profiles[label] = snap
                        changed = True
                        break
        if changed:
            save_config(self.cfg)

    def get_profile(self, label, use_material):
        """Gibt die Vorlage für das Gerät zurück (bei Bedarf wird danach gefragt)."""
        templates = self.cfg.get("templates", {})
        profiles = self.cfg.get("profiles", {})
        if use_material:
            snap = templates.get(label)
        else:
            snap = profiles.get(label) or templates.get(label)
        return snap or self.ask_template_file(label)

    def ask_template_file(self, label):
        messagebox.showinfo(
            f"Vorlage für {label}",
            f"Für den {label} brauche ich einmalig eine Vorlage-Datei (.xcs):\n\n"
            f"1. Öffne xTool Studio und wähle den {label} (mit dem richtigen Lasermodul).\n"
            f"2. Stelle als Material {MATERIAL_BASSWOOD} ein.\n"
            "3. Lege je ein Objekt für Schneiden, Linien-Gravur, Flächen-Gravur (und bei Bedarf "
            "Bitmap) an und gib ihm die passende Bearbeitungsart.\n"
            "4. Speichere das Projekt als .xcs.\n\n"
            "Gerät, Lasermodul, Material und die Voreinstellungen je Bearbeitungsart werden daraus "
            "gelesen und künftig automatisch verwendet. Im nächsten Dialog wählst du diese Datei.",
        )
        path = filedialog.askopenfilename(
            title=f"Vorlage für {label} wählen",
            initialdir=str(Path.home()),
            filetypes=[("xTool-Projekt", "*.xcs")],
        )
        if not path:
            return None
        try:
            proj = load_xcs(Path(path))
        except Exception as exc:
            messagebox.showerror("Datei nicht lesbar", str(exc))
            return None
        snap = make_snapshot(proj)
        if not snap:
            messagebox.showerror(
                "Keine Geräteinformationen",
                "In dieser Datei sind keine Geräteinformationen gespeichert. "
                "Bitte wähle eine Datei, die mit ausgewähltem Gerät gespeichert wurde.",
            )
            return None
        if not matches_device(proj, label):
            found = describe_device(proj) or "unbekanntes Gerät"
            if not messagebox.askyesno(
                "Anderes Gerät?",
                f"Die Datei ist für „{found}“ gespeichert, nicht für {label}.\n"
                "Trotzdem als Vorlage verwenden?",
            ):
                return None
        if not snap.get("material_hint"):
            if not messagebox.askyesno(
                "Material nicht erkannt",
                f"In der Datei konnte ich das Material {MATERIAL_BASSWOOD} nicht erkennen "
                "(das kann auch an der Dateistruktur liegen).\nTrotzdem als Vorlage verwenden?",
            ):
                return None
        self.cfg.setdefault("templates", {})[label] = snap
        save_config(self.cfg)
        return snap

    def set_profile_manually(self):
        label = self.device_choice.get()
        if label == AUTO_GERAET:
            messagebox.showinfo("Gerät wählen", "Bitte wähle zuerst ein Gerät (S1 oder M1 Ultra).")
            return
        snap = self.ask_template_file(label)
        if snap:
            found = ", ".join(sorted((snap.get("blocks") or {}))) or "keine"
            messagebox.showinfo(
                "Vorlage gespeichert",
                f"Gespeichert für {label}: {snap.get('extName') or '–'} "
                f"({(snap.get('device') or {}).get('id', '–')})\n"
                f"Erkannte Bearbeitungsarten: {found}",
            )

    # ---------------------------- Öffnen ----------------------------
    def ask_for_app(self):
        messagebox.showinfo(
            "Programm wählen",
            "Bitte wähle im nächsten Dialog das Programm aus (z. B. „xTool Studio“ "
            "im Ordner „Programme“).",
        )
        path = filedialog.askopenfilename(
            initialdir="/Applications",
            title="xTool Studio auswählen",
            filetypes=[("Programme", "*.app")],
        )
        if path and path.endswith(".app"):
            self.cfg["app"] = path
            save_config(self.cfg)
            self.status.set(f"Programm gesetzt: {Path(path).name}")
            return path
        return None

    def run_open(self, app, files):
        try:
            res = subprocess.run(
                ["open", "-a", app, *[str(f) for f in files]],
                capture_output=True, text=True,
            )
        except OSError as exc:
            messagebox.showerror("Fehler", f"„open“ konnte nicht gestartet werden:\n{exc}")
            return False
        if res.returncode != 0:
            messagebox.showerror(
                "Öffnen fehlgeschlagen",
                (res.stderr or "Unbekannter Fehler").strip(),
            )
            return False
        return True

    def open_selected(self):
        selected = [self.files[i] for i in self.file_list.curselection()]
        if not selected:
            return

        merge = self.open_mode.get() == "merge"
        if not merge and len(selected) > 10 and not messagebox.askyesno(
            "Viele Dateien", f"Es werden {len(selected)} Dateien einzeln geöffnet. Fortfahren?"
        ):
            return

        app = resolve_app(self.cfg) or self.ask_for_app()
        if not app:
            self.status.set("Kein Programm gewählt – Abbruch.")
            return

        self.save_settings()
        self.open_btn.config(state="disabled")
        if merge:
            self.merge_and_open(app, selected)
        else:
            self.open_queue(app, selected, 0)

    # --- Modus: zusammenführen ---
    def merge_and_open(self, app, files):
        choice = self.device_choice.get()
        label = None if choice == AUTO_GERAET else choice
        use_material = self.material.get() == MATERIAL_BASSWOOD

        if len(files) == 1 and not label:
            ok = self.run_open(app, files)
            self.finish(f"Fertig – {files[0].name} geöffnet." if ok else "Öffnen fehlgeschlagen.")
            return

        self.config(cursor="watch")
        self.status.set("Lese und führe Dateien zusammen…")
        self.update_idletasks()
        warnings, entries = [], []
        try:
            for f in files:
                try:
                    entries.append((f, load_xcs(f)))
                except Exception as exc:  # defekte/ungewöhnliche Datei
                    warnings.append(f"„{f.name}“ konnte nicht gelesen werden ({exc}).")
            if not entries:
                raise ValueError("Keine Datei konnte gelesen werden.")

            profile = None
            if label:
                self.learn_from_entries(entries)
                self.config(cursor="")
                profile = self.get_profile(label, use_material)
                if profile is None:
                    self.finish("Abgebrochen – keine Vorlage gewählt.")
                    return
                self.config(cursor="watch")
            elif use_material:
                warnings.append(
                    f"Das Material {MATERIAL_BASSWOOD} wurde nicht gesetzt, weil kein Gerät "
                    "(S1 / M1 Ultra) gewählt ist."
                )

            try:
                gap = max(0, float(self.gap.get()))
                width = max(10, float(self.max_width.get()))
                height = max(10, float(self.page_h.get()))
            except (tk.TclError, ValueError):
                gap, width, height = STANDARD_ABSTAND, AUTO_FLAECHE[0], AUTO_FLAECHE[1]

            result = merge_xcs(
                entries, gap, width,
                profile=profile, profile_label=label,
                use_material=use_material,
                apply_all=bool(self.apply_all.get()) and use_material,
                paginate=bool(self.paginate.get()), page_h=height,
            )
            warnings.extend(result["warnings"])
            root = self.source_root()
            out, report_path = write_merged(
                result["merged"], root.name if root else "Quelle", result["report"], warnings
            )
        except Exception as exc:
            self.config(cursor="")
            messagebox.showerror(
                "Zusammenführen fehlgeschlagen",
                f"{exc}\n\nTipp: Mit „Jede Datei einzeln öffnen“ kannst du die Dateien trotzdem öffnen.",
            )
            self.finish("Zusammenführen fehlgeschlagen.")
            return
        self.config(cursor="")

        if warnings:
            shown = warnings[:8] + (["…"] if len(warnings) > 8 else [])
            extra = f"\n\nBericht: {report_path}" if report_path else ""
            messagebox.showwarning("Hinweise", "\n\n".join(shown) + extra)
        if self.run_open(app, [out]):
            canvases = result["canvases"]
            self.finish(
                f"Fertig – {result['files']} Datei(en) mit {result['displays']} Objekt(en) auf "
                f"{canvases} Leinwand/Leinwänden zusammengeführt. Gespeichert als: {out}"
            )
        else:
            self.finish("Öffnen fehlgeschlagen.")

    # --- Modus: einzeln ---
    def open_queue(self, app, files, index):
        if index >= len(files):
            self.finish(f"Fertig – {len(files)} Datei(en) einzeln an xTool Studio übergeben.")
            return
        self.status.set(f"Öffne {index + 1}/{len(files)}: {files[index].name}")
        if not self.run_open(app, [files[index]]):
            self.finish("Abgebrochen.")
            return
        try:
            pause = max(1, int(self.delay.get())) * 1000
        except (tk.TclError, ValueError):
            pause = 2000
        self.after(pause, lambda: self.open_queue(app, files, index + 1))

    def finish(self, message):
        self.config(cursor="")
        self.status.set(message)
        self.update_selection_state()


def main():
    if sys.platform != "darwin":
        print("Dieses Tool ist für macOS gedacht (nutzt den Befehl „open“).")
        sys.exit(1)
    App().mainloop()


if __name__ == "__main__":
    main()
