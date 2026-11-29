#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Amon's xTool USB Opener (macOS)
===============================
Bringt alle .xcs- (altes Format) und .xs-Projekte (neues Format ab xTool Studio 1.7)
eines USB-Sticks oder eines lokalen Ordners auf EINE Leinwand in xTool Studio –
für den xTool S1 oder den xTool M1 Ultra.

So geht das Tool vor:
  1. Die gewählten Dateien werden gelesen (.xcs = JSON, .xs = ZIP-Archiv).
     .xcs- und .xs-Dateien werden getrennt zusammengeführt (je Format eine Ausgabedatei).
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

import base64
import copy
import io
import json
import math
import os
import plistlib
import random
import re
import string
import shutil
import subprocess
import sys
import time
import uuid
import webbrowser
import zipfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

APP_TITLE = "Amon's xTool USB Opener"

# Mögliche Programmnamen, werden der Reihe nach probiert.
# Falls dein Programm anders heißt: unten im Fenster auf "Programm…" klicken.
APP_NAMEN = ["xTool Studio", "xTool Creative Space", "XCS"]

CONFIG_PFAD = Path.home() / ".xtool_usb_opener.json"
AUSGABE_ORDNER = Path.home() / "Documents" / APP_TITLE
TEMPLATE_DIR = Path.home() / ".xtool_usb_opener_templates"
VOLUMES_PFAD = Path("/Volumes")
UEBERSPRINGEN = {
    ".Trashes", ".Spotlight-V100", ".fseventsd", ".TemporaryItems",
    "System Volume Information", "$RECYCLE.BIN",
}
POLL_MS = 2000            # So oft wird geprüft, ob ein Stick ein-/ausgesteckt wurde
STANDARD_ABSTAND = 3      # mm zwischen den Designs (platzsparend)
APP_VERSION = "0.8"
UPDATE_URL = "https://go.bekloppten.de/xTool-USB-github-MacOS-Versionen"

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
    return name.lower().endswith((".xcs", ".xs")) and not name.startswith(".")


def find_xcs(root: Path, recursive: bool):
    """Findet .xcs- und .xs-Projektdateien."""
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


def pick_base_index(flags, prefer_material):
    """
    Wählt die Datei, deren Grundgerüst (Gerät, Lasermodul, Material) übernommen wird.
    flags = [(passt_zum_Gerät, hat_gewünschtes_Material)] je Datei.
    Reihenfolge: Gerät passt + Material passt, dann Gerät passt, dann die erste Datei.
    """
    def rank(i):
        device_ok, material_ok = flags[i]
        if device_ok and (material_ok or not prefer_material):
            return (0, i)
        return (1 if device_ok else 2, i)
    return min(range(len(flags)), key=rank)


# --------------------------------------------------------------------------
# Platzsparende Anordnung (MaxRects-Packung)
# --------------------------------------------------------------------------
def _rect_contains(a, b):
    return (a[0] <= b[0] + 1e-9 and a[1] <= b[1] + 1e-9
            and a[0] + a[2] >= b[0] + b[2] - 1e-9 and a[1] + a[3] >= b[1] + b[3] - 1e-9)


class _MaxRects:
    """Verwaltet die freien Rechtecke eines Blatts (Leinwand)."""

    def __init__(self, width, height):
        self.free = [(0.0, 0.0, float(width), float(height))]

    def place(self, w, h, heuristic):
        best = None
        for fx, fy, fw, fh in self.free:
            if w <= fw + 1e-9 and h <= fh + 1e-9:
                if heuristic == "bssf":
                    score = (min(fw - w, fh - h), max(fw - w, fh - h), fy, fx)
                else:  # "bl": möglichst weit oben, dann links
                    score = (fy + h, fx)
                if best is None or score < best[0]:
                    best = (score, fx, fy)
        if best is None:
            return None
        _score, x, y = best
        self._split(x, y, w, h)
        return x, y

    def _split(self, x, y, w, h):
        rects = []
        for fx, fy, fw, fh in self.free:
            if x >= fx + fw or x + w <= fx or y >= fy + fh or y + h <= fy:
                rects.append((fx, fy, fw, fh))
                continue
            if x > fx:
                rects.append((fx, fy, x - fx, fh))
            if x + w < fx + fw:
                rects.append((x + w, fy, fx + fw - (x + w), fh))
            if y > fy:
                rects.append((fx, fy, fw, y - fy))
            if y + h < fy + fh:
                rects.append((fx, y + h, fw, fy + fh - (y + h)))
        self.free = [
            a for i, a in enumerate(rects)
            if not any(j != i and _rect_contains(b, a) and (b != a or j < i) for j, b in enumerate(rects))
        ]


def _pack(sizes, order, sheet_w, sheet_h, gap, heuristic):
    """sizes[i] = (Breite, Höhe). Gibt Seiten zurück: [[(i, x, y), …], …]."""
    pages, packers = [], []
    for i in order:
        w, h = sizes[i][0] + gap, sizes[i][1] + gap
        for page, packer in zip(pages, packers):
            pos = packer.place(w, h, heuristic)
            if pos is not None:
                page.append((i, pos[0], pos[1]))
                break
        else:
            packer = _MaxRects(sheet_w + gap, sheet_h + gap)
            pos = packer.place(w, h, heuristic)
            if pos is None:
                return None
            pages.append([(i, pos[0], pos[1])])
            packers.append(packer)
    return pages


def layout_blocks(blocks, gap, max_width, paginate, page_h, arrange=True):
    """
    Ordnet die Designs der Dateien möglichst platzsparend an (mehrere Verfahren und
    Reihenfolgen werden probiert, das dichteste Ergebnis gewinnt). Optional wird eine
    neue Leinwand begonnen, sobald die aktuelle (max_width x page_h mm) voll ist.
    Die Designs werden direkt verschoben (x, y, offsetX, offsetY, transform).
    blocks = [(Path, [Designs])]. Gibt (Seiten, Hinweise) zurück; Seiten = Listen von Designs.
    """
    warnings = []
    if not arrange:
        return [[d for _path, displays in blocks for d in displays]], warnings

    boxes, unplaced = {}, []
    for bi, (path, displays) in enumerate(blocks):
        box = union_bbox(displays)
        if box is None:
            if displays:
                warnings.append(
                    f"„{path.name}“: Größe nicht bestimmbar, Designs bleiben an ihrer Originalposition."
                )
            unplaced.append(bi)
        else:
            boxes[bi] = box
    sizes = {bi: (b[2] - b[0], b[3] - b[1]) for bi, b in boxes.items()}

    use_pages = bool(paginate and page_h)
    sheet_w = max([max_width] + [w for w, _h in sizes.values()])
    sheet_h = page_h if use_pages else 1e6
    oversize, normal = [], []
    for bi, (w, h) in sizes.items():
        too_big = w > max_width or (use_pages and h > page_h)
        if too_big:
            warnings.append(
                f"„{blocks[bi][0].name}“ ({w:.0f} × {h:.0f} mm) ist größer als die Leinwand."
            )
        (oversize if (too_big and use_pages) else normal).append(bi)

    placed_pages = []
    if normal:
        orders = [
            list(normal),
            sorted(normal, key=lambda i: (-sizes[i][1], -sizes[i][0])),
            sorted(normal, key=lambda i: (-sizes[i][0], -sizes[i][1])),
            sorted(normal, key=lambda i: -(sizes[i][0] * sizes[i][1])),
        ]
        best = None
        for order in orders:
            for heuristic in ("bl", "bssf"):
                pages = _pack(sizes, order, sheet_w, sheet_h, gap, heuristic)
                if pages is None:
                    continue
                score = (len(pages), sum(max(y + sizes[i][1] for i, _x, y in pg) for pg in pages))
                if best is None or score < best[0]:
                    best = (score, pages)
        placed_pages = best[1]
    for bi in oversize:
        placed_pages.append([(bi, 0.0, 0.0)])

    # z-Reihenfolge: jede Datei bekommt einen eigenen Bereich (nach ursprünglicher Reihenfolge)
    z_base, z_acc = {}, 0
    for bi, (_path, displays) in enumerate(blocks):
        z_base[bi] = z_acc
        z_values = [d["zOrder"] for d in displays if _num(d.get("zOrder"))]
        if z_values:
            z_acc += max(z_values)

    pages_out = []
    for page in placed_pages:
        out = []
        for bi, x, y in sorted(page):
            dx, dy = x - boxes[bi][0], y - boxes[bi][1]
            for d in blocks[bi][1]:
                # x/y = linke obere Ecke; offsetX/offsetY = Verschiebung in der Transformation
                for key, delta in (("x", dx), ("y", dy), ("offsetX", dx), ("offsetY", dy)):
                    if _num(d.get(key)):
                        d[key] += delta
                tf = d.get("transform")
                if isinstance(tf, list) and len(tf) == 6 and _num(tf[4]) and _num(tf[5]):
                    tf[4] += dx   # Verschiebung (e, f) der Transformationsmatrix
                    tf[5] += dy
                if _num(d.get("zOrder")):
                    d["zOrder"] += z_base[bi]
            out.extend(blocks[bi][1])
        pages_out.append(out)
    if not pages_out:
        pages_out = [[]]
    for bi in unplaced:
        pages_out[0].extend(blocks[bi][1])
    return pages_out, warnings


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

    # Grundgerüst: Datei, die zum Gerät (und Material) passt, kommt zuerst
    if len(usable) > 1:
        flags = [
            (profile_label is None or matches_device(proj, profile_label),
             bool(MATERIAL_HINT.search(json.dumps(proj, ensure_ascii=False))))
            for _p, proj in usable
        ]
        base_pos = pick_base_index(flags, use_material)
        if base_pos:
            usable.insert(0, usable.pop(base_pos))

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
    pages, layout_warnings = layout_blocks(blocks, gap, max_width, paginate, page_h, arrange)
    warnings.extend(layout_warnings)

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


def _write_report(out, report_lines, warnings):
    report_path = out.with_name(out.stem + " - Bericht.txt")
    lines = [f"{APP_TITLE} – Bericht vom {time.strftime('%d.%m.%Y %H:%M:%S')}", ""]
    lines += report_lines
    if warnings:
        lines += ["", "Hinweise:"] + [f"- {w}" for w in warnings]
    try:
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        return None
    return report_path


def _output_path(source_name, ext):
    AUSGABE_ORDNER.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch for ch in source_name if ch.isalnum() or ch in " -_") or "Quelle"
    stamp = time.strftime("%Y-%m-%d %H-%M-%S")
    return AUSGABE_ORDNER / f"Zusammengeführt - {safe} - {stamp}{ext}"


def write_merged(merged, source_name, report_lines, warnings):
    out = _output_path(source_name, ".xcs")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(merged, fh, ensure_ascii=False, separators=(",", ":"))
    return out, _write_report(out, report_lines, warnings)


# --------------------------------------------------------------------------
# .xs (neues Format ab xTool Studio 1.7, ZIP-Archiv) lesen und zusammenführen
# --------------------------------------------------------------------------
# Aufbau (laut Community-Dokumentation): ZIP mit
#   .format, project.json, profiles.json   (Einstellungsprofile)
#   devices/device-<id>.json               (Zuordnung Objekt -> Profil unter
#                                           processing[Leinwand].modes.<Modus>.bindings)
#   canvases/<id>.json                     (Leinwand)
#   canvases/<id>/displays-<n>.json        (die Designs, in Teilen; ohne Einstellungen)
#   vectors/…, resources/…                 (ausgelagerte Pfade, Bilder, Vorschau)
# Die Designs selbst haben dieselbe Form wie in .xcs. Auch hier arbeitet der Code
# bewusst tolerant und meldet Auffälligkeiten im Bericht.
_CANVAS_FILE = re.compile(r"^canvases/([^/]+)\.json$")
_CHUNK_FILE = re.compile(r"^canvases/([^/]+)/displays-(\d+)\.json$")
_DEVICE_FILE = re.compile(r"^devices/device-([^/]+)\.json$")


class XsArchive:
    """Ein .xs-Projekt (ZIP) im Arbeitsspeicher."""

    def __init__(self, entries=None, infos=None):
        self.entries = entries if entries is not None else {}
        self.infos = infos if infos is not None else {}

    @classmethod
    def read(cls, path):
        entries, infos = {}, {}
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                entries[info.filename] = zf.read(info)
                infos[info.filename] = (info.date_time, info.compress_type, info.external_attr)
        return cls(entries, infos)

    def copy(self):
        return XsArchive(dict(self.entries), dict(self.infos))

    def json(self, name):
        return json.loads(self.entries[name].decode("utf-8-sig"))

    def set_json(self, name, obj):
        self.entries[name] = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def names(self, pattern):
        return sorted(n for n in self.entries if pattern.match(n))

    def write(self, path):
        order = sorted(self.entries, key=lambda n: 0 if n == ".format" else 1)  # stabil
        with zipfile.ZipFile(path, "w") as zf:
            for name in order:
                date_time, compress, attr = self.infos.get(
                    name, (time.localtime()[:6], zipfile.ZIP_DEFLATED, 0o644 << 16)
                )
                zi = zipfile.ZipInfo(name, date_time=date_time)
                zi.compress_type = compress
                zi.external_attr = attr
                zf.writestr(zi, self.entries[name])


def xs_canvases(arch):
    """Leinwand-ID -> {"json": Dateiname oder None, "chunks": [Dateinamen]} in Projektreihenfolge."""
    found = {}
    for name in arch.entries:
        m = _CANVAS_FILE.match(name)
        if m:
            found.setdefault(m.group(1), {"json": None, "chunks": []})["json"] = name
            continue
        m = _CHUNK_FILE.match(name)
        if m:
            found.setdefault(m.group(1), {"json": None, "chunks": []})["chunks"].append((int(m.group(2)), name))
    for info in found.values():
        info["chunks"] = [n for _, n in sorted(info["chunks"])]
    project_text = arch.entries.get("project.json", b"").decode("utf-8", "replace")

    def position(cid):
        pos = project_text.find(cid)
        return pos if pos >= 0 else 10 ** 9

    return dict(sorted(found.items(), key=lambda kv: (position(kv[0]), kv[0])))


def _chunk_list(obj):
    """Die (veränderbare) Liste der Designs eines Chunks – oder None bei unbekannter Struktur."""
    if isinstance(obj, list):
        return obj
    if isinstance(obj, dict):
        v = obj.get("displays")
        if isinstance(v, list):
            return v
        for v in obj.values():
            if isinstance(v, list) and any(isinstance(i, dict) and ("id" in i or "type" in i) for i in v):
                return v
        for v in obj.values():
            if isinstance(v, list) and not v:
                return v
    return None


def xs_displays(arch, canvases):
    """Liest alle Designs. Gibt ({Chunkname: (Objekt, Liste)}, [Designs]) zurück."""
    chunks, displays = {}, []
    for info in canvases.values():
        for name in info["chunks"]:
            obj = arch.json(name)
            lst = _chunk_list(obj)
            if lst is None:
                raise ValueError(f"Unbekannte Struktur in „{name}“.")
            chunks[name] = (obj, lst)
            displays.extend(d for d in lst if isinstance(d, dict))
    return chunks, displays


def xs_text(arch):
    parts = []
    for name in ("project.json", ".format"):
        if name in arch.entries:
            parts.append(arch.entries[name].decode("utf-8", "replace"))
    for name in arch.names(_DEVICE_FILE):
        parts.append(name)
        parts.append(arch.entries[name].decode("utf-8", "replace"))
    return " ".join(parts)


def xs_matches_device(arch, label):
    text = xs_text(arch).lower()
    return any(re.search(p, text) for p in GERAETE.get(label, {}).get("patterns", []))


def xs_material_hint(arch):
    for name in ("project.json", "profiles.json", *arch.names(_DEVICE_FILE)):
        if name in arch.entries and MATERIAL_HINT.search(arch.entries[name].decode("utf-8", "replace")):
            return True
    return False


def _profiles_get(arch):
    """Gibt (Objekt, {Profil-ID: Profil}, als_Liste) zurück."""
    if "profiles.json" not in arch.entries:
        return {"profiles": {}}, {}, False
    obj = arch.json("profiles.json")
    container = obj.get("profiles") if isinstance(obj, dict) else None
    if isinstance(container, dict):
        return obj, container, False
    if isinstance(container, list):
        mapping = {
            (p.get("id") if isinstance(p, dict) and p.get("id") else str(i)): p
            for i, p in enumerate(container)
        }
        return obj, mapping, True
    if isinstance(obj, dict):
        obj["profiles"] = {}
        return obj, obj["profiles"], False
    return {"profiles": {}}, {}, False


def _profiles_put(obj, mapping, as_list):
    obj["profiles"] = list(mapping.values()) if as_list else mapping


def _iter_bindings(dev):
    """Liefert (Leinwand-ID, Modus, Modus-Dict) für alle Bindungslisten einer Geräte-Datei."""
    proc = dev.get("processing") if isinstance(dev, dict) else None
    if isinstance(proc, dict):
        for cid, pc in proc.items():
            modes = pc.get("modes") if isinstance(pc, dict) else None
            if isinstance(modes, dict):
                for mode, mv in modes.items():
                    if isinstance(mv, dict) and isinstance(mv.get("bindings"), list):
                        yield cid, mode, mv


def _binding_ref(binding, profile_ids):
    for key, val in binding.items():
        if isinstance(val, str) and val in profile_ids:
            return key, val
    return None, None


def _merge_bindings(bindings):
    """Fasst Zuordnungen mit gleichem Profil zusammen und entfernt leere."""
    merged, index = [], {}
    for b in bindings:
        if not isinstance(b, dict) or not isinstance(b.get("displayIds"), list):
            merged.append(b)
            continue
        key = json.dumps({k: v for k, v in b.items() if k != "displayIds"}, sort_keys=True, ensure_ascii=False)
        if key in index:
            target = merged[index[key]]["displayIds"]
            target.extend(i for i in b["displayIds"] if i not in target)
        else:
            index[key] = len(merged)
            merged.append(b)
    return [
        b for b in merged
        if not (isinstance(b, dict) and isinstance(b.get("displayIds"), list) and not b["displayIds"])
    ]


def _bump_counts(obj, old, new):
    """Passt Zähler wie "displayCount" an, falls die Leinwand-/Projektdatei solche enthält."""
    changed = False
    if isinstance(obj, dict):
        for key, val in list(obj.items()):
            if (isinstance(val, int) and not isinstance(val, bool) and val == old
                    and re.search(r"display.*(count|total|num)|(count|total|num).*display", key, re.I)):
                obj[key] = new
                changed = True
            elif isinstance(val, (dict, list)):
                changed |= _bump_counts(val, old, new)
    elif isinstance(obj, list):
        for val in obj:
            changed |= _bump_counts(val, old, new)
    return changed


_BUILTIN_S1_40W_B64 = (
    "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"
    "GK//eh8CAACuCAAADQAAAAAAAAAAAAAAgAGfAgAAcHJvZmlsZXMuanNvblBLAQIUAxQAAAAIAJVwfV0sxzt8RgEAAE0CAAAy"
    "AAAAAAAAAAAAAACAAekEAABjYW52YXNlcy9lMDhjYzZmYS04YWQyLTQ1ZWQtODNmNS0xMmIwNWMzYmMxNjkuanNvblBLAQIU"
    "AxQAAAAIAJVwfV27RoD+mAMAADcVAAA9AAAAAAAAAAAAAACAAX8GAABjYW52YXNlcy9lMDhjYzZmYS04YWQyLTQ1ZWQtODNm"
    "NS0xMmIwNWMzYmMxNjkvZGlzcGxheXMtMC5qc29uUEsBAhQDFAAAAAgAlXB9XWghMaGoBwAA7iQAABkAAAAAAAAAAAAAAIAB"
    "cgoAAGRldmljZXMvZGV2aWNlLU1EMi0xLmpzb25QSwECFAMUAAAACACVcH1dlCFYn3kAAADFAAAAJQAAAAAAAAAAAAAAgAFR"
    "EgAAcmVzb3VyY2VzL3Byb2plY3QtY292ZXIucG5nLm1ldGEuanNvblBLAQIUAxQAAAAIAJVwfV2kG/+fPwAAAEYAAAAbAAAA"
    "AAAAAAAAAACAAQ0TAAByZXNvdXJjZXMvcHJvamVjdC1jb3Zlci5wbmdQSwECFAMUAAAACACVcH1dD51r8AQAAAACAAAABwAA"
    "AAAAAAAAAAAAgAGFEwAALmZvcm1hdFBLBQYAAAAACQAJAKACAACuEwAAAAA="
)


def _rand_id(prefix):
    """Zufällige 12-stellige ID im Stil von xTool Studio, z. B. "binding:xQKxFNZ0TVLF"."""
    alphabet = string.ascii_letters + string.digits
    return prefix + "".join(random.choice(alphabet) for _ in range(12))


def builtin_xs_template(label):
    """Eingebaute Vorlage (nur xTool S1 40 W, Material 1/8" (3 mm) Basswood Plywood)."""
    if label != "xTool S1":
        return None
    try:
        return XsArchive.read(io.BytesIO(base64.b64decode(_BUILTIN_S1_40W_B64)))
    except Exception:
        return None


def xs_validate(arch):
    """Prüft, ob alle Verweise (Profile, Patches, Zuordnungen, Designs) auflösbar sind."""
    problems = []
    profiles = _profiles_get(arch)[1]
    canv = xs_canvases(arch)
    ids_by_canvas = {}
    for cid, info in canv.items():
        ids = set()
        for name in info["chunks"]:
            lst = _chunk_list(arch.json(name)) or []
            ids.update(d.get("id") for d in lst if isinstance(d, dict))
        ids_by_canvas[cid] = ids
    for dname in arch.names(_DEVICE_FILE):
        dev = arch.json(dname)
        processing = dev.get("processing") if isinstance(dev, dict) else None
        if not isinstance(processing, dict):
            continue
        for cid, pc in processing.items():
            if cid not in canv:
                problems.append(f"Einstellungen für nicht vorhandene Leinwand {str(cid)[:8]}")
                continue
            for mode, mv in ((pc.get("modes") if isinstance(pc, dict) else None) or {}).items():
                if not isinstance(mv, dict):
                    continue
                patches = mv.get("patches") or {}
                bindings = [b for b in (mv.get("bindings") or []) if isinstance(b, dict)]
                binding_ids = {b.get("bindingId") for b in bindings}
                for ref in mv.get("profileRefs") or []:
                    if ref not in profiles:
                        problems.append(f"Profil {ref} fehlt")
                for pid, patch in patches.items():
                    if isinstance(patch, dict) and patch.get("profileId") not in profiles:
                        problems.append(f"Patch {pid} verweist auf fehlendes Profil")
                for b in bindings:
                    if "canvasId" in b and b["canvasId"] != cid:
                        problems.append("Zuordnung mit falscher Leinwand-ID")
                    if "baseProfileId" in b and b["baseProfileId"] not in profiles:
                        problems.append(f"Profil {b['baseProfileId']} fehlt")
                    for pid in b.get("patchIds") or []:
                        if pid not in patches:
                            problems.append(f"Patch {pid} fehlt")
                    if b.get("shadowOf") and b["shadowOf"] not in binding_ids:
                        problems.append(f"Zuordnung {b['shadowOf']} fehlt")
                    for did in b.get("displayIds") or []:
                        if did not in ids_by_canvas[cid]:
                            problems.append(f"Zuordnung zu fehlendem Objekt {str(did)[:8]}")
    return sorted(set(problems))


def _split_bindings(bindings, page_of, cids):
    """Verteilt Zuordnungen (inkl. Schatten-Zuordnungen) auf die Leinwände je Seite."""
    out = [[] for _ in cids]
    shadows, reals, others = {}, [], []
    for b in bindings:
        if not isinstance(b, dict):
            others.append(b)
        elif b.get("shadowOf"):
            shadows.setdefault(b["shadowOf"], []).append(b)
        else:
            reals.append(b)
    known = {b.get("bindingId") for b in reals}
    for b in reals:
        ids = b.get("displayIds") if isinstance(b.get("displayIds"), list) else []
        by_page = {}
        for did in ids:
            by_page.setdefault(page_of.get(did, 0), []).append(did)
        for n, page in enumerate(sorted(by_page) or [0]):
            nb = copy.deepcopy(b)
            if n > 0:
                nb["bindingId"] = _rand_id("binding:")
            if "canvasId" in nb:
                nb["canvasId"] = cids[page]
            if "displayIds" in nb:
                nb["displayIds"] = by_page.get(page, [])
            out[page].append(nb)
            for s in shadows.get(b.get("bindingId"), []):
                ns = copy.deepcopy(s)
                if n > 0:
                    ns["bindingId"] = _rand_id("binding:")
                ns["shadowOf"] = nb.get("bindingId")
                if "canvasId" in ns:
                    ns["canvasId"] = cids[page]
                out[page].append(ns)
    for bid, lst in shadows.items():
        if bid not in known:          # Schatten ohne Original bleiben auf der ersten Leinwand
            for s in lst:
                ns = copy.deepcopy(s)
                if "canvasId" in ns:
                    ns["canvasId"] = cids[0]
                out[0].append(ns)
    out[0].extend(others)
    return out


def xs_add_canvases(base, devices, target_cid, pages, canvas_json, chunk_meta):
    """
    Legt für die Seiten 2… weitere Leinwände an (Leinwand-Datei, Designs, Einstellungen,
    Eintrag in project.json) und verteilt Zuordnungen und Designs.
    pages = Listen von Designs je Leinwand; Seite 1 bleibt auf der Zielleinwand.
    """
    page_of = {d.get("id"): n for n, page in enumerate(pages) for d in page}
    cids = [target_cid] + [str(uuid.uuid4()) for _ in pages[1:]]

    for dev in devices:
        processing = dev.get("processing")
        if not isinstance(processing, dict) or target_cid not in processing:
            continue
        pc = processing[target_cid]
        new_pc = {cid: {k: copy.deepcopy(v) for k, v in pc.items() if k != "modes"} for cid in cids[1:]}
        for cid in cids[1:]:
            new_pc[cid]["id"] = cid
            new_pc[cid]["modes"] = {}
        for mode, mv in (pc.get("modes") or {}).items():
            if not isinstance(mv, dict):
                continue
            per_page = _split_bindings(mv.get("bindings") or [], page_of, cids)
            patches = mv.get("patches") or {}
            for n, cid in enumerate(cids[1:], start=1):
                used = {pid for b in per_page[n] if isinstance(b, dict) for pid in b.get("patchIds") or []}
                nmv = {k: copy.deepcopy(v) for k, v in mv.items() if k not in ("bindings", "patches")}
                nmv["bindings"] = per_page[n]
                nmv["patches"] = {pid: copy.deepcopy(p) for pid, p in patches.items() if pid in used}
                if "ignoredDisplayIds" in nmv:
                    nmv["ignoredDisplayIds"] = [i for i in nmv["ignoredDisplayIds"] if page_of.get(i) == n]
                new_pc[cid]["modes"][mode] = nmv
            mv["bindings"] = per_page[0]
            if "ignoredDisplayIds" in mv:
                mv["ignoredDisplayIds"] = [i for i in mv["ignoredDisplayIds"] if page_of.get(i, 0) == 0]
        processing.update(new_pc)
        cpd = dev.get("customProjectData")
        if isinstance(cpd, dict):
            for val in cpd.values():
                if isinstance(val, dict) and target_cid in val:
                    for cid in cids[1:]:
                        val[cid] = copy.deepcopy(val[target_cid])

    for n, cid in enumerate(cids[1:], start=1):
        page = pages[n]
        page_ids = {d.get("id") for d in page}
        cj = copy.deepcopy(canvas_json)
        cj["id"] = cid
        cj["title"] = _next_title(canvas_json.get("title"), n + 1)
        tags = {d.get("groupTag") for d in page if d.get("groupTag")}
        for d in page:
            tags.update(d.get("groupTags") or [])
        if isinstance(cj.get("groupData"), dict):
            cj["groupData"] = {k: v for k, v in cj["groupData"].items() if k in tags}
        cfg = (cj.get("extendInfo") or {}).get("displayProcessConfigMap")
        if isinstance(cfg, dict):
            cj["extendInfo"]["displayProcessConfigMap"] = {k: v for k, v in cfg.items() if k in page_ids}
        layout = cj.get("chunkLayout")
        if not isinstance(layout, dict):
            layout = cj["chunkLayout"] = {}
        layout.update({"displayCount": len(page), "chunkCount": 1, "chunkIndexes": [0]})
        base.set_json(f"canvases/{cid}.json", cj)
        chunk = dict(chunk_meta)
        chunk.update({"canvasId": cid, "chunkIndex": 0, "displays": page})
        base.set_json(f"canvases/{cid}/displays-0.json", chunk)

    if "project.json" in base.entries:
        proj = base.json("project.json")
        modules = proj.get("modules")
        if isinstance(modules, dict) and isinstance(modules.get("canvases"), list):
            modules["canvases"].extend(c for c in cids[1:] if c not in modules["canvases"])
            base.set_json("project.json", proj)


def merge_xs(sources, gap=STANDARD_ABSTAND, max_width=400, template=None, use_material=True,
             apply_all=False, paginate=False, page_h=None, profile_label=None,
             fallback_template=None):
    """
    Führt mehrere .xs-Projekte zu einem zusammen (alle Designs auf einer Leinwand).
    `sources`  = Liste von (Path, XsArchive).
    Ohne Vorlage dient die am besten passende Quelldatei (Gerät + Material) als
    unverändertes Grundgerüst; ihre Designs und Einstellungen bleiben unberührt,
    die übrigen Dateien werden hinzugefügt (inkl. Profile, Patches und Zuordnungen).
    `template` = optionale Vorlage (Gerät, Lasermodul, Material, Profile); sie ersetzt
                 das Grundgerüst, wenn `use_material` gesetzt ist.
    `fallback_template` = wird nur genutzt, wenn keine Datei zu Gerät + Material passt.
    Gibt ein Dict mit "archive", "warnings", "report", "files", "displays",
    "canvases", "without_params" zurück.
    """
    warnings, report = [], []
    usable = []
    for path, arch in sources:
        canv = xs_canvases(arch)
        if not any(info["chunks"] for info in canv.values()):
            names = ", ".join(list(arch.entries)[:6])
            warnings.append(
                f"„{path.name}“ übersprungen: unbekanntes .xs-Format (Einträge: {names} …)."
            )
            continue
        usable.append((path, arch, canv))
    if not usable:
        raise ValueError("Keine der Dateien hat ein bekanntes .xs-Format.")

    # ---- Grundgerüst bestimmen
    base_idx = None
    use_template = template is not None and use_material
    if use_template:
        base = template.copy()
    else:
        flags = [
            (profile_label is None or xs_matches_device(arch, profile_label), xs_material_hint(arch))
            for _p, arch, _c in usable
        ]
        base_idx = pick_base_index(flags, use_material)
        qualifies = flags[base_idx][0] and (flags[base_idx][1] or not use_material)
        if not qualifies and use_material and fallback_template is not None:
            use_template, template, base_idx = True, fallback_template, None
            base = template.copy()
            report.append("Grundgerüst: eingebaute Vorlage (S1 40 W, 3 mm Basswood Plywood)")
        else:
            base = usable[base_idx][1].copy()
            if profile_label and not flags[base_idx][0]:
                detected = [lab for lab in GERAETE if xs_matches_device(base, lab)]
                if detected:
                    warnings.append(
                        f"Keine der Dateien ist für den {profile_label} gespeichert – das Grundgerüst "
                        f"(Gerät {', '.join(detected)}) stammt aus „{usable[base_idx][0].name}“."
                    )
            if use_material and not flags[base_idx][1]:
                warnings.append(
                    f"Das Material {MATERIAL_BASSWOOD} wurde in keiner Datei erkannt – es gilt das "
                    f"Material aus „{usable[base_idx][0].name}“. Bitte prüfe es in xTool Studio."
                )

    base_canv = xs_canvases(base)
    candidates = [cid for cid, info in base_canv.items() if info["chunks"]]
    if not candidates:
        raise ValueError("Die Vorlage hat ein unbekanntes .xs-Format." if use_template
                         else "Unbekanntes .xs-Format in der Basisdatei.")
    target_cid = candidates[0]
    if len(base_canv) > 1:
        warnings.append("Die Basisdatei enthält mehrere Leinwände – nur die erste wird verwendet.")

    base_chunks, base_displays_all = xs_displays(base, base_canv)
    target_chunk_names = base_canv[target_cid]["chunks"]
    target_displays = [d for n in target_chunk_names for d in base_chunks[n][1] if isinstance(d, dict)]

    prof_obj, base_profiles, prof_as_list = _profiles_get(base)
    dev_names = base.names(_DEVICE_FILE)
    base_devs = {n: base.json(n) for n in dev_names}
    canvas_json_name = base_canv[target_cid]["json"]
    base_cj = base.json(canvas_json_name) if canvas_json_name else {}

    # ---- Prozess-Einstellungen der Zielleinwand im Grundgerüst
    modes_b, dev_b = {}, None
    if base_devs:
        dev_name = next(
            (n for n, d in base_devs.items()
             if isinstance(d.get("processing"), dict) and target_cid in d["processing"]),
            dev_names[0],
        )
        dev_b = base_devs[dev_name]
        if not isinstance(dev_b.get("processing"), dict):
            dev_b["processing"] = {}
        pc_b = dev_b["processing"].setdefault(
            target_cid, {"id": target_cid, "activeMode": "LASER_PLANE", "modes": {}}
        )
        modes_b = pc_b.setdefault("modes", {})

    first_block = None
    if use_template:
        # Vorlage: Beispiel-Designs, -Zuordnungen und -Konfigurationen entfernen
        for _name, (_obj, lst) in base_chunks.items():
            lst.clear()
        for dev in base_devs.values():
            for _cid, _mode, mv in _iter_bindings(dev):
                mv["bindings"] = []
                if "ignoredDisplayIds" in mv:
                    mv["ignoredDisplayIds"] = []
        ext = base_cj.get("extendInfo") if isinstance(base_cj, dict) else None
        if isinstance(ext, dict) and isinstance(ext.get("displayProcessConfigMap"), dict):
            ext["displayProcessConfigMap"] = {}
        used_ids, used_groups = set(), set()
    else:
        used_ids = {d.get("id") for d in base_displays_all if d.get("id") is not None}
        used_groups = {d.get("groupTag") for d in base_displays_all if d.get("groupTag")}
        first_block = (usable[base_idx][0], target_displays)
    target_before = len(target_displays)
    total_before = len(base_displays_all)

    used_binding_ids = {
        b.get("bindingId") for dev in base_devs.values()
        for _c, _m, mv in _iter_bindings(dev) for b in mv["bindings"] if isinstance(b, dict)
    }

    # Material-Voreinstellungen der Vorlage je Bearbeitungsart: (Modus, Art) -> (Profil, [Patches])
    template_by_type = {}
    if use_template and apply_all:
        for mode, mv in modes_b.items():
            for pid in mv.get("profileRefs") or list(base_profiles):
                prof = base_profiles.get(pid)
                if isinstance(prof, dict) and isinstance(prof.get("processingType"), str):
                    patch_ids = [i for i, p in (mv.get("patches") or {}).items()
                                 if isinstance(p, dict) and p.get("profileId") == pid]
                    template_by_type.setdefault((mode, prof["processingType"]), (pid, patch_ids))

    def import_profile(ref, prof):
        existing = base_profiles.get(ref)
        if existing is None:
            base_profiles[ref] = copy.deepcopy(prof)
            return ref
        if existing == prof:
            return ref
        new_ref = _rand_id("profile:")
        clone = copy.deepcopy(prof)
        if isinstance(clone, dict) and clone.get("id") == ref:
            clone["id"] = new_ref
        base_profiles[new_ref] = clone
        return new_ref

    stats = {"replaced": 0, "unmatched": set()}

    def merge_mode(name, mode, mv_s, src_profiles, display_map):
        """Übernimmt Profile, Patches und Zuordnungen eines Modus in die Zielleinwand."""
        mv_b = modes_b.get(mode)
        if mv_b is None:
            mv_b = {"ignoredDisplayIds": [], "data": copy.deepcopy(mv_s.get("data") or {}),
                    "profileRefs": [], "patches": {}, "bindings": []}
            modes_b[mode] = mv_b
        for key, default in (("ignoredDisplayIds", []), ("profileRefs", []), ("patches", {}), ("bindings", [])):
            mv_b.setdefault(key, copy.deepcopy(default))

        data_s, data_b = mv_s.get("data") or {}, mv_b.get("data") or {}
        diffs = [k for k in ("material", "thickness") if k in data_s and k in data_b and data_s[k] != data_b[k]]
        if diffs:
            warnings.append(
                f"„{name}“ verwendet ein anderes Material bzw. eine andere Dicke als das Grundgerüst "
                f"({', '.join(diffs)}). Die Einstellungen der Objekte wurden unverändert übernommen."
            )

        pmap, patch_map, bmap = {}, {}, {}

        def prof(old):
            if old in pmap:
                return pmap[old]
            src_p = src_profiles.get(old)
            new = import_profile(old, src_p) if src_p is not None else old
            pmap[old] = new
            if new not in mv_b["profileRefs"]:
                mv_b["profileRefs"].append(new)
            return new

        def patch(old):
            if old in patch_map:
                return patch_map[old]
            src_patch = (mv_s.get("patches") or {}).get(old)
            if src_patch is None:
                patch_map[old] = old
                return old
            np = copy.deepcopy(src_patch)
            if isinstance(np, dict) and isinstance(np.get("profileId"), str):
                np["profileId"] = prof(np["profileId"])
            new = old
            existing = mv_b["patches"].get(old)
            if existing is not None and existing != np:
                new = _rand_id("patch:")
                if isinstance(np, dict) and "id" in np:
                    np["id"] = new
            mv_b["patches"][new] = np
            patch_map[old] = new
            return new

        for b in mv_s.get("bindings") or []:
            if isinstance(b, dict) and isinstance(b.get("bindingId"), str):
                new = b["bindingId"]
                if new in used_binding_ids:
                    new = _rand_id("binding:")
                bmap[b["bindingId"]] = new
                used_binding_ids.add(new)

        for b in mv_s.get("bindings") or []:
            if not isinstance(b, dict):
                continue
            nb = copy.deepcopy(b)
            if isinstance(nb.get("bindingId"), str):
                nb["bindingId"] = bmap.get(nb["bindingId"], nb["bindingId"])
            if "canvasId" in nb:
                nb["canvasId"] = target_cid
            if isinstance(nb.get("displayIds"), list):
                nb["displayIds"] = [display_map.get(i, i) for i in nb["displayIds"]]
            if isinstance(nb.get("shadowOf"), str):
                nb["shadowOf"] = bmap.get(nb["shadowOf"], nb["shadowOf"])
            old_prof = nb.get("baseProfileId")
            src_prof = src_profiles.get(old_prof) if isinstance(old_prof, str) else None
            ptype = src_prof.get("processingType") if isinstance(src_prof, dict) else None
            repl = template_by_type.get((mode, ptype)) if (apply_all and use_template) else None
            if repl:
                nb["baseProfileId"] = repl[0]
                if repl[1]:
                    nb["patchIds"] = list(repl[1])
                else:
                    nb.pop("patchIds", None)
                stats["replaced"] += len(nb.get("displayIds") or [])
            else:
                if apply_all and use_template:
                    stats["unmatched"].add(str(ptype) if ptype else "unbekannt")
                if isinstance(old_prof, str):
                    nb["baseProfileId"] = prof(old_prof)
                if isinstance(nb.get("patchIds"), list):
                    nb["patchIds"] = [patch(i) for i in nb["patchIds"]]
            mv_b["bindings"].append(nb)

        for did in mv_s.get("ignoredDisplayIds") or []:
            did = display_map.get(did, did)
            if did not in mv_b["ignoredDisplayIds"]:
                mv_b["ignoredDisplayIds"].append(did)

    blocks = [first_block] if first_block else []
    union_layers, union_groups, union_cfg = {}, {}, {}
    no_device = []

    for idx, (path, arch, canv) in enumerate(usable):
        if (not use_template) and idx == base_idx:
            n_bind = sum(len(mv["bindings"]) for _c, _m, mv in _iter_bindings(dev_b)) if dev_b else 0
            report.append(
                f"{path.name} (Grundgerüst): {len(canv)} Leinwand/Leinwände, {len(target_displays)} "
                f"Objekt(e), {len(base_profiles)} Profil(e), {n_bind} Zuordnung(en)"
            )
            continue

        _chunks, displays = xs_displays(arch, canv)
        _p_obj, src_profiles, _as_list = _profiles_get(arch)

        # Doppelte IDs (z. B. wenn dieselbe Datei zweimal vorhanden ist)
        mapping, gmap = {}, {}
        for d in displays:
            did = d.get("id")
            if did is not None:
                if did in used_ids:
                    new_id = str(uuid.uuid4())
                    mapping[did] = new_id
                    d["id"] = new_id
                used_ids.add(d["id"])
            gt = d.get("groupTag")
            if gt:
                if gt in used_groups and gt not in gmap:
                    gmap[gt] = str(uuid.uuid4())
                if gt in gmap:
                    d["groupTag"] = gmap[gt]
                used_groups.add(d["groupTag"])
            if isinstance(d.get("groupTags"), list):
                d["groupTags"] = [gmap.get(g, g) for g in d["groupTags"]]

        # Einstellungen der Quelldatei (Profile, Patches, Zuordnungen)
        n_bind = 0
        had_processing = False
        for dname in arch.names(_DEVICE_FILE):
            dev_s = arch.json(dname)
            processing = dev_s.get("processing") if isinstance(dev_s, dict) else None
            if not isinstance(processing, dict):
                continue
            for _cid_s, pc_s in processing.items():
                modes_s = pc_s.get("modes") if isinstance(pc_s, dict) else None
                if not isinstance(modes_s, dict):
                    continue
                for mode, mv_s in modes_s.items():
                    if isinstance(mv_s, dict):
                        had_processing = True
                        n_bind += len(mv_s.get("bindings") or [])
                        if dev_b is None:
                            no_device.append(path.name)
                        else:
                            merge_mode(path.name, mode, mv_s, src_profiles, mapping)
        report.append(
            f"{path.name}: {len(canv)} Leinwand/Leinwände, {len(displays)} Objekt(e), "
            f"{len(src_profiles)} Profil(e), {n_bind} Zuordnung(en)"
        )
        if not had_processing:
            warnings.append(f"„{path.name}“ enthält keine Bearbeitungseinstellungen.")

        # Ebenen, Gruppen und Konfigurationen der Quellleinwände
        for info in canv.values():
            if not info["json"]:
                continue
            cj = arch.json(info["json"])
            if isinstance(cj.get("layerData"), dict):
                for k, v in cj["layerData"].items():
                    union_layers.setdefault(k, v)
            if isinstance(cj.get("groupData"), dict):
                for k, v in cj["groupData"].items():
                    union_groups.setdefault(gmap.get(k, k), v)
            cfg = (cj.get("extendInfo") or {}).get("displayProcessConfigMap")
            if isinstance(cfg, dict):
                for k, v in cfg.items():
                    union_cfg.setdefault(mapping.get(k, k), v)

        blocks.append((path, displays))

        # ausgelagerte Pfade und Bilder übernehmen
        for name, data in arch.entries.items():
            if not (name.startswith("vectors/") or name.startswith("resources/")):
                continue
            if "cover" in name.lower():
                continue
            if name not in base.entries:
                base.entries[name] = data
                info = arch.infos.get(name)
                if info is not None:
                    base.infos[name] = info
            elif base.entries[name] != data:
                warnings.append(f"„{name}“ existiert in mehreren Dateien mit unterschiedlichem Inhalt.")

    if no_device:
        warnings.append(
            "Keine Geräte-Datei gefunden – die Bearbeitungseinstellungen konnten nicht übernommen werden."
        )
    if use_template and not xs_material_hint(template):
        warnings.append(
            f"In der Vorlage wurde das Material {MATERIAL_BASSWOOD} nicht erkannt. "
            "Bitte prüfe in xTool Studio das eingestellte Material."
        )
    if apply_all and use_template:
        if not template_by_type:
            warnings.append(
                "Die Vorlage enthält keine Profile mit Bearbeitungsart – die Material-Voreinstellungen "
                "konnten nicht angewendet werden."
            )
        elif stats["unmatched"]:
            warnings.append(
                "Für diese Bearbeitungsarten enthält die Vorlage keine Voreinstellung, die Objekte "
                "behalten ihre Werte aus den Dateien: " + ", ".join(sorted(stats["unmatched"])) + "."
            )
        report.append(f"Material-Voreinstellungen auf {stats['replaced']} Objekt(e) angewendet")

    # ---- Anordnung (platzsparend; optional weitere Leinwände, sobald eine voll ist)
    pages, layout_warnings = layout_blocks(
        blocks, gap, max_width, bool(paginate), page_h, arrange=len(blocks) > 1
    )
    warnings.extend(layout_warnings)
    first_page = pages[0]
    all_displays = [d for page in pages for d in page]

    # ---- Designs der ersten Leinwand in den letzten Teil der Zielleinwand schreiben
    in_place = {id(d) for d in target_displays}
    keep = {id(d) for d in first_page}
    last_name = target_chunk_names[-1]
    for name in target_chunk_names:
        lst = base_chunks[name][1]
        lst[:] = [d for d in lst if not (id(d) in in_place and id(d) not in keep)]
    base_chunks[last_name][1].extend(d for d in first_page if id(d) not in in_place)
    chunk_meta = {k: v for k, v in (base_chunks[last_name][0].items() if isinstance(base_chunks[last_name][0], dict) else [])
                  if k != "displays"}
    for name, (obj, _lst) in base_chunks.items():
        base.set_json(name, obj)

    # ---- Leinwand-Datei: Ebenen, Gruppen, Konfigurationen, Anzahl
    if canvas_json_name:
        for key, union in (("layerData", union_layers), ("groupData", union_groups)):
            if union:
                if not isinstance(base_cj.get(key), dict):
                    base_cj[key] = {}
                for k, v in union.items():
                    base_cj[key].setdefault(k, v)
        if union_cfg:
            ext = base_cj.setdefault("extendInfo", {})
            if not isinstance(ext.get("displayProcessConfigMap"), dict):
                ext["displayProcessConfigMap"] = {}
            for k, v in union_cfg.items():
                ext["displayProcessConfigMap"].setdefault(k, v)
        layout = base_cj.get("chunkLayout")
        if isinstance(layout, dict) and "displayCount" in layout:
            layout["displayCount"] = len(first_page)
        else:
            _bump_counts(base_cj, target_before, len(first_page))
        base.set_json(canvas_json_name, base_cj)
        if len(pages) > 1:
            xs_add_canvases(
                base, [d for d in base_devs.values() if isinstance(d, dict)], target_cid,
                pages, base_cj, chunk_meta,
            )
    if "project.json" in base.entries and total_before > 0:
        obj = base.json("project.json")
        if _bump_counts(obj, total_before, total_before - target_before + len(all_displays)):
            base.set_json("project.json", obj)

    for name, dev in base_devs.items():
        base.set_json(name, dev)
    _profiles_put(prof_obj, base_profiles, prof_as_list)
    base.set_json("profiles.json", prof_obj)

    # ---- Prüfung des Ergebnisses
    problems = xs_validate(base)
    if problems:
        warnings.append("Interne Prüfung: " + "; ".join(problems[:6]) + (" …" if len(problems) > 6 else ""))
    bound = set()
    for dev in base_devs.values():
        for _cid, _mode, mv in _iter_bindings(dev):
            for b in mv["bindings"]:
                if isinstance(b, dict) and isinstance(b.get("displayIds"), list):
                    bound.update(b["displayIds"])
    missing = [d for d in all_displays if d.get("id") not in bound]
    report.append("")
    report.append(
        "Ergebnis: Grundgerüst aus Vorlage" if use_template
        else f"Ergebnis: Grundgerüst aus „{usable[base_idx][0].name}“"
    )
    report.append(
        f"Ergebnis: {len(all_displays)} Objekt(e), davon {len(all_displays) - len(missing)} "
        f"mit Bearbeitungsparametern, {len(missing)} ohne; {len(base_profiles)} Profil(e)"
    )
    report.append("Interne Prüfung: " + ("keine Auffälligkeiten" if not problems else f"{len(problems)} Auffälligkeit(en)"))
    if missing:
        warnings.append(
            f"{len(missing)} von {len(all_displays)} Objekten haben keine gespeicherten "
            "Bearbeitungsparameter (Schneiden/Gravieren, Leistung, Geschwindigkeit). "
            "Diese müssen in xTool Studio noch gesetzt werden."
        )

    return {
        "archive": base,
        "warnings": warnings,
        "report": report,
        "files": len(usable),
        "displays": len(all_displays),
        "canvases": 1,
        "without_params": len(missing),
    }


def write_merged_xs(archive, source_name, report_lines, warnings):
    out = _output_path(source_name, ".xs")
    archive.write(out)
    return out, _write_report(out, report_lines, warnings)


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
        ttk.Label(btn_row, text=f"Version {APP_VERSION}", foreground="gray").pack(side="right")
        ttk.Button(btn_row, text="Update", command=self.open_update_page).pack(side="right", padx=8)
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
            main, text="Alle .xcs- und .xs-Projekte auf einer Leinwand in xTool Studio öffnen"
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
        f2 = ttk.LabelFrame(main, text=" 2. Wo sollen Projektdateien (.xcs / .xs) gesucht werden? ", padding=8)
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
        ttk.Button(drow, text="Vorlage (optional)…", command=self.set_profile_manually).pack(side="left")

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

    def open_update_page(self):
        try:
            webbrowser.open(UPDATE_URL)
            self.status.set("Update-Seite im Browser geöffnet.")
        except Exception:
            messagebox.showinfo("Update", f"Bitte öffne diese Seite im Browser:\n{UPDATE_URL}")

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
            initialdir=str(start), mustexist=True, title="Lokalen Ordner mit Projektdateien wählen"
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
            self.status.set(f"{len(self.files)} Projektdatei(en) (.xcs / .xs) gefunden in „{root.name}“.")
        else:
            self.status.set(f"Keine .xcs- oder .xs-Dateien gefunden in „{root.name}“.")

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
        """Gerät/Lasermodul/Material für das Gerät – aus den Dateien oder einer optionalen Vorlage."""
        templates = self.cfg.get("templates", {})
        profiles = self.cfg.get("profiles", {})
        if use_material:
            return templates.get(label) or profiles.get(label)
        return profiles.get(label) or templates.get(label)

    def get_xs_template(self, label):
        """Optionale .xs-Vorlage für das Gerät (nur wenn du eine über „Vorlage…“ gesetzt hast)."""
        info = self.cfg.get("xs_templates", {}).get(label)
        if not info or not Path(info.get("path", "")).is_file():
            return None
        try:
            return XsArchive.read(Path(info["path"]))
        except Exception:
            return None

    def ask_template_file(self, label, want=None):
        """Fragt nach einer Vorlage-Datei (.xs oder .xcs). Gibt die Endung zurück oder None."""
        if want == ".xs":
            kind, save_hint = " (.xs)", "als .xs (neues Format)"
        elif want == ".xcs":
            kind = " (.xcs)"
            save_hint = (
                "als .xcs – nimm dafür eine vorhandene .xcs-Datei, die mit diesem Gerät gespeichert wurde "
                "(xTool Studio 1.7 und neuer speichert nur noch .xs; dann wähle als Material "
                "„Wie in den Dateien“)"
            )
        else:
            kind, save_hint = " (.xs oder .xcs)", "als .xs (neues Format) – oder nimm eine vorhandene .xcs"
        messagebox.showinfo(
            f"Vorlage für {label}",
            f"Optional: Eine Vorlage-Datei{kind} für den {label} – nur nötig, wenn deine Dateien kein Gerät/Material enthalten:\n\n"
            f"1. Öffne xTool Studio und wähle den {label} (mit dem richtigen Lasermodul).\n"
            f"2. Stelle als Material {MATERIAL_BASSWOOD} ein.\n"
            "3. Lege je ein Objekt für Schneiden, Linien-Gravur, Flächen-Gravur (und bei Bedarf "
            "Bitmap) an und gib ihm die passende Bearbeitungsart.\n"
            f"4. Speichere das Projekt {save_hint}.\n\n"
            "Gerät, Lasermodul, Material und die Voreinstellungen je Bearbeitungsart werden daraus "
            "gelesen und künftig automatisch verwendet. Im nächsten Dialog wählst du diese Datei.",
        )
        patterns = (f"*{want}",) if want else ("*.xs", "*.xcs")
        path = filedialog.askopenfilename(
            title=f"Vorlage für {label} wählen",
            initialdir=str(Path.home()),
            filetypes=[("xTool-Projekt", patterns)],
        )
        if not path:
            return None
        suffix = Path(path).suffix.lower()
        if want and suffix != want:
            messagebox.showinfo("Falsches Format", f"Bitte wähle eine {want}-Datei.")
            return None
        if suffix == ".xs":
            return ".xs" if self.store_xs_template(label, Path(path)) else None
        if suffix == ".xcs":
            return ".xcs" if self.store_xcs_template(label, Path(path)) else None
        messagebox.showinfo("Falsches Format", "Bitte wähle eine .xs- oder .xcs-Datei.")
        return None

    def store_xcs_template(self, label, path):
        try:
            proj = load_xcs(path)
        except Exception as exc:
            messagebox.showerror("Datei nicht lesbar", str(exc))
            return False
        snap = make_snapshot(proj)
        if not snap:
            messagebox.showerror(
                "Keine Geräteinformationen",
                "In dieser Datei sind keine Geräteinformationen gespeichert. "
                "Bitte wähle eine Datei, die mit ausgewähltem Gerät gespeichert wurde.",
            )
            return False
        if not matches_device(proj, label):
            found = describe_device(proj) or "unbekanntes Gerät"
            if not messagebox.askyesno(
                "Anderes Gerät?",
                f"Die Datei ist für „{found}“ gespeichert, nicht für {label}.\n"
                "Trotzdem als Vorlage verwenden?",
            ):
                return False
        if not snap.get("material_hint"):
            if not messagebox.askyesno(
                "Material nicht erkannt",
                f"In der Datei konnte ich das Material {MATERIAL_BASSWOOD} nicht erkennen "
                "(das kann auch an der Dateistruktur liegen).\nTrotzdem als Vorlage verwenden?",
            ):
                return False
        self.cfg.setdefault("templates", {})[label] = snap
        save_config(self.cfg)
        return True

    def store_xs_template(self, label, path):
        try:
            arch = XsArchive.read(path)
        except Exception as exc:
            messagebox.showerror("Datei nicht lesbar", f"Die .xs-Datei konnte nicht gelesen werden:\n{exc}")
            return False
        if not any(info["chunks"] for info in xs_canvases(arch).values()):
            messagebox.showerror(
                "Unbekanntes Format",
                "In dieser .xs-Datei wurde keine Leinwand gefunden.\nEinträge: "
                + ", ".join(list(arch.entries)[:8]),
            )
            return False
        if not xs_matches_device(arch, label):
            if not messagebox.askyesno(
                "Gerät nicht erkannt",
                f"Ich konnte in der Datei nicht erkennen, dass sie für {label} gespeichert wurde "
                "(das kann auch an der Dateistruktur liegen).\nTrotzdem als Vorlage verwenden?",
            ):
                return False
        if not xs_material_hint(arch):
            if not messagebox.askyesno(
                "Material nicht erkannt",
                f"In der Datei konnte ich das Material {MATERIAL_BASSWOOD} nicht erkennen "
                "(das kann auch an der Dateistruktur liegen).\nTrotzdem als Vorlage verwenden?",
            ):
                return False
        try:
            TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
            dest = TEMPLATE_DIR / f"{slug}.xs"
            shutil.copyfile(path, dest)
        except OSError as exc:
            messagebox.showerror("Vorlage nicht gespeichert", str(exc))
            return False
        self.cfg.setdefault("xs_templates", {})[label] = {"path": str(dest)}
        save_config(self.cfg)
        return True

    def set_profile_manually(self):
        label = self.device_choice.get()
        if label == AUTO_GERAET:
            messagebox.showinfo("Gerät wählen", "Bitte wähle zuerst ein Gerät (S1 oder M1 Ultra).")
            return
        ext = self.ask_template_file(label)
        if ext == ".xcs":
            snap = self.cfg["templates"][label]
            found = ", ".join(sorted((snap.get("blocks") or {}))) or "keine"
            messagebox.showinfo(
                "Vorlage gespeichert",
                f"Gespeichert für {label} (.xcs): {snap.get('extName') or '–'} "
                f"({(snap.get('device') or {}).get('id', '–')})\n"
                f"Erkannte Bearbeitungsarten: {found}",
            )
        elif ext == ".xs":
            arch = self.get_xs_template(label)
            profiles = _profiles_get(arch)[1] if arch else {}
            types = sorted({p.get("processingType") for p in profiles.values()
                            if isinstance(p, dict) and p.get("processingType")})
            messagebox.showinfo(
                "Vorlage gespeichert",
                f"Gespeichert für {label} (.xs): {len(profiles)} Profil(e)\n"
                f"Erkannte Bearbeitungsarten: {', '.join(types) or 'keine'}",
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
    @staticmethod
    def canvas_area(label, detected):
        """Standard-Arbeitsfläche (Breite, Höhe in mm) des Geräts."""
        if label in GERAETE:
            return GERAETE[label]["area"]
        for lab in detected:
            if lab in GERAETE:
                return GERAETE[lab]["area"]
        return AUTO_FLAECHE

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
        warnings, outputs, summaries, reports = [], [], [], []
        try:
            if label is None and use_material:
                warnings.append(
                    f"Das Material {MATERIAL_BASSWOOD} wurde nicht gesetzt, weil kein Gerät "
                    "(S1 / M1 Ultra) gewählt ist."
                )
            # .xcs (altes Format) und .xs (neues Format) werden getrennt zusammengeführt
            for ext in (".xcs", ".xs"):
                group = [f for f in files if f.suffix.lower() == ext]
                if not group:
                    continue
                if len(group) == 1 and label is None:
                    outputs.append(group[0])
                    continue
                if ext == ".xcs":
                    outcome = self.merge_group_xcs(group, label, use_material, warnings)
                else:
                    outcome = self.merge_group_xs(group, label, use_material, warnings)
                if outcome is None:
                    self.finish("Abgebrochen – keine Vorlage gewählt.")
                    return
                outputs.append(outcome["out"])
                summaries.append(outcome["summary"])
                if outcome.get("report"):
                    reports.append(str(outcome["report"]))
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
            extra = ("\n\nBericht: " + "\n".join(reports)) if reports else ""
            messagebox.showwarning("Hinweise", "\n\n".join(shown) + extra)
        self.open_outputs(app, outputs, 0, "  ".join(summaries))

    def merge_group_xcs(self, group, label, use_material, warnings):
        entries = []
        for f in group:
            try:
                entries.append((f, load_xcs(f)))
            except Exception as exc:  # defekte/ungewöhnliche Datei
                warnings.append(f"„{f.name}“ konnte nicht gelesen werden ({exc}).")
        if not entries:
            raise ValueError("Keine .xcs-Datei konnte gelesen werden.")

        profile = None
        if label:
            self.learn_from_entries(entries)
            profile = self.get_profile(label, use_material)
            if profile is None:
                warnings.append(
                    f"In den .xcs-Dateien wurde keine Geräteinformation für den {label} gefunden – "
                    "es gilt das Gerät der besten passenden Datei."
                )

        detected = [lab for lab in GERAETE if any(matches_device(proj, lab) for _p, proj in entries)]
        width, height = self.canvas_area(label, detected)
        result = merge_xcs(
            entries, STANDARD_ABSTAND, width,
            profile=profile, profile_label=label,
            use_material=use_material,
            apply_all=bool(self.apply_all.get()) and use_material and profile is not None,
            paginate=bool(self.paginate.get()), page_h=height,
        )
        warnings.extend(result["warnings"])
        root = self.source_root()
        out, report_path = write_merged(
            result["merged"], root.name if root else "Quelle", result["report"], result["warnings"]
        )
        summary = (
            f"{result['files']} .xcs-Datei(en) mit {result['displays']} Objekt(en) auf "
            f"{result['canvases']} Leinwand/Leinwänden zusammengeführt: {out}"
        )
        return {"out": out, "summary": summary, "report": report_path}

    def merge_group_xs(self, group, label, use_material, warnings):
        sources = []
        for f in group:
            try:
                sources.append((f, XsArchive.read(f)))
            except Exception as exc:  # kein gültiges ZIP o. Ä.
                warnings.append(f"„{f.name}“ konnte nicht gelesen werden ({exc}).")
        if not sources:
            raise ValueError("Keine .xs-Datei konnte gelesen werden.")

        template = self.get_xs_template(label) if (label and use_material) else None
        if self.apply_all.get() and use_material and template is None:
            warnings.append(
                "„Material-Voreinstellungen auf alle Objekte anwenden“ braucht eine Vorlage "
                "(Button „Vorlage (optional)…“) und wurde übersprungen."
            )

        detected = [lab for lab in GERAETE if any(xs_matches_device(arch, lab) for _p, arch in sources)]
        width, height = self.canvas_area(label, detected)
        result = merge_xs(
            sources, STANDARD_ABSTAND, width,
            template=template, use_material=use_material,
            apply_all=bool(self.apply_all.get()) and use_material,
            paginate=bool(self.paginate.get()), page_h=height,
            profile_label=label,
            fallback_template=builtin_xs_template(label) if (label and use_material) else None,
        )
        warnings.extend(result["warnings"])
        root = self.source_root()
        out, report_path = write_merged_xs(
            result["archive"], root.name if root else "Quelle", result["report"], result["warnings"]
        )
        summary = (
            f"{result['files']} .xs-Datei(en) mit {result['displays']} Objekt(en) auf "
            f"einer Leinwand zusammengeführt: {out}"
        )
        return {"out": out, "summary": summary, "report": report_path}

    def open_outputs(self, app, outputs, index, summary):
        if index >= len(outputs):
            self.finish(f"Fertig – {summary}" if summary else "Fertig.")
            return
        if not self.run_open(app, [outputs[index]]):
            self.finish("Öffnen fehlgeschlagen.")
            return
        if index + 1 < len(outputs):
            self.after(2000, lambda: self.open_outputs(app, outputs, index + 1, summary))
        else:
            self.finish(f"Fertig – {summary}" if summary else "Fertig.")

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