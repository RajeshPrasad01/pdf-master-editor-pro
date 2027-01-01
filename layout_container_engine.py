"""
Layout Container & Modern Table Engine (Phases A, B & C) for PDF Master Editor Pro.

- Phase A: Deterministic Stage 1.5 table detector for modern borderless-vertical zebra/ruled
  tables (segmented horizontal divider rules + touching shaded cell strips + header banners)
  plus Card-Grid Exclusion Guard so multi-column card layouts are never exported as fake tables.
- Phase B: Dynamic Table Row expansion when editing text inside any table cell (wraps strictly
  inside cell column, expands shaded fills & horizontal/vertical rules, preserves vertical
  alignment of sibling cells, shifts lower rows & elements below, repeats header on page overflow).
- Phase C: Dynamic Box/Card container detection, 9-slice parametric rounded-rectangle redraw,
  and 2-box / 3-box / N-box Symmetric Row Lock ('row' | 'grid' | 'single') with unified
  vector + text downstream cascading.
"""

from __future__ import annotations

import inspect
import math
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

import pymupdf


def _cluster_values(vals: List[float], tol: float = 2.5) -> List[float]:
    if not vals:
        return []
    sv = sorted(float(v) for v in vals)
    groups = [[sv[0]]]
    for v in sv[1:]:
        if abs(v - groups[-1][-1]) <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [sum(g) / len(g) for g in groups]


def _rgb_tuple(col: Any) -> Optional[Tuple[float, float, float]]:
    if col is None:
        return None
    try:
        if isinstance(col, (int, float)):
            c = max(0.0, min(1.0, float(col)))
            return (c, c, c)
        seq = list(col)
        if len(seq) == 1:
            c = max(0.0, min(1.0, float(seq[0])))
            return (c, c, c)
        if len(seq) >= 3:
            return (
                max(0.0, min(1.0, float(seq[0]))),
                max(0.0, min(1.0, float(seq[1]))),
                max(0.0, min(1.0, float(seq[2]))),
            )
    except Exception:
        return None
    return None


def _colors_close(c1: Optional[Tuple[float, float, float]], c2: Optional[Tuple[float, float, float]], tol: float = 0.04) -> bool:
    if c1 is None or c2 is None:
        return c1 is c2
    return abs(c1[0] - c2[0]) <= tol and abs(c1[1] - c2[1]) <= tol and abs(c1[2] - c2[2]) <= tol


def _detect_find_tables_use_layout() -> bool:
    try:
        import pymupdf.table as _pt
        return "use_layout" in inspect.signature(_pt.find_tables).parameters
    except Exception:
        return False


_PYMUPDF_FIND_TABLES_USE_LAYOUT = _detect_find_tables_use_layout()


def safe_find_tables(page: pymupdf.Page, **kwargs):
    """Run page.find_tables() with use_layout=False on PyMuPDF 2.3+."""
    if _PYMUPDF_FIND_TABLES_USE_LAYOUT:
        kwargs.setdefault("use_layout", False)
    return page.find_tables(**kwargs)


def _is_full_page_rect(r: pymupdf.Rect, page_rect: pymupdf.Rect) -> bool:
    pw = max(1.0, float(page_rect.width))
    ph = max(1.0, float(page_rect.height))
    return (r.width >= pw * 0.90 and r.height >= ph * 0.85)


def detect_page_background_rgb(page: pymupdf.Page, drawings: Optional[List[dict]] = None) -> Tuple[float, float, float]:
    """Return the dominant full-page background fill RGB in [0..1] (defaults to white)."""
    drws = drawings if drawings is not None else (page.get_drawings() or [])
    pr = page.rect
    bg = (1.0, 1.0, 1.0)
    for d in drws:
        r = d.get("rect")
        f = _rgb_tuple(d.get("fill"))
        if r and f is not None and _is_full_page_rect(pymupdf.Rect(r), pr):
            bg = f
    return bg


def _measure_corner_radius(drawing: dict, bbox: pymupdf.Rect) -> float:
    """Estimate rounded-rectangle corner radius from cubic Bezier ('c') items in a drawing."""
    items = drawing.get("items") or []
    radii = []
    for it in items:
        if it and it[0] == "c" and len(it) >= 5:
            p0, p3 = it[1], it[4]
            try:
                dx = abs(float(p3.x) - float(p0.x))
                dy = abs(float(p3.y) - float(p0.y))
                r_est = 0.5 * (dx + dy)
                if 1.0 <= r_est <= min(bbox.width, bbox.height) * 0.45:
                    radii.append(r_est)
            except Exception:
                pass
    if not radii:
        return 0.0
    radii.sort()
    return round(radii[len(radii) // 2], 2)


def _classify_ring_inset_side(it: tuple, bbox: pymupdf.Rect) -> Optional[str]:
    if not it or it[0] != "l" or len(it) < 3:
        return None
    x1, y1 = float(it[1].x), float(it[1].y)
    x2, y2 = float(it[2].x), float(it[2].y)
    if abs(x1 - x2) <= 0.6 and abs(y2 - y1) >= max(8.0, bbox.height * 0.25):
        if 0.35 <= (x1 - bbox.x0) <= 4.5:
            return "left"
        if 0.35 <= (bbox.x1 - x1) <= 4.5:
            return "right"
    if abs(y1 - y2) <= 0.6 and abs(x2 - x1) >= max(8.0, bbox.width * 0.25):
        if 0.35 <= (y1 - bbox.y0) <= 4.5:
            return "top"
        if 0.35 <= (bbox.y1 - y1) <= 4.5:
            return "bottom"
    return None


def _is_filled_outline_ring_path(drawing: dict, bbox: pymupdf.Rect) -> bool:
    """Distinguish a true filled outline-ring path from a single-loop solid rounded rectangle."""
    items = drawing.get("items") or []
    ops = "".join(it[0] for it in items)
    if "c" not in ops or drawing.get("color") is not None or len(ops) < 6:
        return False
    inset_sides = {side for it in items for side in (_classify_ring_inset_side(it, bbox),) if side}
    return len(inset_sides) >= 2


def _sample_card_interior_rgb(page: pymupdf.Page, cb: pymupdf.Rect) -> Optional[Tuple[float, float, float]]:
    """
    Render a lightweight low-DPI strip of the card interior (4pt inset inside border) to recover
    the true visual interior background RGB. Immune to clipped PDF border fills (e.g. Chrome/Skia
    Print-to-PDF drawing a 1px border by clipping a full-card-sized fill rect).
    """
    try:
        inset_r = pymupdf.Rect(cb.x0 + 5.0, cb.y0 + 5.0, cb.x1 - 5.0, cb.y1 - 5.0) & page.rect
        if inset_r.width < 12.0 or inset_r.height < 12.0:
            return None
        pix = page.get_pixmap(clip=inset_r, dpi=36, alpha=False)
        w, h = int(pix.width), int(pix.height)
        if w < 4 or h < 4:
            return None
        # Sample border-adjacent interior strips (top/bottom/left/right 2px
        buckets: Dict[Tuple[int, int, int], List[Tuple[int, int, int]]] = {}
        sx = max(1, w // 24)
        sy = max(1, h // 24)
        coords = []
        for x in range(0, w, sx):
            coords.append((x, 1))
            coords.append((x, max(0, h - 2)))
        for y in range(0, h, sy):
            coords.append((1, y))
            coords.append((max(0, w - 2), y))
        for cx, cy in coords:
            r, g, b = pix.pixel(cx, cy)[:3]
            key = (r >> 2, g >> 2, b >> 2)
            buckets.setdefault(key, []).append((r, g, b))
        if not buckets:
            return None
        best_grp = max(buckets.values(), key=len)
        mr = sum(p[0] for p in best_grp) / (len(best_grp) * 255.0)
        mg = sum(p[1] for p in best_grp) / (len(best_grp) * 255.0)
        mb = sum(p[2] for p in best_grp) / (len(best_grp) * 255.0)
        return (round(mr, 4), round(mg, 4), round(mb, 4))
    except Exception:
        return None


def _detect_outline_ring_thickness(drawing: dict, bbox: pymupdf.Rect) -> float:
    """Measure border thickness when a rounded outline is painted as a filled ring path (stroke=None)."""
    items = drawing.get("items") or []
    inner_xs = []
    inner_ys = []
    for it in items:
        if not it:
            continue
        pts = [p for p in it[1:] if hasattr(p, "x") and hasattr(p, "y")]
        for p in pts:
            dx0 = abs(float(p.x) - bbox.x0)
            dx1 = abs(bbox.x1 - float(p.x))
            dy0 = abs(float(p.y) - bbox.y0)
            dy1 = abs(bbox.y1 - float(p.y))
            for dval in (dx0, dx1):
                if 0.25 <= dval <= 4.5:
                    inner_xs.append(dval)
            for dval in (dy0, dy1):
                if 0.25 <= dval <= 4.5:
                    inner_ys.append(dval)
    vals = inner_xs + inner_ys
    if not vals:
        return 1.0
    vals.sort()
    return round(vals[min(len(vals) - 1, len(vals) // 4)], 2)


def _clean_cell_text(raw: str) -> str:
    if not raw:
        return ""
    lines = []
    for ln in str(raw).splitlines():
        cleaned = re.sub(r"[ \t]+", " ", ln).strip()
        if cleaned:
            lines.append(cleaned)
    return "\n".join(lines)


# PHASE A: STAGE 1.5 ZEBRA & SEGMENTED-RULE TABLE DETECTOR + CARD

def detect_ruled_zebra_tables(
    page: pymupdf.Page,
    drawings: Optional[List[dict]] = None,
    sanitize_fn: Optional[Callable[[str], str]] = None,
) -> List[Dict[str, Any]]:
    """
    Detect modern borderless-vertical tables built from:
      1) Segmented per-cell horizontal rules (h <= 2.5pt) sharing column X-splits, and/or
      2) Touching shaded zebra cell rectangles (gap <= 2pt) across >= 2 columns, plus
      3) Optional colored full-width header banner directly above the first body row, OR
      4) Full-width horizontal booktabs rules with cleanly aligned multi-column text.

    Returns unified table structs compatible with commercial_features.py export_to_xlsx()
    AND rich geometry metadata ('col_xs', 'row_ys', 'header_row_idx', 'shaded_rows',
    'rule_ys', 'rule_color', 'rule_width') used by Phase B dynamic row reflow.
    """
    drws = drawings if drawings is not None else (page.get_drawings() or [])
    pr = page.rect
    pw, ph = float(pr.width), float(pr.height)
    bg_rgb = detect_page_background_rgb(page, drws)

    # 1. Collect horizontal stroke segments & filled cell-candidate rectangles
    h_segs: List[Tuple[float, float, float, Optional[Tuple[float, float, float]], float]] = []
    fill_rects: List[Tuple[pymupdf.Rect, Tuple[float, float, float], dict]] = []

    for d in drws:
        r_raw = d.get("rect")
        if not r_raw:
            continue
        r = pymupdf.Rect(r_raw)
        if _is_full_page_rect(r, pr):
            continue
        scol = _rgb_tuple(d.get("color"))
        fcol = _rgb_tuple(d.get("fill"))
        sw = float(d.get("width") or 0.75)
        # Horizontal line stroke (or thin hairline filled bar)
        if r.height <= 2.5 and r.width >= 18.0 and (scol is not None or fcol is not None):
            # Ignore decorative thick top-of-page accent bars
            ymid = 0.5 * (r.y0 + r.y1)
            h_segs.append((ymid, float(r.x0), float(r.x1), scol or fcol, max(0.4, sw if scol else r.height)))
            continue
        # Filled cell / banner rect (ignore pure outline rings with 'c' curves)
        if fcol is not None and r.width >= 18.0 and 12.0 <= r.height <= 140.0:
            ops = "".join(it[0] for it in (d.get("items") or []))
            if "c" in ops and scol is None and len(ops) >= 6:
                # Rounded outline ring path (not a solid table cell fill)
                continue
            if not _colors_close(fcol, bg_rgb, tol=0.015):
                fill_rects.append((r, fcol, d))

    tables_found: List[Dict[str, Any]] = []
    used_y_spans: List[Tuple[float, float, float, float]] = []

    # Path 1: Segmented horizontal rules & touching zebra cell strips
    y_seg_groups: List[Tuple[float, List[Tuple[float, float, float, Any, float]]]] = []
    for seg in sorted(h_segs, key=lambda s: (s[0], s[1])):
        if y_seg_groups and abs(seg[0] - y_seg_groups[-1][0]) <= 2.2:
            y_seg_groups[-1][1].append(seg)
        else:
            y_seg_groups.append((seg[0], [seg]))

    # Group touching filled cell strips by (y0, y1)
    zebra_strips: List[Dict[str, Any]] = []
    for r, fcol, d in sorted(fill_rects, key=lambda x: (x[0].y0, x[0].x0)):
        placed = False
        for zs in zebra_strips:
            if abs(r.y0 - zs["y0"]) <= 2.2 and abs(r.y1 - zs["y1"]) <= 2.2:
                # Check if horizontally touching an existing cell in this strip
                if any(abs(r.x0 - c[0].x1) <= 2.5 or abs(c[0].x0 - r.x1) <= 2.5 for c in zs["cells"]):
                    zs["cells"].append((r, fcol))
                    zs["x0"] = min(zs["x0"], float(r.x0))
                    zs["x1"] = max(zs["x1"], float(r.x1))
                    placed = True
                    break
        if not placed:
            zebra_strips.append({
                "y0": float(r.y0),
                "y1": float(r.y1),
                "x0": float(r.x0),
                "x1": float(r.x1),
                "cells": [(r, fcol)],
            })

    multi_zebra = [z for z in zebra_strips if len(z["cells"]) >= 2]
    multi_seg_rows = []
    for y_avg, segs in y_seg_groups:
        # Keep only rows with >= 2 horizontally contiguous (touching) segments
        segs_s = sorted(segs, key=lambda s: s[1])
        chains: List[List[Any]] = []
        for sg in segs_s:
            if chains and abs(sg[1] - chains[-1][-1][2]) <= 3.0:
                chains[-1].append(sg)
            else:
                chains.append([sg])
        for ch in chains:
            if len(ch) >= 2:
                xs = [ch[0][1]] + [s[2] for s in ch]
                multi_seg_rows.append({
                    "y": sum(s[0] for s in ch) / len(ch),
                    "x0": ch[0][1],
                    "x1": ch[-1][2],
                    "xs": xs,
                    "color": ch[0][3],
                    "width": ch[0][4],
                })

    # Cluster compatible multi-column horizontal evidence into candidate
    regions: List[Dict[str, Any]] = []
    for item in (
        [{"kind": "zebra", "x0": z["x0"], "x1": z["x1"], "y0": z["y0"], "y1": z["y1"],
          "xs": _cluster_values([c[0].x0 for c in z["cells"]] + [c[0].x1 for c in z["cells"]], tol=2.5),
          "fill": z["cells"][0][1], "raw": z} for z in multi_zebra]
        + [{"kind": "rule", "x0": m["x0"], "x1": m["x1"], "y0": m["y"], "y1": m["y"],
            "xs": m["xs"], "color": m["color"], "width": m["width"], "raw": m} for m in multi_seg_rows]
    ):
        if len(item["xs"]) < 3:  # need at least 2 columns => 3 X-edges
            continue
        matched = None
        for reg in regions:
            if abs(item["x0"] - reg["x0"]) <= 5.0 and abs(item["x1"] - reg["x1"]) <= 5.0:
                # Check vertical proximity (< 120pt from current span) & column
                if item["y0"] <= reg["y1"] + 120.0 and item["y1"] >= reg["y0"] - 120.0:
                    if len(item["xs"]) == len(reg["xs"]) and all(abs(a - b) <= 6.0 for a, b in zip(item["xs"], reg["xs"])):
                        matched = reg
                        break
        if matched is None:
            regions.append({
                "x0": item["x0"],
                "x1": item["x1"],
                "y0": item["y0"],
                "y1": item["y1"],
                "xs": list(item["xs"]),
                "items": [item],
            })
        else:
            matched["y0"] = min(matched["y0"], item["y0"])
            matched["y1"] = max(matched["y1"], item["y1"])
            matched["items"].append(item)

    # Reconstruct each region into a complete structured table
    for reg in regions:
        col_xs = _cluster_values(
            [x for it in reg["items"] for x in it["xs"]],
            tol=3.0,
        )
        if len(col_xs) < 3:
            continue
        tx0, tx1 = col_xs[0], col_xs[-1]
        zebra_items = [it for it in reg["items"] if it["kind"] == "zebra"]
        rule_items = [it for it in reg["items"] if it["kind"] == "rule"]

        y_marks: List[float] = []
        shaded_spans: List[Tuple[float, float, Tuple[float, float, float]]] = []
        for zi in zebra_items:
            y_marks.extend([zi["y0"], zi["y1"]])
            shaded_spans.append((zi["y0"], zi["y1"], zi["fill"]))
        for ri in rule_items:
            y_marks.append(ri["y0"])

        # Also pull in any full-width horizontal strokes spanning [tx0, tx1]
        for ymid, sx0, sx1, scol, sw in h_segs:
            if abs(sx0 - tx0) <= 5.0 and abs(sx1 - tx1) <= 5.0:
                if reg["y0"] - 90.0 <= ymid <= reg["y1"] + 90.0:
                    y_marks.append(ymid)

        body_ys = _cluster_values(y_marks, tol=2.5)
        if len(body_ys) < 2:
            continue

        # Estimate typical body row height
        row_hs = [body_ys[i + 1] - body_ys[i] for i in range(len(body_ys) - 1) if 10.0 <= (body_ys[i + 1] - body_ys[i]) <= 120.0]
        med_row_h = sorted(row_hs)[len(row_hs) // 2] if row_hs else 30.0

        # Look for a full-width Header Banner directly above body_ys[0]
        header_rect = None
        header_fill = None
        best_gap = 1e9
        for r, fcol, _ in fill_rects:
            if abs(r.x0 - tx0) <= 5.0 and abs(r.x1 - tx1) <= 5.0 and 14.0 <= r.height <= 64.0:
                gap = body_ys[0] - float(r.y1)
                if -2.0 <= gap <= max(65.0, med_row_h * 1.75) and gap < best_gap:
                    best_gap = gap
                    header_rect = r
                    header_fill = fcol

        all_ys = list(body_ys)
        has_header = False
        if header_rect is not None:
            all_ys.extend([float(header_rect.y0), float(header_rect.y1)])
            has_header = True

        # Check for an unshaded trailing row directly below all_ys[-1]
        all_ys = _cluster_values(all_ys, tol=2.5)
        last_y = all_ys[-1]
        probe_bottom = min(ph - 20.0, last_y + med_row_h * 1.25)
        # Ensure we don't accidentally swallow a card/callout box directly
        for r, _, _ in fill_rects:
            if r.y0 >= last_y + 2.0 and r.y0 < probe_bottom and r.height >= 28.0:
                if abs(r.x0 - tx0) <= 10.0 and abs(r.x1 - tx1) <= 10.0:
                    probe_bottom = min(probe_bottom, float(r.y0) - 1.5)
        if probe_bottom > last_y + 10.0:
            tail_clip = pymupdf.Rect(tx0, last_y + 1.0, tx1, probe_bottom) & pr
            tail_words = page.get_text("words", clip=tail_clip) or []
            if tail_words:
                tail_str = " ".join(str(w[4]) for w in tail_words)
                is_footer_line = bool(re.search(r"(?:page\s*\d+\s*(?:of|/)\s*\d+|\u2022\s*page\s*\d+)", tail_str, re.I))
                # Reject if a single word straddles an internal column split
                straddles_col = any(
                    float(w[0]) < cx - 2.5 and float(w[2]) > cx + 2.5
                    for w in tail_words
                    for cx in col_xs[1:-1]
                )
                # Also verify each column's text has clean left alignment
                hit_cols = set()
                max_wy1 = last_y
                for w in tail_words:
                    wx_mid = 0.5 * (float(w[0]) + float(w[2]))
                    max_wy1 = max(max_wy1, float(w[3]))
                    for ci in range(len(col_xs) - 1):
                        if col_xs[ci] - 2.0 <= wx_mid <= col_xs[ci + 1] + 2.0:
                            hit_cols.add(ci)
                            break
                if (not is_footer_line) and (not straddles_col) and len(hit_cols) >= 2:
                    # Also require populated columns to match at least half the table's
                    if len(hit_cols) >= max(2, int((len(col_xs) - 1) * 0.6)):
                        tail_y1 = min(probe_bottom, max(max_wy1 + 6.0, last_y + med_row_h))
                        all_ys.append(tail_y1)
                        all_ys = _cluster_values(all_ys, tol=2.5)

        # Also check for an unshaded row between header_rect.y1 and first
        n_rows = len(all_ys) - 1
        n_cols = len(col_xs) - 1
        if n_rows < 2 or n_cols < 2:
            continue

        rows_txt: List[List[str]] = []
        cell_rects: List[List[pymupdf.Rect]] = []
        kept_row_ys: List[Tuple[float, float]] = []
        shaded_row_map: Dict[int, Tuple[float, float, float]] = {}

        for ri in range(n_rows):
            ry0, ry1 = all_ys[ri], all_ys[ri + 1]
            if (ry1 - ry0) < 9.0:
                continue
            r_vals = []
            r_rects = []
            for ci in range(n_cols):
                cr = pymupdf.Rect(col_xs[ci], ry0, col_xs[ci + 1], ry1)
                clip = pymupdf.Rect(cr.x0 - 0.5, cr.y0 - 0.5, cr.x1 + 0.5, cr.y1 + 0.5) & pr
                txt = _clean_cell_text(page.get_text("text", clip=clip) or "")
                if sanitize_fn is not None:
                    txt = sanitize_fn(txt)
                r_vals.append(txt)
                r_rects.append(cr)
            if any(v for v in r_vals):
                row_idx_out = len(rows_txt)
                rows_txt.append(r_vals)
                cell_rects.append(r_rects)
                kept_row_ys.append((ry0, ry1))
                # Record fill color if header or zebra shaded row
                if has_header and header_rect is not None and abs(ry0 - header_rect.y0) <= 3.0 and abs(ry1 - header_rect.y1) <= 3.0:
                    shaded_row_map[row_idx_out] = header_fill
                else:
                    for zy0, zy1, zfill in shaded_spans:
                        if abs(ry0 - zy0) <= 3.0 and abs(ry1 - zy1) <= 3.0:
                            shaded_row_map[row_idx_out] = zfill
                            break

        # Validate: >= 2 rows and >= 2 populated columns
        if len(rows_txt) < 2:
            continue
        pop_cols = {ci for r in rows_txt for ci, v in enumerate(r) if v}
        if len(pop_cols) < 2:
            continue

        tb_bbox = pymupdf.Rect(col_xs[0], kept_row_ys[0][0], col_xs[-1], kept_row_ys[-1][1])
        rule_color = rule_items[0]["color"] if rule_items else (0.85, 0.87, 0.90)
        rule_width = rule_items[0]["width"] if rule_items else 0.75
        tables_found.append({
            "bbox": tb_bbox,
            "rows": rows_txt,
            "cell_rects": cell_rects,
            "merges": [],
            "is_stream": False,
            "detector": "zebra_ruled_v2",
            "col_xs": list(col_xs),
            "row_ys": [kept_row_ys[0][0]] + [ry[1] for ry in kept_row_ys],
            "row_spans": list(kept_row_ys),
            "has_header": has_header,
            "header_fill": header_fill,
            "shaded_rows": shaded_row_map,
            "rule_color": rule_color,
            "rule_width": rule_width,
        })
        used_y_spans.append((tb_bbox.x0, tb_bbox.y0, tb_bbox.x1, tb_bbox.y1))

    # Path 2: Full-width booktabs horizontal rules + aligned columns
    if not tables_found:
        fw_rules = [s for s in h_segs if (s[2] - s[1]) >= pw * 0.42]
        fw_groups: List[Dict[str, Any]] = []
        for ymid, sx0, sx1, scol, sw in sorted(fw_rules, key=lambda s: s[0]):
            placed = False
            for g in fw_groups:
                if abs(sx0 - g["x0"]) <= 8.0 and abs(sx1 - g["x1"]) <= 8.0 and (ymid - g["ys"][-1]) <= 95.0:
                    if abs(ymid - g["ys"][-1]) > 4.0:
                        g["ys"].append(ymid)
                    placed = True
                    break
            if not placed:
                fw_groups.append({"x0": sx0, "x1": sx1, "ys": [ymid], "color": scol, "width": sw})

        for g in fw_groups:
            if len(g["ys"]) < 3:
                continue
            tx0, tx1 = g["x0"], g["x1"]
            row_ys = _cluster_values(g["ys"], tol=2.5)
            if len(row_ys) < 3:
                continue
            # Check if text inside [tx0..tx1, row_ys[0]..row_ys[-1]] forms >= 2
            occ_w = max(1, int(math.ceil(tx1 - tx0)))
            occ = [0] * occ_w
            row_words_all = []
            for ri in range(len(row_ys) - 1):
                clip = pymupdf.Rect(tx0, row_ys[ri], tx1, row_ys[ri + 1]) & pr
                ws = page.get_text("words", clip=clip) or []
                row_words_all.append(ws)
                for w in ws:
                    a = max(0, int(float(w[0]) - tx0))
                    b = min(occ_w, int(math.ceil(float(w[2]) - tx0)))
                    for k in range(a, b):
                        occ[k] += 1
            col_splits = [tx0]
            run_s = None
            for k in range(occ_w):
                if occ[k] == 0:
                    if run_s is None:
                        run_s = k
                else:
                    if run_s is not None and (k - run_s) >= 12:
                        if run_s > 6 and k < occ_w - 6:
                            col_splits.append(tx0 + 0.5 * (run_s + k))
                    run_s = None
            col_splits.append(tx1)
            n_cols = len(col_splits) - 1
            if n_cols < 2 or n_cols > 15:
                continue

            rows_txt = []
            cell_rects = []
            kept_row_ys = []
            for ri in range(len(row_ys) - 1):
                ry0, ry1 = row_ys[ri], row_ys[ri + 1]
                if (ry1 - ry0) < 9.0:
                    continue
                r_vals = []
                r_rects = []
                for ci in range(n_cols):
                    cr = pymupdf.Rect(col_splits[ci], ry0, col_splits[ci + 1], ry1)
                    clip = pymupdf.Rect(cr.x0 - 0.5, cr.y0 - 0.5, cr.x1 + 0.5, cr.y1 + 0.5) & pr
                    txt = _clean_cell_text(page.get_text("text", clip=clip) or "")
                    if sanitize_fn is not None:
                        txt = sanitize_fn(txt)
                    r_vals.append(txt)
                    r_rects.append(cr)
                if any(v for v in r_vals):
                    rows_txt.append(r_vals)
                    cell_rects.append(r_rects)
                    kept_row_ys.append((ry0, ry1))

            if len(rows_txt) >= 3:
                pop_cols = {ci for r in rows_txt for ci, v in enumerate(r) if v}
                if len(pop_cols) >= 2:
                    tb_bbox = pymupdf.Rect(tx0, kept_row_ys[0][0], tx1, kept_row_ys[-1][1])
                    tables_found.append({
                        "bbox": tb_bbox,
                        "rows": rows_txt,
                        "cell_rects": cell_rects,
                        "merges": [],
                        "is_stream": False,
                        "detector": "booktabs_ruled_v2",
                        "col_xs": list(col_splits),
                        "row_ys": [kept_row_ys[0][0]] + [ry[1] for ry in kept_row_ys],
                        "row_spans": list(kept_row_ys),
                        "has_header": True,
                        "header_fill": None,
                        "shaded_rows": {},
                        "rule_color": g["color"],
                        "rule_width": g["width"],
                    })

    tables_found.sort(key=lambda t: float(t["bbox"].y0))
    return tables_found


# PHASE C (DETECTION): BOX / CARD CONTAINERS & 2/3-BOX SYMMETRIC

def detect_card_containers(
    page: pymupdf.Page,
    drawings: Optional[List[dict]] = None,
    exclude_table_bboxes: Optional[List[pymupdf.Rect]] = None,
) -> Dict[str, Any]:
    """
    Detect standalone rounded/rectangular card/box containers on a page, clustering:
      - Coincident vector layers (fill rect + rounded outline path + optional left accent stripe)
      - Horizontal sibling rows ('rows': 2-up, 3-up, N-up side-by-side boxes with equal height)
      - Multi-row card grids ('grids': e.g. 2x2 or 2x3 uniform card decks)
    Excludes full-page background rects, thin divider rules, and cells belonging to detected tables.
    """
    drws = drawings if drawings is not None else (page.get_drawings() or [])
    pr = page.rect
    pw, ph = float(pr.width), float(pr.height)
    bg_rgb = detect_page_background_rgb(page, drws)
    tbl_boxes = [pymupdf.Rect(tb) for tb in (exclude_table_bboxes or [])]

    # Collect raw box-like drawings
    raw_layers = []
    for idx, d in enumerate(drws):
        r_raw = d.get("rect")
        if not r_raw:
            continue
        r = pymupdf.Rect(r_raw)
        if _is_full_page_rect(r, pr):
            continue
        if r.width < 45.0 or r.height < 28.0:
            continue
        if r.width > pw * 0.96 and r.height > ph * 0.85:
            continue
        # Skip if strictly inside or identical to a detected table
        inside_tbl = False
        for tb in tbl_boxes:
            inter = r & tb
            if not inter.is_empty and (inter.get_area() / max(1.0, r.get_area())) >= 0.70:
                inside_tbl = True
                break
        if inside_tbl:
            continue

        fcol = _rgb_tuple(d.get("fill"))
        scol = _rgb_tuple(d.get("color"))
        if fcol is None and scol is None:
            continue
        f_op = d.get("fill_opacity")
        s_op = d.get("stroke_opacity")
        fill_opacity = 1.0 if f_op is None else max(0.05, min(1.0, float(f_op)))
        stroke_opacity = 1.0 if s_op is None else max(0.05, min(1.0, float(s_op)))
        ops = "".join(it[0] for it in (d.get("items") or []))
        is_rounded_ring = _is_filled_outline_ring_path(d, r)
        raw_layers.append({
            "idx": idx,
            "rect": r,
            "fill": fcol,
            "stroke": scol,
            "fill_opacity": fill_opacity,
            "stroke_opacity": stroke_opacity,
            "width": float(d.get("width") or 0.75),
            "ops": ops,
            "is_rounded_ring": is_rounded_ring,
            "radius": _measure_corner_radius(d, r) if "c" in ops else 0.0,
            "ring_thickness": _detect_outline_ring_thickness(d, r) if is_rounded_ring else 0.0,
            "drawing": d,
        })

    # Group coincident layers into unified BoxContainer dicts
    containers: List[Dict[str, Any]] = []
    for lay in raw_layers:
        r = lay["rect"]
        merged = None
        for c in containers:
            cr = c["bbox"]
            if (
                abs(r.x0 - cr.x0) <= 3.5
                and abs(r.y0 - cr.y0) <= 3.5
                and abs(r.x1 - cr.x1) <= 3.5
                and abs(r.y1 - cr.y1) <= 3.5
            ):
                merged = c
                break
        if merged is None:
            c_obj = {
                "id": len(containers),
                "bbox": pymupdf.Rect(r),
                "fill_color": None if lay["is_rounded_ring"] else lay["fill"],
                "fill_opacity": 1.0 if lay["is_rounded_ring"] else lay["fill_opacity"],
                "stroke_color": lay["fill"] if lay["is_rounded_ring"] else lay["stroke"],
                "stroke_opacity": lay["fill_opacity"] if lay["is_rounded_ring"] else lay["stroke_opacity"],
                "stroke_width": lay["ring_thickness"] if lay["is_rounded_ring"] else (lay["width"] if lay["stroke"] else 0.0),
                "corner_radius": lay["radius"],
                "accent_left": None,
                "layers": [lay],
            }
            containers.append(c_obj)
        else:
            merged["layers"].append(lay)
            if lay["is_rounded_ring"]:
                pts_x = [float(p.x) for it in (lay["drawing"].get("items") or []) for p in it[1:] if hasattr(p, "x")]
                far_right_pts = [px for px in pts_x if abs(px - merged["bbox"].x1) <= 4.0]
                if not far_right_pts and pts_x:
                    bar_w = max(2.0, min(8.0, max(pts_x) - min(pts_x)))
                    merged["accent_left"] = {"width": round(bar_w, 2), "color": lay["fill"]}
                else:
                    merged["stroke_color"] = lay["fill"]
                    merged["stroke_opacity"] = lay["fill_opacity"]
                    merged["stroke_width"] = max(0.75, lay["ring_thickness"])
                if lay["radius"] > merged["corner_radius"]:
                    merged["corner_radius"] = lay["radius"]
            else:
                if lay["fill"] is not None and not _colors_close(lay["fill"], bg_rgb, tol=0.015):
                    merged["fill_color"] = lay["fill"]
                    merged["fill_opacity"] = lay["fill_opacity"]
                if lay["stroke"] is not None:
                    merged["stroke_color"] = lay["stroke"]
                    merged["stroke_opacity"] = lay["stroke_opacity"]
                    merged["stroke_width"] = max(merged["stroke_width"], lay["width"])
                if lay["radius"] > merged["corner_radius"]:
                    merged["corner_radius"] = lay["radius"]

    # Also detect separate thin vertical left-edge accent rectangles
    for d in drws:
        r_raw = d.get("rect")
        fcol = _rgb_tuple(d.get("fill"))
        if not r_raw or fcol is None:
            continue
        r = pymupdf.Rect(r_raw)
        if 1.5 <= r.width <= 10.0 and r.height >= 24.0:
            for c in containers:
                cb = c["bbox"]
                if abs(r.x0 - cb.x0) <= 3.5 and abs(r.y0 - cb.y0) <= 4.0 and abs(r.y1 - cb.y1) <= 4.0:
                    c["accent_left"] = {"width": round(float(r.width), 2), "color": fcol}

    # Filter out boxes that touch horizontally with 0 gap
    valid_cards: List[Dict[str, Any]] = []
    for c in containers:
        cb = c["bbox"]
        # Reconcile clipped-border PDF layers (e.g
        if len(c["layers"]) >= 2:
            sampled_interior = _sample_card_interior_rgb(page, cb)
            if sampled_interior is not None:
                cur_fill = c.get("fill_color")
                if cur_fill is not None and not _colors_close(cur_fill, sampled_interior, tol=0.05):
                    # The mismatched outer layer fill is actually the clipped border color
                    if c.get("stroke_color") is None or _colors_close(c.get("stroke_color"), sampled_interior, tol=0.05):
                        c["stroke_color"] = cur_fill
                        c["stroke_opacity"] = c.get("fill_opacity", 1.0)
                        c["stroke_width"] = max(0.75, float(c.get("stroke_width") or 0.85))
                    c["fill_color"] = sampled_interior
                    c["fill_opacity"] = 1.0
        has_visual_box = (
            (c["fill_color"] is not None and not _colors_close(c["fill_color"], bg_rgb, tol=0.012))
            or (c["stroke_color"] is not None)
        )
        if not has_visual_box:
            continue
        # Ensure it actually contains text
        clip = cb & pr
        txt_inside = (page.get_text("text", clip=clip) or "").strip()
        if not txt_inside:
            continue
        # Measure inner text padding
        words = page.get_text("words", clip=clip) or []
        if words:
            min_wx0 = min(float(w[0]) for w in words)
            min_wy0 = min(float(w[1]) for w in words)
            max_wx1 = max(float(w[2]) for w in words)
            max_wy1 = max(float(w[3]) for w in words)
            pad_l = max(6.0, min(24.0, min_wx0 - float(cb.x0)))
            pad_t = max(6.0, min(18.0, min_wy0 - float(cb.y0)))
            pad_r = max(8.0, min(24.0, float(cb.x1) - max_wx1)) if (float(cb.x1) - max_wx1) >= 4.0 else pad_l
            raw_pad_b = (float(cb.y1) - max_wy1) if (float(cb.y1) - max_wy1) >= 4.0 else pad_t
            pad_b = max(7.0, min(pad_t + 2.0, min(14.0, raw_pad_b)))
        else:
            pad_l = pad_r = pad_t = pad_b = 12.0
        c["padding"] = {"left": round(pad_l, 1), "top": round(pad_t, 1), "right": round(pad_r, 1), "bottom": round(pad_b, 1)}
        # Default subtle rounded radius if ring existed without measurable curve
        if abs(float(c["corner_radius"])) <= 1e-6 and any("c" in l["ops"] for l in c["layers"]):
            c["corner_radius"] = 6.0
        valid_cards.append(c)

    # Reject zero-gap touching horizontal strips
    non_touching = []
    for c in valid_cards:
        cb = c["bbox"]
        touches_neighbor = False
        for o in valid_cards:
            if o is c:
                continue
            ob = o["bbox"]
            if abs(cb.y0 - ob.y0) <= 2.5 and abs(cb.y1 - ob.y1) <= 2.5:
                gap = max(cb.x0 - ob.x1, ob.x0 - cb.x1)
                if -1.5 <= gap <= 2.0:
                    touches_neighbor = True
                    break
        if not touches_neighbor:
            non_touching.append(c)

    non_touching.sort(key=lambda c: (round(float(c["bbox"].y0), 1), round(float(c["bbox"].x0), 1)))
    for i, c in enumerate(non_touching):
        c["id"] = i

    # Group into horizontal sibling rows (2-up, 3-up, N-up symmetric boxes)
    rows: List[List[Dict[str, Any]]] = []
    for c in non_touching:
        cb = c["bbox"]
        placed = False
        for row in rows:
            rb = row[0]["bbox"]
            if abs(cb.y0 - rb.y0) <= 4.5 and abs(cb.y1 - rb.y1) <= 4.5:
                # Confirm non-overlapping in X
                if all(cb.x0 >= x["bbox"].x1 + 3.0 or cb.x1 <= x["bbox"].x0 - 3.0 for x in row):
                    row.append(c)
                    placed = True
                    break
        if not placed:
            rows.append([c])

    for r_idx, row in enumerate(rows):
        row.sort(key=lambda c: float(c["bbox"].x0))
        for col_i, c in enumerate(row):
            c["row_id"] = r_idx
            c["row_size"] = len(row)
            c["row_col_index"] = col_i

    # Group consecutive rows with matching column count (>=2) and column
    grids: List[List[int]] = []
    for r_idx, row in enumerate(rows):
        if len(row) < 2:
            continue
        placed = False
        for g in grids:
            prev_row = rows[g[-1]]
            if len(prev_row) == len(row):
                v_gap = float(row[0]["bbox"].y0) - float(prev_row[0]["bbox"].y1)
                x_match = all(
                    abs(float(a["bbox"].x0) - float(b["bbox"].x0)) <= 6.0
                    and abs(float(a["bbox"].x1) - float(b["bbox"].x1)) <= 6.0
                    for a, b in zip(prev_row, row)
                )
                if 2.0 <= v_gap <= 30.0 and x_match:
                    g.append(r_idx)
                    placed = True
                    break
        if not placed:
            grids.append([r_idx])

    grid_map: Dict[int, int] = {}
    for g_id, r_ids in enumerate(grids):
        if len(r_ids) >= 2:
            for rid in r_ids:
                grid_map[rid] = g_id
                for c in rows[rid]:
                    c["grid_id"] = g_id
                    c["grid_rows"] = len(r_ids)
                    c["grid_cols"] = len(rows[rid])

    return {
        "cards": non_touching,
        "rows": rows,
        "grids": [r_ids for r_ids in grids if len(r_ids) >= 2],
        "page_bg_rgb": bg_rgb,
    }


def is_candidate_inside_card_grid(cand_bbox: pymupdf.Rect, card_info: Dict[str, Any]) -> bool:
    """
    Card-Grid Exclusion Guard for Phase A:
    Returns True when a borderless-stream table candidate overlaps >= 2 side-by-side card boxes
    (e.g. Page 3 color swatches, Page 5 pricing cards, Page 7 KPI cards) so they are NOT exported
    as fake Excel tables.
    """
    if not card_info or not cand_bbox:
        return False
    cb = pymupdf.Rect(cand_bbox)
    hit_multi_cards = 0
    for row in (card_info.get("rows") or []):
        if len(row) < 2:
            continue
        row_hits = 0
        for c in row:
            inter = cb & c["bbox"]
            if not inter.is_empty and inter.get_area() >= 150.0:
                row_hits += 1
        if row_hits >= 2:
            hit_multi_cards += row_hits
    if hit_multi_cards >= 2:
        return True
    # Also reject if the candidate sits completely inside a single card box
    for c in (card_info.get("cards") or []):
        inter = cb & c["bbox"]
        if not inter.is_empty and (inter.get_area() / max(1.0, cb.get_area())) >= 0.85:
            return True
    return False


# CONTAINER INSPECTOR FOR EDIT TEXT FRONTEND + BACKEND HOOK

def inspect_edit_container(
    page: pymupdf.Page,
    bbox: Tuple[float, float, float, float],
    drawings: Optional[List[dict]] = None,
) -> Dict[str, Any]:
    """
    Given a clicked text bbox on a page, determine whether it lives inside:
      - 'table_row': a detected table cell (Stage 1.5 zebra/ruled OR native lattice)
      - 'box': a card/box container (standalone, 2/3-box symmetric row, or multi-row grid)
      - 'none': normal free-flowing page text
    """
    drws = drawings if drawings is not None else (page.get_drawings() or [])
    r_click = pymupdf.Rect(bbox)
    cx = 0.5 * (float(r_click.x0) + float(r_click.x1))
    cy = 0.5 * (float(r_click.y0) + float(r_click.y1))

    # 1. Check Stage 1.5 zebra/ruled tables first
    tables = detect_ruled_zebra_tables(page, drws)
    for ti, tbl in enumerate(tables):
        if tbl["bbox"].contains(pymupdf.Point(cx, cy)) or not (tbl["bbox"] & r_click).is_empty:
            for ri, row_rects in enumerate(tbl["cell_rects"]):
                for ci, cr in enumerate(row_rects):
                    if cr.contains(pymupdf.Point(cx, cy)):
                        return {
                            "type": "table_row",
                            "tableIndex": ti,
                            "rowIndex": ri,
                            "colIndex": ci,
                            "rowCount": len(tbl["rows"]),
                            "colCount": len(tbl["col_xs"]) - 1,
                            "cellBbox": [round(cr.x0, 2), round(cr.y0, 2), round(cr.x1, 2), round(cr.y1, 2)],
                            "tableBbox": [round(tbl["bbox"].x0, 2), round(tbl["bbox"].y0, 2), round(tbl["bbox"].x1, 2), round(tbl["bbox"].y1, 2)],
                            "wrapLeft": round(cr.x0 + 6.0, 2),
                            "wrapRight": round(cr.x1 - 6.0, 2),
                            "label": f"Table Row {ri + 1} / Col {ci + 1}",
                            "_table": tbl,
                        }

    # 2. Check card / box containers
    tbl_bboxes = [t["bbox"] for t in tables]
    card_info = detect_card_containers(page, drws, exclude_table_bboxes=tbl_bboxes)
    enclosing = []
    for c in card_info["cards"]:
        cb = c["bbox"]
        if cb.x0 - 2.0 <= cx <= cb.x1 + 2.0 and cb.y0 - 2.0 <= cy <= cb.y1 + 2.0:
            enclosing.append(c)
    if enclosing:
        enclosing.sort(key=lambda c: float(c["bbox"].get_area()))
        card = enclosing[0]
        cb = card["bbox"]
        pad = card["padding"]
        row_sz = int(card.get("row_size", 1))
        grid_id = card.get("grid_id")
        siblings = card_info["rows"][card["row_id"]]
        if grid_id is not None:
            lbl = f"Box {card['row_col_index'] + 1}/{row_sz} ({card['grid_rows']}×{card['grid_cols']} Grid)"
        elif row_sz >= 2:
            lbl = f"Box {card['row_col_index'] + 1} of {row_sz} (Side-by-Side Row)"
        else:
            lbl = "Text Box / Card"
        return {
            "type": "box",
            "boxId": card["id"],
            "rowId": card["row_id"],
            "rowSize": row_sz,
            "hasGrid": grid_id is not None,
            "gridId": grid_id,
            "boxBbox": [round(cb.x0, 2), round(cb.y0, 2), round(cb.x1, 2), round(cb.y1, 2)],
            "siblingBboxes": [
                [round(s["bbox"].x0, 2), round(s["bbox"].y0, 2), round(s["bbox"].x1, 2), round(s["bbox"].y1, 2)]
                for s in siblings
            ],
            "wrapLeft": round(cb.x0 + pad["left"], 2),
            "wrapRight": round(cb.x1 - pad["right"], 2),
            "padding": pad,
            "cornerRadius": card["corner_radius"],
            "label": lbl,
            "_card": card,
            "_card_info": card_info,
        }

    return {"type": "none"}


def extract_page_containers_summary(
    page: pymupdf.Page,
    drawings: Optional[List[dict]] = None,
) -> Dict[str, Any]:
    """
    Lightweight JSON-serializable summary of detected tables and card/box containers on a page,
    returned alongside /api/extract-page-text so the inline Edit Text UI immediately knows
    box/cell wrap boundaries and 2/3-box sibling symmetry options with zero extra HTTP round-trip.
    """
    drws = drawings if drawings is not None else (page.get_drawings() or [])
    tables = detect_ruled_zebra_tables(page, drws)
    tbl_bboxes = [t["bbox"] for t in tables]
    card_info = detect_card_containers(page, drws, exclude_table_bboxes=tbl_bboxes)

    tbl_out = []
    for ti, t in enumerate(tables):
        tb = t["bbox"]
        tbl_out.append({
            "tableIndex": ti,
            "bbox": [round(float(tb.x0), 2), round(float(tb.y0), 2), round(float(tb.x1), 2), round(float(tb.y1), 2)],
            "colXs": [round(float(x), 2) for x in t["col_xs"]],
            "rowSpans": [[round(float(a), 2), round(float(b), 2)] for a, b in t["row_spans"]],
            "rowCount": len(t["row_spans"]),
            "colCount": len(t["col_xs"]) - 1,
        })

    box_out = []
    for c in card_info["cards"]:
        cb = c["bbox"]
        pad = c["padding"]
        row_sz = int(c.get("row_size", 1))
        has_grid = c.get("grid_id") is not None
        box_out.append({
            "boxId": c["id"],
            "bbox": [round(float(cb.x0), 2), round(float(cb.y0), 2), round(float(cb.x1), 2), round(float(cb.y1), 2)],
            "wrapLeft": round(float(cb.x0) + float(pad["left"]), 2),
            "wrapRight": round(float(cb.x1) - float(pad["right"]), 2),
            "rowId": c["row_id"],
            "rowSize": row_sz,
            "rowColIndex": c["row_col_index"],
            "hasGrid": has_grid,
            "gridRows": int(c.get("grid_rows", 1)) if has_grid else 1,
            "gridCols": int(c.get("grid_cols", row_sz)),
        })

    return {"tables": tbl_out, "boxes": box_out}


# PARAMETRIC 9-SLICE ROUNDED RECTANGLE VECTOR PAINTER

def draw_rounded_card(
    page: pymupdf.Page,
    rect: pymupdf.Rect,
    radius: float = 0.0,
    fill_color: Optional[Tuple[float, float, float]] = None,
    stroke_color: Optional[Tuple[float, float, float]] = None,
    stroke_width: float = 1.0,
    accent_left: Optional[Dict[str, Any]] = None,
    fill_opacity: float = 1.0,
    stroke_opacity: float = 1.0,
) -> None:
    """
    Draw a crisp 9-slice parametric rounded-rectangle card (exact constant corner radius
    regardless of card height), preserving fill/stroke opacities and optional left accent stripe.
    """
    r = pymupdf.Rect(rect)
    if r.width < 4.0 or r.height < 4.0:
        return
    rad = max(0.0, min(float(radius or 0.0), min(r.width, r.height) * 0.45))
    shape = page.new_shape()
    if rad >= 0.8:
        min_dim = max(1.0, min(float(r.width), float(r.height)))
        rad_ratio = min(0.5, rad / min_dim)
        shape.draw_rect(r, radius=rad_ratio)
    else:
        shape.draw_rect(r)
    shape.finish(
        color=stroke_color if (stroke_color is not None and stroke_width > 0.0) else None,
        fill=fill_color,
        fill_opacity=max(0.05, min(1.0, float(fill_opacity if fill_opacity is not None else 1.0))),
        stroke_opacity=max(0.05, min(1.0, float(stroke_opacity if stroke_opacity is not None else 1.0))),
        width=max(0.5, float(stroke_width or 1.0)) if stroke_color is not None else 0.0,
    )
    if accent_left and accent_left.get("color"):
        aw = max(2.0, min(8.0, float(accent_left.get("width") or 3.5)))
        acol = accent_left["color"]
        ar = pymupdf.Rect(r.x0, r.y0 + min(rad * 0.45, 3.0), r.x0 + aw, r.y1 - min(rad * 0.45, 3.0))
        if ar.height > 2.0:
            shape.draw_rect(ar, radius=0.45)
            shape.finish(color=None, fill=acol)
    shape.commit(overlay=True)


# UNIFIED VECTOR + TEXT DOWNSTREAM CASCADE HELPER

def _find_footer_safe_bottom(
    page: pymupdf.Page,
    min_y_below: float,
    delta_y: float = 0.0,
    fallback_margin: float = 24.0,
) -> float:
    """
    Determine safe bottom cascade boundary. If a running footer sits well above the bottom edge
    and still fits inside the page after +delta_y, allow it to cascade cleanly with body content;
    otherwise lock right above the footer so body content triggers overflow instead of overlapping it.
    """
    ph = float(page.rect.height)
    safe = ph - max(20.0, fallback_margin)
    try:
        for blk in (page.get_text("dict") or {}).get("blocks", []):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", []):
                lb = ln.get("bbox")
                if not lb:
                    continue
                y0, y1 = float(lb[1]), float(lb[3])
                if y0 > max(min_y_below + 4.0, ph * 0.84):
                    txt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
                    if re.search(r"(page\s*\d+|/\s*\d+|\bof\s+\d+)", txt, re.I):
                        if (y1 + delta_y) > (ph - 18.0):
                            safe = min(safe, y0 - 8.0)
    except Exception:
        pass
    return safe


def _cascade_region_down(
    page: pymupdf.Page,
    snap_doc: pymupdf.Document,
    page_idx: int,
    start_y: float,
    delta_y: float,
    clip_x0: float,
    clip_x1: float,
    max_y_limit: float,
    stamp_band_fn: Callable[..., Any],
) -> Tuple[bool, float]:
    """
    Shift all text + enclosed vector drawings inside [clip_x0..clip_x1, start_y..max_y_limit]
    down by +delta_y using 1:1 snap_doc stamping while preserving full-page backgrounds.
    Returns (moved_anything, lowest_moved_y1).
    """
    if delta_y <= 0.5 or start_y >= max_y_limit - 2.0:
        return (False, start_y)

    # Measure actual occupied span in [start_y .. max_y_limit] across text + non-full-page drawings
    pr = page.rect
    occ_y0 = None
    occ_y1 = None
    for blk in (page.get_text("dict") or {}).get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            lb = ln.get("bbox")
            if not lb:
                continue
            if float(lb[1]) >= start_y - 1.5 and float(lb[3]) <= max_y_limit + 2.0:
                if float(lb[0]) < clip_x1 - 2.0 and float(lb[2]) > clip_x0 + 2.0:
                    occ_y0 = float(lb[1]) if occ_y0 is None else min(occ_y0, float(lb[1]))
                    occ_y1 = float(lb[3]) if occ_y1 is None else max(occ_y1, float(lb[3]))

    for d in (page.get_drawings() or []):
        r_raw = d.get("rect")
        if not r_raw:
            continue
        r = pymupdf.Rect(r_raw)
        if _is_full_page_rect(r, pr):
            continue
        if r.y0 >= start_y - 1.5 and r.y1 <= max_y_limit + 2.0:
            if r.x0 < clip_x1 - 2.0 and r.x1 > clip_x0 + 2.0:
                occ_y0 = float(r.y0) if occ_y0 is None else min(occ_y0, float(r.y0))
                occ_y1 = float(r.y1) if occ_y1 is None else max(occ_y1, float(r.y1))

    if occ_y0 is None or occ_y1 is None or (occ_y1 - occ_y0) < 1.0:
        return (False, start_y)

    # Ensure erase_r strictly covers the top of drawings starting right
    erase_y0 = max(0.0, min(start_y, occ_y0) - 0.8)
    erase_y1 = min(float(pr.height) - 2.0, occ_y1 + 1.5)
    src_y0 = max(0.0, min(start_y, occ_y0) - 0.2)
    src_y1 = min(max_y_limit, occ_y1 + 1.5)
    dst_y0 = src_y0 + delta_y

    # Erase original moving region
    erase_r = pymupdf.Rect(clip_x0, erase_y0, clip_x1, erase_y1)
    page.add_redact_annot(erase_r, fill=None)
    page.apply_redactions(
        images=pymupdf.PDF_REDACT_IMAGE_NONE,
        graphics=getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", 2),
    )

    # Re-stamp cleanly at +delta_y (clamped to page height)
    if dst_y0 < float(pr.height) - 6.0:
        stamp_y1 = min(src_y1, src_y0 + max(2.0, float(pr.height) - 6.0 - dst_y0))
        stamp_band_fn(
            page,
            snap_doc,
            page_idx,
            src_y0,
            stamp_y1,
            dst_y0,
            clip_x0=clip_x0,
            clip_x1=clip_x1,
            dst_x0=clip_x0,
        )
        # Mask any 1px sub-pixel anti-aliasing seam on dark/tinted pages
        bg_rgb = detect_page_background_rgb(snap_doc[page_idx])
        if (0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]) < 0.92:
            seam_sh = page.new_shape()
            dst_y1_act = dst_y0 + (stamp_y1 - src_y0)
            seam_sh.draw_rect(pymupdf.Rect(clip_x0, max(0.0, dst_y0 - 0.6), clip_x1, dst_y0 + 0.6))
            seam_sh.finish(color=None, fill=bg_rgb)
            if dst_y1_act < float(pr.height) - 1.0:
                seam_sh.draw_rect(pymupdf.Rect(clip_x0, dst_y1_act - 0.6, clip_x1, min(float(pr.height), dst_y1_act + 0.6)))
                seam_sh.finish(color=None, fill=bg_rgb)
            seam_sh.commit(overlay=True)
    return (True, src_y1 + delta_y)


# PHASE B: DYNAMIC TABLE ROW EXPANSION

def expand_table_row_for_edit(
    doc: pymupdf.Document,
    page_idx: int,
    table_ctx: Dict[str, Any],
    orig_bbox: Tuple[float, float, float, float],
    planned_draws: List[tuple],
    stamp_band_fn: Callable[..., Any],
    create_cont_page_fn: Optional[Callable[..., Any]] = None,
    reflow_stats_out: Optional[dict] = None,
) -> Dict[str, Any]:
    """
    Dynamically grow the edited table row when wrapped text exceeds the row's bottom edge:
      - Expands shaded row fill rects & shifts bottom per-cell horizontal rules down by +delta_y.
      - Keeps sibling columns in the edited row intact (preserving vertical-center or top align).
      - Shifts all lower table rows AND non-table boxes/text below the table down by +delta_y.
      - Handles page-bottom overflow cleanly by moving overflowing complete rows to Page N+1
        with an automatically repeated table Header Row.
    """
    page = doc[page_idx]
    tbl = table_ctx["_table"]
    ri = int(table_ctx["rowIndex"])
    ci = int(table_ctx["colIndex"])
    col_xs = tbl["col_xs"]
    row_spans = tbl["row_spans"]
    ry0, ry1 = row_spans[ri]
    cx0, cx1 = col_xs[ci], col_xs[ci + 1]
    tx0, tx1 = float(tbl["bbox"].x0), float(tbl["bbox"].x1)

    if not planned_draws:
        return {"expanded": False, "deltaY": 0.0}

    new_bottom_y = max(float(it[1]) + float(it[4]) * 0.30 for it in planned_draws)
    pad_bottom = 6.0
    needed_y1 = new_bottom_y + pad_bottom
    delta_y = needed_y1 - ry1
    if delta_y <= 1.2:
        return {"expanded": False, "deltaY": 0.0}

    pr = page.rect
    pw, ph = float(pr.width), float(pr.height)
    safe_bottom = _find_footer_safe_bottom(page, float(tbl["bbox"].y1), delta_y=delta_y, fallback_margin=22.0)

    # Snapshot unmodified page BEFORE vector/text mutation
    snap_bytes = doc.tobytes(garbage=0)
    snap_doc = pymupdf.open(stream=snap_bytes, filetype="pdf")
    try:
        # Check if lower table rows overflow page footer
        table_bottom = float(tbl["bbox"].y1)
        split_row_idx = None
        if (table_bottom + delta_y) > safe_bottom and (ri + 1) < len(row_spans):
            for k in range(ri + 1, len(row_spans)):
                if (row_spans[k][1] + delta_y) > safe_bottom:
                    split_row_idx = k
                    break

        if split_row_idx is not None and create_cont_page_fn is not None:
            # Move overflowing rows [split_row_idx .
            next_idx = page_idx + 1
            if next_idx >= len(doc):
                create_cont_page_fn(doc, page_idx, stats=reflow_stats_out)
                if reflow_stats_out is not None:
                    reflow_stats_out["overflowPagesAdded"] = int(reflow_stats_out.get("overflowPagesAdded", 0) or 0) + 1
            next_pg = doc[next_idx]
            ov_y0 = row_spans[split_row_idx][0] - 0.5
            ov_y1 = min(safe_bottom + 4.0, ph - 28.0)
            dest_top = 56.0
            # Repeat Header Row (row 0) at top of continuation page
            if tbl.get("has_header") and len(row_spans) > 0:
                h_y0, h_y1 = row_spans[0]
                stamp_band_fn(
                    next_pg, snap_doc, page_idx,
                    h_y0 - 0.5, h_y1 + 0.5, dest_top,
                    clip_x0=max(0.0, tx0 - 4.0), clip_x1=min(pw, tx1 + 4.0), dst_x0=max(0.0, tx0 - 4.0),
                )
                dest_top += (h_y1 - h_y0) + 0.5
            stamp_band_fn(
                next_pg, snap_doc, page_idx,
                ov_y0, ov_y1, dest_top,
                clip_x0=max(0.0, tx0 - 8.0), clip_x1=min(pw, tx1 + 8.0), dst_x0=max(0.0, tx0 - 8.0),
            )
            # Erase moved overflow block from current page
            page.add_redact_annot(pymupdf.Rect(max(0.0, tx0 - 8.0), ov_y0, min(pw, tx1 + 8.0), ov_y1), fill=None)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_NONE,
                graphics=getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", 2),
            )
            cascade_limit = ov_y0 - 0.5
        else:
            cascade_limit = safe_bottom

        # 1. Shift everything below row ri (remaining lower table rows +
        _cascade_region_down(
            page, snap_doc, page_idx,
            start_y=ry1,
            delta_y=delta_y,
            clip_x0=0.0,
            clip_x1=pw,
            max_y_limit=cascade_limit,
            stamp_band_fn=stamp_band_fn,
        )

        # 2. Measure vertical alignment of sibling cells in row ri before
        row_fill = (tbl.get("shaded_rows") or {}).get(ri)
        rule_color = tbl.get("rule_color") or (0.85, 0.87, 0.90)
        rule_width = float(tbl.get("rule_width") or 0.75)

        sibling_shifts: List[Tuple[int, float]] = []
        for sc in range(len(col_xs) - 1):
            if sc == ci:
                continue
            sc_clip = pymupdf.Rect(col_xs[sc] + 0.5, ry0 + 0.5, col_xs[sc + 1] - 0.5, ry1 - 0.5) & pr
            sws = page.get_text("words", clip=sc_clip) or []
            if sws:
                wy0 = min(float(w[1]) for w in sws)
                wy1 = max(float(w[3]) for w in sws)
                top_pad = wy0 - ry0
                bot_pad = ry1 - wy1
                # If originally vertically centered (top & bottom pad within 30%)
                if top_pad > 4.0 and bot_pad > 4.0 and abs(top_pad - bot_pad) <= max(6.0, (ry1 - ry0) * 0.25):
                    sibling_shifts.append((sc, delta_y * 0.5))
                else:
                    sibling_shifts.append((sc, 0.0))
            else:
                sibling_shifts.append((sc, 0.0))

        # 3. Erase old row ri graphics + text cleanly
        row_erase = pymupdf.Rect(max(0.0, tx0 - 1.5), ry0 - 0.4, min(pw, tx1 + 1.5), ry1 + 1.0)
        page.add_redact_annot(row_erase, fill=None)
        page.apply_redactions(
            images=pymupdf.PDF_REDACT_IMAGE_NONE,
            graphics=getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", 2),
        )

        # 4. Redraw expanded row ri background fill (if shaded/header row) &
        new_ry1 = ry1 + delta_y
        shape = page.new_shape()
        if row_fill is not None:
            for sc in range(len(col_xs) - 1):
                shape.draw_rect(pymupdf.Rect(col_xs[sc], ry0, col_xs[sc + 1], new_ry1))
                shape.finish(color=None, fill=row_fill)
        # Re-draw top divider rule (when ri > 0) and shifted bottom divider
        for sc in range(len(col_xs) - 1):
            if ri > 0:
                shape.draw_line(pymupdf.Point(col_xs[sc], ry0), pymupdf.Point(col_xs[sc + 1], ry0))
                shape.finish(color=rule_color, width=rule_width)
            shape.draw_line(pymupdf.Point(col_xs[sc], new_ry1), pymupdf.Point(col_xs[sc + 1], new_ry1))
            shape.finish(color=rule_color, width=rule_width)
        shape.commit(overlay=True)

        # 5. Re-stamp untouched sibling columns of row ri cleanly onto the
        for sc, sy_shift in sibling_shifts:
            sc_x0 = col_xs[sc] + 0.4
            sc_x1 = col_xs[sc + 1] - 0.4
            stamp_band_fn(
                page, snap_doc, page_idx,
                ry0 + 0.6, ry1 - 0.6, ry0 + 0.6 + sy_shift,
                clip_x0=sc_x0, clip_x1=sc_x1, dst_x0=sc_x0,
            )

        # 6. Also re-stamp any untouched text inside the EDITED cell strictly
        orig_y0 = float(orig_bbox[1])
        if orig_y0 > ry0 + 3.0:
            stamp_band_fn(
                page, snap_doc, page_idx,
                ry0 + 0.6, orig_y0 - 0.5, ry0 + 0.6,
                clip_x0=cx0 + 0.4, clip_x1=cx1 - 0.4, dst_x0=cx0 + 0.4,
            )

        if reflow_stats_out is not None:
            reflow_stats_out["tableRowExpanded"] = True
            reflow_stats_out["tableRowDeltaY"] = round(delta_y, 2)
            if (page_idx + 1) not in reflow_stats_out.get("pagesShifted", []):
                reflow_stats_out.setdefault("pagesShifted", []).append(page_idx + 1)
        return {"expanded": True, "deltaY": round(delta_y, 2)}
    finally:
        snap_doc.close()


# PHASE C: DYNAMIC BOX/CARD 9-SLICE EXPANSION + 2/3-BOX SYMMETRIC ROW LOCK

def expand_box_container_for_edit(
    doc: pymupdf.Document,
    page_idx: int,
    box_ctx: Dict[str, Any],
    orig_bbox: Tuple[float, float, float, float],
    planned_draws: List[tuple],
    symmetry_mode: str,
    stamp_band_fn: Callable[..., Any],
    create_cont_page_fn: Optional[Callable[..., Any]] = None,
    reflow_stats_out: Optional[dict] = None,
) -> Dict[str, Any]:
    """
    Dynamically resize an enclosing card/box when edited text grows taller, preserving
    exact rounded corners, fill, border, and left accent bar via 9-slice redraw, and
    keeping 2-up / 3-up / N-up side-by-side sibling boxes symmetric according to symmetry_mode:
      - 'row'    (default): All sibling boxes in the same horizontal row expand to identical height.
      - 'grid'   : All boxes across every row of the multi-row card grid match height uniformly.
      - 'single' : Only the edited box grows; side-by-side siblings remain at their original height.
    """
    page = doc[page_idx]
    card = box_ctx["_card"]
    card_info = box_ctx["_card_info"]
    cb = pymupdf.Rect(card["bbox"])
    pad = card["padding"]
    mode = str(symmetry_mode or "row").strip().lower()
    if mode not in ("row", "grid", "single"):
        mode = "row"

    if not planned_draws:
        return {"expanded": False, "deltaY": 0.0, "innerShiftY": 0.0}

    pr = page.rect
    pw, ph = float(pr.width), float(pr.height)
    orig_y0 = float(orig_bbox[1])
    orig_y1 = float(orig_bbox[3])
    new_bottom_y = max(float(it[1]) + float(it[4]) * 0.30 for it in planned_draws)
    text_growth_dy = max(0.0, new_bottom_y - orig_y1)

    # Non-destructive guard: if the edited text did NOT grow taller than
    if text_growth_dy <= 1.2:
        return {"expanded": False, "deltaY": 0.0, "innerShiftY": 0.0}

    # Check if untouched text lines exist INSIDE this card strictly BELOW
    inner_below_y0 = None
    inner_below_y1 = None
    for blk in (page.get_text("dict") or {}).get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            lb = ln.get("bbox")
            if not lb:
                continue
            ly0, ly1 = float(lb[1]), float(lb[3])
            lx0, lx1 = float(lb[0]), float(lb[2])
            if lx0 >= cb.x0 - 1.0 and lx1 <= cb.x1 + 1.0 and ly0 >= orig_y1 - 1.0 and ly1 <= cb.y1 + 1.0:
                txt = "".join(sp.get("text", "") for sp in ln.get("spans", [])).strip()
                if txt:
                    inner_below_y0 = ly0 if inner_below_y0 is None else min(inner_below_y0, ly0)
                    inner_below_y1 = ly1 if inner_below_y1 is None else max(inner_below_y1, ly1)

    inner_shift_dy = 0.0
    if inner_below_y0 is not None and (new_bottom_y + 3.5) > inner_below_y0:
        inner_shift_dy = (new_bottom_y + 4.0) - inner_below_y0

    effective_content_bottom = max(
        new_bottom_y,
        (inner_below_y1 + inner_shift_dy) if inner_below_y1 is not None else new_bottom_y,
    )
    sym_pad_b = max(7.0, min(float(pad.get("top", 10.0)), float(pad.get("bottom", 10.0))))
    needed_box_y1 = effective_content_bottom + sym_pad_b
    delta_y = max(0.0, needed_box_y1 - float(cb.y1))

    row_siblings = list(card_info["rows"][card["row_id"]])
    row_x0 = min(float(s["bbox"].x0) for s in row_siblings)
    row_x1 = max(float(s["bbox"].x1) for s in row_siblings)
    row_y1 = max(float(s["bbox"].y1) for s in row_siblings)
    safe_bottom = _find_footer_safe_bottom(page, row_y1, delta_y=delta_y, fallback_margin=16.0)

    # Ensure expanded boxes and any lower sibling rows stay cleanly
    lowest_below_y1 = row_y1
    for rc_list in (card_info.get("rows") or []):
        for rc_item in rc_list:
            ry = float(rc_item["bbox"].y1)
            if float(rc_item["bbox"].y0) > row_y1 + 1.0 and ry > lowest_below_y1:
                lowest_below_y1 = ry
    max_allowed_delta = max(0.0, safe_bottom - lowest_below_y1)
    if delta_y > max_allowed_delta and max_allowed_delta > 0.0:
        tight_delta = max(0.0, (effective_content_bottom + 5.0) - float(cb.y1))
        delta_y = min(tight_delta, max_allowed_delta)
    elif (row_y1 + delta_y) > safe_bottom:
        delta_y = max(0.0, safe_bottom - row_y1)

    if delta_y <= 1.2 and inner_shift_dy <= 1.2:
        return {"expanded": False, "deltaY": 0.0, "innerShiftY": 0.0}

    if mode == "single":
        boxes_in_row_to_resize = [card]
    else:
        boxes_in_row_to_resize = row_siblings

    extra_grid_rows: List[List[Dict[str, Any]]] = []
    if mode == "grid" and card.get("grid_id") is not None and delta_y > 1.2:
        for g_rows in (card_info.get("grids") or []):
            if card["row_id"] in g_rows:
                for rid in g_rows:
                    if rid != card["row_id"]:
                        extra_grid_rows.append(list(card_info["rows"][rid]))
                break

    snap_bytes = doc.tobytes(garbage=0)
    snap_doc = pymupdf.open(stream=snap_bytes, filetype="pdf")
    try:
        if delta_y > 1.2:
            if mode == "single" and len(row_siblings) >= 2:
                cas_x0 = max(0.0, float(cb.x0) - 2.0)
                cas_x1 = min(pw, float(cb.x1) + 2.0)
            else:
                cas_x0 = 0.0
                cas_x1 = pw

            _cascade_region_down(
                page, snap_doc, page_idx,
                start_y=row_y1 + 1.0,
                delta_y=delta_y,
                clip_x0=cas_x0,
                clip_x1=cas_x1,
                max_y_limit=safe_bottom,
                stamp_band_fn=stamp_band_fn,
            )

        for s_card in boxes_in_row_to_resize:
            sb = pymupdf.Rect(s_card["bbox"])
            new_sb = pymupdf.Rect(sb.x0, sb.y0, sb.x1, min(safe_bottom, sb.y1 + delta_y))
            is_edited_box = (s_card["id"] == card["id"])

            # Capture all interior non-outer vector drawings (internal horizontal
            outer_layer_idxs = {int(lay["idx"]) for lay in (s_card.get("layers") or []) if "idx" in lay}
            interior_drawings_above = []
            interior_drawings_below = []
            try:
                snap_pg_drws = snap_doc[page_idx].get_drawings() or []
                for d_i, drw in enumerate(snap_pg_drws):
                    if d_i in outer_layer_idxs:
                        continue
                    dr_raw = drw.get("rect")
                    if not dr_raw:
                        continue
                    dr = pymupdf.Rect(dr_raw)
                    if dr.is_empty or _is_full_page_rect(dr, pr):
                        continue
                    # Skip coincident outer card border/shadow layers
                    if (
                        abs(dr.x0 - sb.x0) <= 4.0 and abs(dr.x1 - sb.x1) <= 4.0
                        and abs(dr.y0 - sb.y0) <= 4.0 and abs(dr.y1 - sb.y1) <= 4.0
                    ):
                        continue
                    # Keep every drawing strictly enclosed inside this card
                    if (
                        dr.x0 >= sb.x0 + 1.0 and dr.x1 <= sb.x1 - 1.0
                        and dr.y0 >= sb.y0 + 1.0 and dr.y1 <= sb.y1 - 1.0
                    ):
                        if is_edited_box and dr.y0 >= orig_y1 - 0.5 and inner_shift_dy > 0.5:
                            interior_drawings_below.append(drw)
                        else:
                            interior_drawings_above.append(drw)
            except Exception:
                pass

            erase_pad = max(1.5, float(s_card.get("stroke_width") or 1.0) + 0.8)
            erase_r = pymupdf.Rect(
                max(0.0, sb.x0 - erase_pad),
                max(0.0, sb.y0 - erase_pad),
                min(pw, sb.x1 + erase_pad),
                min(ph, sb.y1 + erase_pad),
            )
            page.add_redact_annot(erase_r, fill=None)
            page.apply_redactions(
                images=pymupdf.PDF_REDACT_IMAGE_NONE,
                graphics=getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", 2),
            )

            draw_rounded_card(
                page,
                new_sb,
                radius=float(s_card.get("corner_radius") or 0.0),
                fill_color=s_card.get("fill_color"),
                stroke_color=s_card.get("stroke_color"),
                stroke_width=float(s_card.get("stroke_width") or 1.0),
                accent_left=s_card.get("accent_left"),
                fill_opacity=float(s_card.get("fill_opacity", 1.0)),
                stroke_opacity=float(s_card.get("stroke_opacity", 1.0)),
            )

            # Replay preserved interior horizontal dividers, icons, radio circles
            if interior_drawings_above:
                replay_vector_drawings_translated(page, interior_drawings_above, 0.0, 0.0)
            if interior_drawings_below:
                replay_vector_drawings_translated(page, interior_drawings_below, 0.0, inner_shift_dy)

            # Stamp untouched interior TEXT ONLY
            inset_x0 = sb.x0 + max(3.5, (float(s_card["accent_left"]["width"]) + 1.5) if s_card.get("accent_left") else 3.5)
            inset_x1 = sb.x1 - 3.5
            inset_y0 = sb.y0 + 3.5
            inset_y1 = sb.y1 - 3.5
            if not is_edited_box:
                if inset_y1 > inset_y0 + 1.0 and inset_x1 > inset_x0 + 1.0:
                    stamp_band_fn(
                        page, snap_doc, page_idx,
                        inset_y0, inset_y1, inset_y0,
                        clip_x0=inset_x0, clip_x1=inset_x1, dst_x0=inset_x0,
                        text_only=True,
                    )
            else:
                if orig_y0 > inset_y0 + 1.5:
                    stamp_band_fn(
                        page, snap_doc, page_idx,
                        inset_y0, orig_y0 - 0.6, inset_y0,
                        clip_x0=inset_x0, clip_x1=inset_x1, dst_x0=inset_x0,
                        text_only=True,
                    )
                if float(orig_bbox[0]) > inset_x0 + 4.0:
                    stamp_band_fn(
                        page, snap_doc, page_idx,
                        max(inset_y0, orig_y0 - 0.5), min(inset_y1, orig_y1 + 0.5), max(inset_y0, orig_y0 - 0.5),
                        clip_x0=inset_x0, clip_x1=float(orig_bbox[0]) - 0.8, dst_x0=inset_x0,
                        text_only=True,
                    )
                if inner_below_y0 is not None and inner_below_y1 is not None:
                    b_src_y0 = max(orig_y1 + 0.4, inner_below_y0 - 0.6)
                    b_src_y1 = min(inset_y1, inner_below_y1 + 1.2)
                    if b_src_y1 > b_src_y0 + 0.5:
                        stamp_band_fn(
                            page, snap_doc, page_idx,
                            b_src_y0, b_src_y1, b_src_y0 + inner_shift_dy,
                            clip_x0=inset_x0, clip_x1=inset_x1, dst_x0=inset_x0,
                            text_only=True,
                        )

        if mode == "grid" and extra_grid_rows and delta_y > 1.2:
            cum_extra = 0.0
            for erow in sorted(extra_grid_rows, key=lambda r: float(r[0]["bbox"].y0)):
                was_below = float(erow[0]["bbox"].y0) > row_y1
                base_shift = (delta_y + cum_extra) if was_below else 0.0
                if not was_below:
                    continue
                er_y1 = float(erow[0]["bbox"].y1) + base_shift
                if (er_y1 + delta_y) > safe_bottom:
                    break
                _cascade_region_down(
                    page, snap_doc, page_idx,
                    start_y=float(erow[0]["bbox"].y1) + 1.0,
                    delta_y=delta_y + base_shift,
                    clip_x0=max(0.0, row_x0 - 8.0),
                    clip_x1=min(pw, row_x1 + 8.0),
                    max_y_limit=safe_bottom,
                    stamp_band_fn=stamp_band_fn,
                )
                for ec in erow:
                    eb = pymupdf.Rect(ec["bbox"])
                    cur_eb = pymupdf.Rect(eb.x0, eb.y0 + base_shift, eb.x1, eb.y1 + base_shift)
                    new_eb = pymupdf.Rect(cur_eb.x0, cur_eb.y0, cur_eb.x1, min(safe_bottom, cur_eb.y1 + delta_y))
                    page.add_redact_annot(pymupdf.Rect(cur_eb.x0 - 2.0, cur_eb.y0 - 2.0, cur_eb.x1 + 2.0, cur_eb.y1 + 2.0), fill=None)
                    page.apply_redactions(
                        images=pymupdf.PDF_REDACT_IMAGE_NONE,
                        graphics=getattr(pymupdf, "PDF_REDACT_LINE_ART_REMOVE_IF_COVERED", 2),
                    )
                    draw_rounded_card(
                        page, new_eb,
                        radius=float(ec.get("corner_radius") or 0.0),
                        fill_color=ec.get("fill_color"),
                        stroke_color=ec.get("stroke_color"),
                        stroke_width=float(ec.get("stroke_width") or 1.0),
                        accent_left=ec.get("accent_left"),
                        fill_opacity=float(ec.get("fill_opacity", 1.0)),
                        stroke_opacity=float(ec.get("stroke_opacity", 1.0)),
                    )
                    stamp_band_fn(
                        page, snap_doc, page_idx,
                        eb.y0 + 3.5, eb.y1 - 3.5, cur_eb.y0 + 3.5,
                        clip_x0=eb.x0 + 3.5, clip_x1=eb.x1 - 3.5, dst_x0=eb.x0 + 3.5,
                        text_only=True,
                    )
                cum_extra += delta_y

        if reflow_stats_out is not None:
            reflow_stats_out["boxExpanded"] = True
            reflow_stats_out["boxSymmetryMode"] = mode
            reflow_stats_out["boxDeltaY"] = round(delta_y, 2)
            reflow_stats_out["boxesResized"] = len(boxes_in_row_to_resize)
            if (page_idx + 1) not in reflow_stats_out.get("pagesShifted", []):
                reflow_stats_out.setdefault("pagesShifted", []).append(page_idx + 1)

        return {
            "expanded": True,
            "deltaY": round(delta_y, 2),
            "innerShiftY": round(inner_shift_dy, 2),
            "boxesResized": len(boxes_in_row_to_resize),
            "mode": mode,
        }
    finally:
        snap_doc.close()


# PURE VECTOR OBJECT SELECTION & TRANSPARENT REPLAY

def find_movable_vector_drawings(
    page: pymupdf.Page,
    clip_rects: List[pymupdf.Rect],
) -> List[dict]:
    """
    Find standalone non-full-page vector graphic drawings (such as icons, logos, emblems,
    arrows, and vector shapes) enclosed inside clip_rects while strictly ignoring full-page
    background fills (e.g., white paper base rect + dark theme canvas fill).
    """
    if not clip_rects:
        return []
    pr = page.rect
    drws = page.get_drawings() or []
    matched: List[dict] = []
    for d in drws:
        r_raw = d.get("rect")
        if not r_raw:
            continue
        r = pymupdf.Rect(r_raw)
        if r.is_empty or _is_full_page_rect(r, pr):
            continue
        # Skip huge container fills that are much larger than the user's
        if r.width >= pr.width * 0.85 and r.height >= pr.height * 0.70:
            continue
        r_area = max(0.01, float(r.get_area()))
        for cr in clip_rects:
            # Pad clip slightly so edges of thin strokes still match cleanly
            pad_cr = pymupdf.Rect(cr.x0 - 2.0, cr.y0 - 2.0, cr.x1 + 2.0, cr.y1 + 2.0)
            inter = r & pad_cr
            if inter.is_empty:
                continue
            # Require the vector drawing to be mostly contained inside the selection
            if (float(inter.get_area()) / r_area) >= 0.75:
                matched.append(d)
                break
    return matched


def replay_vector_drawings_translated(
    dst_page: pymupdf.Page,
    drawings: List[dict],
    dx: float,
    dy: float,
) -> int:
    """
    Replay PyMuPDF drawing dicts translated by (+dx, +dy) directly as crisp transparent vector
    primitives on dst_page — zero white border seams, zero dragged background rectangles.
    """
    if not drawings:
        return 0
    shape = dst_page.new_shape()
    replayed = 0
    for d in drawings:
        items = d.get("items") or []
        if not items:
            continue
        drew_any = False
        for it in items:
            op = it[0]
            try:
                if op == "l" and len(it) >= 3:
                    p1 = pymupdf.Point(float(it[1].x) + dx, float(it[1].y) + dy)
                    p2 = pymupdf.Point(float(it[2].x) + dx, float(it[2].y) + dy)
                    shape.draw_line(p1, p2)
                    drew_any = True
                elif op == "re" and len(it) >= 2:
                    rr = pymupdf.Rect(it[1])
                    shape.draw_rect(pymupdf.Rect(rr.x0 + dx, rr.y0 + dy, rr.x1 + dx, rr.y1 + dy))
                    drew_any = True
                elif op == "qu" and len(it) >= 2:
                    q = it[1]
                    nq = pymupdf.Quad(
                        pymupdf.Point(float(q.ul.x) + dx, float(q.ul.y) + dy),
                        pymupdf.Point(float(q.ur.x) + dx, float(q.ur.y) + dy),
                        pymupdf.Point(float(q.ll.x) + dx, float(q.ll.y) + dy),
                        pymupdf.Point(float(q.lr.x) + dx, float(q.lr.y) + dy),
                    )
                    shape.draw_quad(nq)
                    drew_any = True
                elif op == "c" and len(it) >= 5:
                    p1 = pymupdf.Point(float(it[1].x) + dx, float(it[1].y) + dy)
                    p2 = pymupdf.Point(float(it[2].x) + dx, float(it[2].y) + dy)
                    p3 = pymupdf.Point(float(it[3].x) + dx, float(it[3].y) + dy)
                    p4 = pymupdf.Point(float(it[4].x) + dx, float(it[4].y) + dy)
                    shape.draw_bezier(p1, p2, p3, p4)
                    drew_any = True
            except Exception:
                continue
        if not drew_any:
            continue
        fcol = _rgb_tuple(d.get("fill"))
        scol = _rgb_tuple(d.get("color"))
        if fcol is None and scol is None:
            continue
        f_op = float(d.get("fill_opacity", 1.0) if d.get("fill_opacity") is not None else 1.0)
        s_op = float(d.get("stroke_opacity", 1.0) if d.get("stroke_opacity") is not None else 1.0)
        sw = float(d.get("width") or 1.0) if scol is not None else 0.0
        close_p = bool(d.get("closePath", False))
        even_odd = bool(d.get("even_odd", False))
        shape.finish(
            color=scol,
            fill=fcol,
            width=sw,
            fill_opacity=max(0.0, min(1.0, f_op)),
            stroke_opacity=max(0.0, min(1.0, s_op)),
            closePath=close_p,
            even_odd=even_odd,
        )
        replayed += 1
    if replayed > 0:
        shape.commit(overlay=True)
    return replayed
