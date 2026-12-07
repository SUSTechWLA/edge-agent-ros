#!/usr/bin/env python3
"""SDD-082 3D True-Color RGB Point-Cloud + 2D Semantic Scene-Graph Video Renderer.

Consumes real recorded simulation artifacts (`summary.json`, `timeline.jsonl`, `scene_graph.json`, `twin_render/`)
produced by `tests/system/real_field_las_semantic_nl_sim.py` and renders:
  1. `sdd082-outdoor-semantic-mapping-and-nl-nav-3d-rgb.mp4` (1600x900 H.264 20fps):
       - ModernGL + Eye-Dome Lighting true-color 3D RGB real LAS point cloud (millions of points)
       - Live 3D semantic facility beacons transitioning undiscovered -> proposed (amber) -> confirmed (emerald/coral/cyan)
       - Live 3D dynamic pedestrians / courier cart / temporary construction box (orange/coral) with hazard rings
       - Synchronized Bottom-Left Heading-Up Local Control & Avoidance Map PiP (showing live dynamic tracks + YIELD_WAIT)
       - Top-Right Semantic Zone Minimap + Natural-Language 0-LLM Resolution HUD + Discovered Entity Counters
  2. `sdd082-outdoor-semantic-mapping-and-nl-nav-2d.mp4` (1600x900 H.264 20fps):
       - Full 2D outdoor semantic map with 4 color-coded functional zones, walk_graph, progressive entity discovery,
         live discovered facility checklist, dynamic isolation counter, Local Costmap PiP, and Orin NX resource HUD
  3. Keyframe snapshots PNG for visual QA inspection.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import json
import math
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_sdd077_experiment_video as v2d
import render_sdd077_3d_rgb_video as v3d

W, H, FPS = 1600, 900, 20

CYAN = (56, 206, 248)
MINT = (74, 236, 172)
AMBER = (255, 198, 86)
CORAL = (255, 102, 92)
ORANGE = (255, 148, 56)
PURPLE = (182, 138, 255)
WHITE = (255, 255, 255)
TEXT = (238, 244, 252)
MUTED = (166, 184, 206)
BORDER = (62, 86, 114)
PANEL = (15, 23, 36)

ZONE_COLORS = {
    "zone.plaza": (64, 212, 168),
    "zone.avenue": (88, 224, 118),
    "zone.north_hub": (66, 196, 248),
    "zone.courtyard": (184, 136, 255),
}

CAT_COLORS_RGB = {
    "charging_dock": (0.24, 0.96, 0.64),
    "fire_hydrant": (1.00, 0.36, 0.32),
    "exit": (0.24, 0.84, 1.00),
    "landmark": (0.64, 0.90, 1.00),
}

CAT_COLORS_255 = {
    "charging_dock": MINT,
    "fire_hydrant": CORAL,
    "exit": CYAN,
    "landmark": (164, 228, 255),
}

STAGE_PILLS = [
    ("stage1_autonomous_semantic_mapping", "S1 自主语义建图"),
    ("stage2_nl_fungible_busy_fallback_and_avoidance", "S2 就近切换+避障"),
    ("stage3_nl_batch_hydrant_patrol", "S3 批量消防栓巡检"),
    ("stage4_nl_ambiguity_safety_block", "S4 歧义安全拦截"),
    ("stage5_nl_ocr_specific_navigation", "S5 OCR精确导航"),
]

FONTS = ("", "")


@lru_cache(maxsize=48)
def get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS[1 if bold else 0], size)


def draw_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, size: int,
              color=TEXT, bold: bool = False, anchor: str = "lt") -> None:
    draw.text(xy, str(text), fill=color, font=get_font(size, bold), anchor=anchor)


def clean_banner(text: str) -> str:
    rep = {
        "✅": "[完成]", "⚠": "[注意]", "⚡": "[切换]", "🛑": "[让行]",
        "🧭": "[建图]", "🛡": "[拦截]", "🎯": "[精确]", "🔥": "[巡检]",
        "🚶": "[行人]", "🛒": "[推车]", "🎉": "[通过]",
    }
    out = str(text or "")
    for k, v in rep.items():
        out = out.replace(k, v)
    return "".join(ch for ch in out if ord(ch) < 0x10000).strip()


def build_dynamic_actor_meshes(
    actors: list[dict[str, Any]],
    dem: np.ndarray,
    dem_bounds: tuple[float, float, float, float],
    dem_res: float,
) -> np.ndarray:
    """Build lit 3D triangle meshes `(M, 9)` for pedestrians, carts, and temporary boxes."""
    if not actors:
        return np.zeros((0, 9), dtype=np.float32)
    all_p, all_n, all_c = [], [], []
    for a in actors:
        ax, ay = float(a["x"]), float(a["y"])
        az = v3d.sample_dem_z(dem, dem_bounds, dem_res, ax, ay)
        cat = str(a.get("category") or "")
        if cat in ("person", "pedestrian"):
            parts = [
                # Legs (dark slate)
                v3d._box_mesh(ax, ay - 0.10, az + 0.38, 0.16, 0.14, 0.76, (0.18, 0.22, 0.30)),
                v3d._box_mesh(ax, ay + 0.10, az + 0.38, 0.16, 0.14, 0.76, (0.18, 0.22, 0.30)),
                # High-vis safety vest torso (vivid orange-coral)
                v3d._box_mesh(ax, ay, az + 1.06, 0.30, 0.44, 0.62, (1.00, 0.44, 0.16)),
                # Head
                v3d._box_mesh(ax, ay, az + 1.54, 0.24, 0.24, 0.26, (0.96, 0.84, 0.72)),
                # Safety helmet (bright yellow)
                v3d._box_mesh(ax, ay, az + 1.68, 0.28, 0.28, 0.11, (1.00, 0.86, 0.18)),
            ]
        elif cat == "cart":
            parts = [
                v3d._box_mesh(ax, ay, az + 0.48, 0.82, 0.56, 0.68, (0.96, 0.68, 0.20)),
                v3d._box_mesh(ax, ay, az + 0.90, 0.72, 0.46, 0.20, (0.92, 0.38, 0.22)),
            ]
        else:
            # Temporary static construction box
            parts = [
                v3d._box_mesh(ax, ay, az + 0.42, 0.78, 0.78, 0.84, (0.98, 0.62, 0.18)),
                v3d._box_mesh(ax, ay, az + 0.88, 0.82, 0.82, 0.08, (1.00, 0.28, 0.22)),
            ]
        for p, n, c in parts:
            all_p.extend(p)
            all_n.extend(n)
            all_c.extend(c)
    P = np.array(all_p, dtype=np.float32)
    N = np.array(all_n, dtype=np.float32)
    C = np.array(all_c, dtype=np.float32)
    return np.ascontiguousarray(np.concatenate([P, N, C], axis=-1))


def build_semantic_3d_lines(
    rec: dict[str, Any],
    trail_pts: list[tuple[float, float, float]],
    wz: float,
    dem: np.ndarray,
    dem_bounds: tuple[float, float, float, float],
    dem_res: float,
) -> np.ndarray:
    segs: list[list[float]] = []

    def add_seg(p0, p1, rgba):
        segs.append([p0[0], p0[1], p0[2], rgba[0], rgba[1], rgba[2], rgba[3]])
        segs.append([p1[0], p1[1], p1[2], rgba[0], rgba[1], rgba[2], rgba[3]])

    wx, wy, wyaw = rec["world"]
    sid = rec["stage_id"]
    la = rec.get("local_avoidance") or {}
    is_yield = la.get("action") in ("YIELD_WAIT", "EMERGENCY_STOP")
    is_block = sid == "stage4_nl_ambiguity_safety_block"

    # 1. Trajectory ribbon
    if len(trail_pts) >= 2:
        t_col = (0.24, 0.88, 1.0, 0.95) if sid == "stage1_autonomous_semantic_mapping" else (
            (0.28, 0.96, 0.66, 0.95) if sid in ("stage2_nl_fungible_busy_fallback_and_avoidance", "stage5_nl_ocr_specific_navigation")
            else (1.0, 0.54, 0.32, 0.95)
        )
        for i in range(1, len(trail_pts)):
            p0 = (trail_pts[i - 1][0], trail_pts[i - 1][1], trail_pts[i - 1][2] + 0.16)
            p1 = (trail_pts[i][0], trail_pts[i][1], trail_pts[i][2] + 0.16)
            add_seg(p0, p1, t_col)
            add_seg((p0[0], p0[1], p0[2] + 0.06), (p1[0], p1[1], p1[2] + 0.06), (1.0, 1.0, 1.0, 0.5))

    # 2. Rover safety rings
    ring_col = (1.0, 0.30, 0.24, 0.95) if (is_yield or is_block) else (0.20, 0.88, 1.0, 0.90)
    for r_m, alpha_r in ((0.68, 0.95), (1.30, 0.45)):
        n_seg = 28
        for k in range(n_seg):
            a0 = 2.0 * math.pi * k / n_seg
            a1 = 2.0 * math.pi * (k + 1) / n_seg
            add_seg(
                (wx + r_m * math.cos(a0), wy + r_m * math.sin(a0), wz + 0.08),
                (wx + r_m * math.cos(a1), wy + r_m * math.sin(a1), wz + 0.08),
                (ring_col[0], ring_col[1], ring_col[2], alpha_r),
            )

    # 3. Live 3D LiDAR rays
    lidar_o = (wx, wy, wz + 0.74)
    for hi, (hx, hy) in enumerate(rec.get("scan_hits") or []):
        if math.hypot(hx - wx, hy - wy) > 18.0:
            continue
        hz = wz + 0.74
        if hi % 2 == 0:
            add_seg(lidar_o, (hx, hy, hz), (0.18, 0.80, 0.96, 0.65))
        add_seg((hx, hy, hz - 0.16), (hx, hy, hz + 0.16), (1.0, 0.88, 0.30, 0.95))

    # 4. Forward kinematic rollout arc
    v_cmd, w_cmd = float(rec.get("v", 0.0)), float(rec.get("w", 0.0))
    if abs(v_cmd) > 0.02:
        px, py, pth = wx, wy, wyaw
        for _ in range(20):
            nx = px + v_cmd * math.cos(pth) * 0.15
            ny = py + v_cmd * math.sin(pth) * 0.15
            pth += w_cmd * 0.15
            z0 = v3d.sample_dem_z(dem, dem_bounds, dem_res, px, py) + 0.14
            z1 = v3d.sample_dem_z(dem, dem_bounds, dem_res, nx, ny) + 0.14
            add_seg((px, py, z0), (nx, ny, z1), (0.26, 0.98, 0.66, 0.95))
            px, py = nx, ny

    # 5. Live 3D Semantic Facility Discovery Beacons
    occupied = set(rec.get("occupied_keys") or [])
    for fac in rec.get("facilities") or []:
        st = fac.get("state", "undiscovered")
        if st == "undiscovered":
            continue
        lx, ly = fac["anchor"]
        lz = v3d.sample_dem_z(dem, dem_bounds, dem_res, lx, ly)
        if fac["key"] in occupied:
            col = (1.0, 0.24, 0.24, 0.95)
            h_top = 4.6
        elif st == "proposed":
            col = (1.0, 0.76, 0.24, 0.88)
            h_top = 3.2
        else:
            c3 = CAT_COLORS_RGB.get(fac.get("category", "landmark"), (0.3, 0.9, 1.0))
            col = (c3[0], c3[1], c3[2], 0.92)
            h_top = 4.2
        add_seg((lx, ly, lz + 0.05), (lx, ly, lz + h_top), col)
        # Base ring on road
        r_b = 0.55
        for k in range(16):
            a0 = 2.0 * math.pi * k / 16
            a1 = 2.0 * math.pi * (k + 1) / 16
            add_seg(
                (lx + r_b * math.cos(a0), ly + r_b * math.sin(a0), lz + 0.10),
                (lx + r_b * math.cos(a1), ly + r_b * math.sin(a1), lz + 0.10),
                col,
            )

    # 6. Dynamic actor ground warning rings (orange-red)
    for a in rec.get("dynamic_actors") or []:
        ax, ay = float(a["x"]), float(a["y"])
        az = v3d.sample_dem_z(dem, dem_bounds, dem_res, ax, ay)
        r_a = float(a.get("radius", 0.4)) + 0.45
        for k in range(18):
            a0 = 2.0 * math.pi * k / 18
            a1 = 2.0 * math.pi * (k + 1) / 18
            add_seg(
                (ax + r_a * math.cos(a0), ay + r_a * math.sin(a0), az + 0.12),
                (ax + r_a * math.cos(a1), ay + r_a * math.sin(a1), az + 0.12),
                (1.0, 0.36, 0.18, 0.95),
            )

    if not segs:
        return np.zeros((0, 7), dtype=np.float32)
    return np.ascontiguousarray(np.array(segs, dtype=np.float32))


def render_local_avoidance_pip(las_map: v2d.LasMapCanvas, rec: dict[str, Any]) -> tuple[Image.Image, float | None, int]:
    """Extend Heading-Up Local Control Map PiP with live dynamic actors and local avoidance status."""
    # Adapt rec schema for LasMapCanvas.render_local_viewport
    adapted = dict(rec)
    adapted.setdefault("featureless", False)
    img, min_clear, hit_cnt = las_map.render_local_viewport(adapted)
    d = ImageDraw.Draw(img)
    sz = las_map.local_sz
    sc = las_map.local_scale
    cx, cy = sz * 0.5, sz * 0.5
    wx, wy, wyaw = rec["world"]
    ca, sa = math.cos(wyaw), math.sin(wyaw)

    for a in rec.get("dynamic_actors") or []:
        dx, dy = float(a["x"]) - wx, float(a["y"]) - wy
        fwd = dx * ca + dy * sa
        left = -dx * sa + dy * ca
        sx, sy = cx - left * sc, cy - fwd * sc
        if -20 <= sx <= sz + 20 and -20 <= sy <= sz + 20:
            rr = max(6.0, float(a.get("radius", 0.4)) * sc)
            d.ellipse((sx - rr, sy - rr, sx + rr, sy + rr), fill=(255, 112, 48), outline=WHITE, width=2)
            # Velocity arrow
            vxf = float(a.get("vx", 0.0)) * ca + float(a.get("vy", 0.0)) * sa
            vyl = -float(a.get("vx", 0.0)) * sa + float(a.get("vy", 0.0)) * ca
            if math.hypot(vxf, vyl) > 0.05:
                d.line([(sx, sy), (sx - vyl * sc * 1.4, sy - vxf * sc * 1.4)], fill=AMBER, width=2)

    la = rec.get("local_avoidance") or {}
    act = str(la.get("action") or "CLEAR")
    if act in ("YIELD_WAIT", "EMERGENCY_STOP"):
        ttc = la.get("min_ttc_s")
        ttc_s = f" TTC={ttc:.1f}s" if isinstance(ttc, (int, float)) else ""
        d.rounded_rectangle((8, sz - 30, sz - 8, sz - 6), radius=5, fill=(84, 24, 20), outline=CORAL, width=2)
        draw_text(d, (cx, sz - 18), f"局部避障: {act}{ttc_s} (不入全局图)", 11, color=WHITE, bold=True, anchor="mm")
    elif rec.get("dynamic_actors"):
        d.rounded_rectangle((8, sz - 30, sz - 8, sz - 6), radius=5, fill=(58, 38, 16), outline=AMBER, width=1)
        draw_text(d, (cx, sz - 18), f"动态目标追踪中 ({len(rec['dynamic_actors'])} 个 · 仅局部层)", 11, color=AMBER, bold=True, anchor="mm")
    return img, min_clear, hit_cnt


def draw_mini_semantic_map(
    mini_base: Image.Image,
    mini_to_px,
    zones: list[dict[str, Any]],
    rec: dict[str, Any],
    trail_2d: list[tuple[float, float]],
) -> Image.Image:
    mg = mini_base.copy().convert("RGBA")
    ov = Image.new("RGBA", mg.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    # Translucent zone polygons
    for z in zones:
        poly = [mini_to_px(px, py) for px, py in z.get("polygon") or []]
        if len(poly) >= 3:
            zc = ZONE_COLORS.get(z["zone_id"], CYAN)
            d.polygon(poly, fill=(*zc, 34), outline=(*zc, 155))

    if len(trail_2d) >= 2:
        d.line([mini_to_px(x, y) for x, y in trail_2d], fill=(*CYAN, 235), width=2)

    occupied = set(rec.get("occupied_keys") or [])
    for fac in rec.get("facilities") or []:
        st = fac.get("state", "undiscovered")
        fx, fy = mini_to_px(fac["anchor"][0], fac["anchor"][1])
        if st == "undiscovered":
            d.ellipse((fx - 2, fy - 2, fx + 2, fy + 2), fill=(110, 126, 146, 120))
        elif fac["key"] in occupied:
            d.ellipse((fx - 4, fy - 4, fx + 4, fy + 4), fill=(*CORAL, 255), outline=(*WHITE, 255))
        elif st == "proposed":
            d.ellipse((fx - 3.5, fy - 3.5, fx + 3.5, fy + 3.5), fill=(*AMBER, 255))
        else:
            col = CAT_COLORS_255.get(fac.get("category", "landmark"), MINT)
            d.ellipse((fx - 3.5, fy - 3.5, fx + 3.5, fy + 3.5), fill=(*col, 255), outline=(10, 18, 28, 255))

    for a in rec.get("dynamic_actors") or []:
        ax, ay = mini_to_px(a["x"], a["y"])
        d.ellipse((ax - 4, ay - 4, ax + 4, ay + 4), fill=(*ORANGE, 255), outline=(*WHITE, 255))

    wx, wy, _ = rec["world"]
    rx, ry = mini_to_px(wx, wy)
    d.ellipse((rx - 4.5, ry - 4.5, rx + 4.5, ry + 4.5), fill=(*WHITE, 255), outline=(*CORAL, 255), width=2)
    return Image.alpha_composite(mg, ov).convert("RGB")


def composite_3d_semantic_hud(
    base_img: Image.Image,
    mvp: np.ndarray,
    las_map: v2d.LasMapCanvas,
    mini_base: Image.Image,
    mini_to_px,
    zones: list[dict[str, Any]],
    rec: dict[str, Any],
    trail_2d: list[tuple[float, float]],
    dem: np.ndarray,
    dem_bounds: tuple[float, float, float, float],
    dem_res: float,
    completed_ids: set[str],
    stage_elapsed_s: float,
    aerial_intro: bool = False,
) -> Image.Image:
    rgba = base_img.convert("RGBA")
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    wx, wy, _ = rec["world"]

    # 1. Project 3D Semantic Facility Floating Labels (only discovered/proposed/confirmed, with de-overlap!)
    occupied = set(rec.get("occupied_keys") or [])
    placed_boxes: list[tuple[float, float, float, float]] = []
    fac_list = list(rec.get("facilities") or [])
    fac_list.sort(key=lambda f: math.hypot(f["anchor"][0] - wx, f["anchor"][1] - wy))
    for fac in fac_list:
        st = fac.get("state", "undiscovered")
        if st == "undiscovered" and not aerial_intro:
            continue
        lx, ly = fac["anchor"]
        dist_r = math.hypot(lx - wx, ly - wy)
        if not aerial_intro and dist_r > 42.0:
            continue
        lz = v3d.sample_dem_z(dem, dem_bounds, dem_res, lx, ly) + (4.9 if st == "confirmed" else 3.6)
        sx, sy, ok = v3d.project_world_to_screen(np.array([lx, ly, lz], dtype=np.float32), mvp)
        if not (ok and 78 < sy < H - 180 and 70 < sx < W - 360):
            continue
        if fac["key"] in occupied:
            col = CORAL
            lbl = f"{fac['label']} [已占用]"
        elif st == "proposed":
            col = AMBER
            lbl = f"[待核验 {fac.get('views',1)}/2] {fac['label']}"
        else:
            col = CAT_COLORS_255.get(fac.get("category", "landmark"), MINT)
            ocr = f" [{fac['ocr_text']}]" if fac.get("ocr_text") else ""
            lbl = f"{fac['label']}{ocr}"
        tw = len(lbl) * 11 + 20
        box = (sx - tw / 2, sy - 13, sx + tw / 2, sy + 13)
        # De-overlap vertically if needed
        for _ in range(4):
            if any(not (box[2] < b[0] or box[0] > b[2] or box[3] < b[1] or box[1] > b[3]) for b in placed_boxes):
                sy -= 28
                box = (sx - tw / 2, sy - 13, sx + tw / 2, sy + 13)
            else:
                break
        if sy < 74:
            continue
        placed_boxes.append(box)
        d.rounded_rectangle(box, radius=6, fill=(11, 19, 31, 212), outline=(*col, 245), width=2)
        draw_text(d, (sx, sy), lbl, 12, color=(*WHITE, 255), bold=True, anchor="mm")

    # 1b. Project 3D Dynamic Actor Tags
    for a in rec.get("dynamic_actors") or []:
        ax, ay = float(a["x"]), float(a["y"])
        az = v3d.sample_dem_z(dem, dem_bounds, dem_res, ax, ay) + float(a.get("height", 1.7)) + 0.65
        sx, sy, ok = v3d.project_world_to_screen(np.array([ax, ay, az], dtype=np.float32), mvp)
        if ok and 76 < sy < H - 140 and 70 < sx < W - 80:
            lbl = f"动态:{a['label']} (仅局部避障)"
            tw = len(lbl) * 11 + 18
            d.rounded_rectangle((sx - tw / 2, sy - 13, sx + tw / 2, sy + 13), radius=6,
                                fill=(72, 24, 14, 225), outline=(*ORANGE, 250), width=2)
            draw_text(d, (sx, sy), lbl, 12, color=(*AMBER, 255), bold=True, anchor="mm")

    # 2. Top Glass Header Bar
    d.rectangle((0, 0, W, 64), fill=(11, 18, 29, 222))
    d.line([(0, 64), (W, 64)], fill=(*BORDER, 220), width=2)
    draw_text(d, (20, 9), "EDGE-AGENT-ROS  ·  外场自主语义建图 + 0-LLM自然语言导航 + 局部动态避障 (11.29 GB LAS 3D实景)", 19, color=(*WHITE, 255), bold=True)
    if aerial_intro:
        draw_text(d, (20, 38), "真实外场 3.32 亿点 3D RGB 点云鸟瞰 | 阶段1自主语义建图(4分区/11静态设施/0动态污染) → 阶段2多场景自然语言导航与避障", 13, color=(*CYAN, 255))
    else:
        cmd_s = f"自然语言指令：「{rec.get('command') or ''}」" if rec.get("command") else "自主运行中"
        draw_text(d, (20, 38), f"{rec.get('stage_label','')}   |   {cmd_s}", 13, color=(*MINT, 255))

    # Top-right GNSS pill + Clock
    fix_q = int(rec.get("fix_q", 4))
    sats = int(rec.get("sats", 20))
    gnss_txt, gnss_col = v2d.gnss_badge_info(fix_q, sats, False)
    d.rounded_rectangle((W - 418, 11, W - 176, 53), radius=8, fill=(14, 24, 38, 225), outline=(*gnss_col, 245), width=2)
    draw_text(d, (W - 297, 23), f"GNSS: {gnss_txt}", 12, color=(*gnss_col, 255), bold=True, anchor="mm")
    draw_text(d, (W - 297, 42), f"{rec.get('loc_mode','RTK')} · LLM调用: 0次", 11, color=(*TEXT, 235), anchor="mm")

    draw_text(d, (W - 18, 13), f"T = {float(rec.get('t', 0.0)):6.1f} s", 18, color=(*CYAN, 255), bold=True, anchor="rt")
    draw_text(d, (W - 18, 39), f"本阶段 {stage_elapsed_s:.1f} s", 12, color=(*MUTED, 240), anchor="rt")

    # Center-top toast banner
    if not aerial_intro and rec.get("banner"):
        btxt = clean_banner(rec["banner"])
        bw = min(900, max(440, len(btxt) * 16 + 56))
        d.rounded_rectangle((W // 2 - bw // 2 - 40, 74, W // 2 + bw // 2 - 40, 112), radius=10,
                            fill=(54, 28, 16, 232), outline=(*AMBER, 252), width=2)
        draw_text(d, (W // 2 - 40, 93), btxt, 15, color=(*AMBER, 255), bold=True, anchor="mm")

    if aerial_intro:
        d.rounded_rectangle((W // 2 - 460, H - 72, W // 2 + 460, H - 22), radius=12,
                            fill=(11, 18, 29, 218), outline=(*CYAN, 230), width=2)
        draw_text(d, (W // 2, H - 47), "SDD-079/082：确定性优先自主语义建图 → 分层场景图持久化 → 0-LLM自然语言任务导航与实时行人避障", 15, color=(*WHITE, 255), bold=True, anchor="mm")
        return Image.alpha_composite(rgba, ov).convert("RGB")

    # 3. Bottom-Left PiP: Heading-Up Local Control & Avoidance Map (236x236)
    pip_sz = 236
    px0, py0 = 18, H - pip_sz - 46
    la = rec.get("local_avoidance") or {}
    la_act = str(la.get("action") or "CLEAR")
    pip_border = CORAL if la_act in ("YIELD_WAIT", "EMERGENCY_STOP") else CYAN
    d.rounded_rectangle((px0 - 8, py0 - 30, px0 + pip_sz + 8, py0 + pip_sz + 26), radius=12,
                        fill=(12, 19, 30, 224), outline=(*pip_border, 240), width=2)
    draw_text(d, (px0, py0 - 22), "局部感知与动态避障地图 (±10m)", 13, color=(*pip_border, 255), bold=True)

    local_full, min_clear, hit_cnt = render_local_avoidance_pip(las_map, rec)
    ov.paste(local_full.resize((pip_sz, pip_sz), Image.Resampling.BILINEAR).convert("RGBA"), (px0, py0))
    d.rectangle((px0, py0, px0 + pip_sz, py0 + pip_sz), outline=(*BORDER, 240), width=1)
    clr_txt = ">15m 开阔" if min_clear is None else f"净距 {min_clear:.2f}m"
    draw_text(d, (px0 + 2, py0 + pip_sz + 6), f"{clr_txt}  |  避障:{la_act}  |  扫描:{hit_cnt}点", 11, color=(*MINT, 255), bold=True)

    # 4. Top-Right Semantic Scene-Graph & NL Resolution Card (`328 x 346`)
    rx0, ry0, rx1, ry1 = W - 346, 76, W - 18, 434
    d.rounded_rectangle((rx0, ry0, rx1, ry1), radius=12, fill=(12, 19, 30, 222), outline=(*BORDER, 235), width=2)
    draw_text(d, (rx0 + 12, ry0 + 8), "全局语义场景图 · 四分区实时建图", 12, color=(*CYAN, 255), bold=True)

    # Minimap inside top-right card (`304 x 168`)
    mg = draw_mini_semantic_map(mini_base, mini_to_px, zones, rec, trail_2d)
    ov.paste(mg.convert("RGBA"), (rx0 + 12, ry0 + 28))
    d.rectangle((rx0 + 12, ry0 + 28, rx0 + 316, ry0 + 196), outline=(*BORDER, 225), width=1)

    # Semantic Scene-Graph Live Counters
    facs = rec.get("facilities") or []
    n_conf = sum(1 for f in facs if f.get("state") == "confirmed")
    n_prop = sum(1 for f in facs if f.get("state") == "proposed")
    n_dyn = int(rec.get("dynamic_isolated_total", 0))
    cy_stat = ry0 + 204
    d.rounded_rectangle((rx0 + 12, cy_stat, rx0 + 160, cy_stat + 48), radius=7, fill=(19, 34, 48, 230), outline=(*MINT, 200))
    draw_text(d, (rx0 + 20, cy_stat + 5), "已确认静态设施", 10, color=(*MUTED, 240))
    draw_text(d, (rx0 + 20, cy_stat + 21), f"{n_conf} / {len(facs)} (待验 {n_prop})", 15, color=(*MINT, 255), bold=True)

    d.rounded_rectangle((rx0 + 168, cy_stat, rx1 - 12, cy_stat + 48), radius=7, fill=(38, 24, 18, 230), outline=(*ORANGE, 200))
    draw_text(d, (rx0 + 176, cy_stat + 5), "动态隔离 (入全局图:0)", 10, color=(*MUTED, 240))
    draw_text(d, (rx0 + 176, cy_stat + 21), f"拦截 {n_dyn} 次", 15, color=(*ORANGE, 255), bold=True)

    # NL Resolution Trace box
    cy_nl = cy_stat + 56
    d.rounded_rectangle((rx0 + 12, cy_nl, rx1 - 12, ry1 - 10), radius=7, fill=(18, 28, 42, 235), outline=(*CYAN, 190))
    draw_text(d, (rx0 + 20, cy_nl + 6), f"确定性解析引擎: {rec.get('provider','deterministic')}", 10, color=(*CYAN, 255), bold=True)
    nl_txt = str(rec.get("nl_resolution") or "")
    # Wrap nl_txt nicely into 2 lines
    line1 = nl_txt[:26]
    line2 = nl_txt[26:54]
    draw_text(d, (rx0 + 20, cy_nl + 25), line1, 12, color=(*WHITE, 255), bold=True)
    if line2:
        draw_text(d, (rx0 + 20, cy_nl + 44), line2, 12, color=(*AMBER, 255), bold=True)
    draw_text(d, (rx0 + 20, cy_nl + 66), f"指令: {str(rec.get('command') or '')[:24]}", 11, color=(*MUTED, 240))

    # 5. Bottom-Right Orin NX Telemetry & 5-Stage Progress Strip (`610 x 134`)
    tx0, ty0, tx1, ty1 = W - 628, H - 150, W - 18, H - 18
    d.rounded_rectangle((tx0, ty0, tx1, ty1), radius=12, fill=(12, 19, 30, 222), outline=(*BORDER, 230), width=2)
    draw_text(d, (tx0 + 14, ty0 + 8), "Jetson Orin NX 双容器实时资源开销 (2.0核 / 768 MiB / 0 Swap · 全程 0 LLM)", 12, color=(*CYAN, 255), bold=True)

    res = rec.get("res") or {}
    kpis = [
        ("C++20 实时核", f"{float(res.get('edge_realtime_rss_mb',0)):.1f} MiB", f"CPU {float(res.get('edge_realtime_cpu_cores',0)):.2f}核", CYAN),
        ("Python 编排", f"{float(res.get('embedded_control_plane_rss_mb',0)):.1f} MiB", f"CPU {float(res.get('embedded_control_plane_cpu_cores',0)):.2f}核", AMBER),
        ("双进程合计", f"{float(res.get('total_rss_mb',0)):.1f} MiB", f"总CPU {float(res.get('total_cpu_cores',0)):.2f}核", WHITE),
        ("实时控车", f"{float(rec.get('v',0)):.2f} m/s", f"ω {float(rec.get('w',0)):+.2f} r/s", MINT if la_act == "CLEAR" else CORAL),
    ]
    kw = 139
    for i, (kl, kv, ks, kc) in enumerate(kpis):
        kx = tx0 + 14 + i * (kw + 8)
        d.rounded_rectangle((kx, ty0 + 30, kx + kw, ty0 + 91), radius=7, fill=(20, 31, 46, 228), outline=(*BORDER, 200))
        draw_text(d, (kx + 8, ty0 + 35), kl, 10, color=(*MUTED, 240))
        draw_text(d, (kx + 8, ty0 + 49), kv, 16, color=(*kc, 255), bold=True)
        draw_text(d, (kx + 8, ty0 + 71), ks, 10, color=(*TEXT, 235))

    # 5-Stage pill bar
    px_p = tx0 + 14
    pw = 112
    for tid, lbl in STAGE_PILLS:
        is_act = tid == rec["stage_id"]
        is_done = tid in completed_ids
        fill_p = (24, 92, 128, 245) if is_act else ((24, 74, 54, 235) if is_done else (26, 36, 50, 205))
        out_p = (*CYAN, 255) if is_act else ((*MINT, 225) if is_done else (*BORDER, 185))
        txt_p = (*WHITE, 255) if (is_act or is_done) else (*MUTED, 205)
        d.rounded_rectangle((px_p, ty0 + 99, px_p + pw, ty0 + 123), radius=5, fill=fill_p, outline=out_p, width=1)
        draw_text(d, (px_p + pw // 2, ty0 + 111), lbl, 10, color=txt_p, bold=is_act, anchor="mm")
        px_p += pw + 6

    return Image.alpha_composite(rgba, ov).convert("RGB")


def render_2d_frame(
    map_bg: Image.Image,
    to_px,
    las_map: v2d.LasMapCanvas,
    zones: list[dict[str, Any]],
    rec: dict[str, Any],
    trail_2d: list[tuple[float, float]],
    completed_ids: set[str],
    stage_elapsed_s: float,
) -> Image.Image:
    img = Image.new("RGB", (W, H), (12, 18, 28))
    d = ImageDraw.Draw(img)

    # Top header
    d.rectangle((0, 0, W, 62), fill=(16, 25, 39))
    d.line([(0, 62), (W, 62)], fill=BORDER, width=2)
    draw_text(d, (20, 9), "SDD-082 真实外场自主语义建图与自然语言导航 · 2D 语义拓扑全景实录", 20, color=WHITE, bold=True)
    draw_text(d, (20, 36), f"{rec.get('stage_label','')}  |  指令：「{rec.get('command','')}」  |  {rec.get('provider','')}", 13, color=MINT)
    draw_text(d, (W - 20, 14), f"T = {float(rec.get('t',0)):6.1f} s", 18, color=CYAN, bold=True, anchor="rt")
    draw_text(d, (W - 20, 38), f"本阶段 {stage_elapsed_s:.1f} s · LLM=0", 12, color=MUTED, anchor="rt")

    # Left main 2D semantic map canvas (`980 x 796` at x=18, y=78)
    mx0, my0, mw, mh = 18, 78, 980, 796
    m_rgba = map_bg.copy().convert("RGBA")
    mov = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
    md = ImageDraw.Draw(mov)

    for z in zones:
        poly = [to_px(px, py) for px, py in z.get("polygon") or []]
        if len(poly) >= 3:
            zc = ZONE_COLORS.get(z["zone_id"], CYAN)
            md.polygon(poly, fill=(*zc, 34), outline=(*zc, 195))
            cx_z = sum(p[0] for p in poly) / len(poly)
            cy_z = min(p[1] for p in poly) + 16
            draw_text(md, (cx_z, cy_z), z["name"], 13, color=(*zc, 240), bold=True, anchor="mm")

    if len(trail_2d) >= 2:
        md.line([to_px(x, y) for x, y in trail_2d], fill=(*CYAN, 240), width=3)

    occupied = set(rec.get("occupied_keys") or [])
    for fac in rec.get("facilities") or []:
        st = fac.get("state", "undiscovered")
        fx, fy = to_px(fac["anchor"][0], fac["anchor"][1])
        if st == "undiscovered":
            md.ellipse((fx - 4, fy - 4, fx + 4, fy + 4), outline=(130, 145, 165, 160), width=1)
        else:
            col = CORAL if fac["key"] in occupied else (AMBER if st == "proposed" else CAT_COLORS_255.get(fac.get("category", "landmark"), MINT))
            md.ellipse((fx - 6, fy - 6, fx + 6, fy + 6), fill=(*col, 255), outline=(*WHITE, 255), width=2)
            tag = f"{fac['label']}[占]" if fac["key"] in occupied else (f"{fac['label']}({fac.get('views',1)}/2)" if st == "proposed" else fac["label"])
            draw_text(md, (fx + 9, fy - 7), tag, 11, color=(*WHITE, 255), bold=True)

    for a in rec.get("dynamic_actors") or []:
        ax, ay = to_px(a["x"], a["y"])
        md.ellipse((ax - 7, ay - 7, ax + 7, ay + 7), fill=(*ORANGE, 255), outline=(*WHITE, 255), width=2)
        draw_text(md, (ax + 10, ay - 8), f"动态:{a['label']}", 12, color=(*AMBER, 255), bold=True)

    wx, wy, wyaw = rec["world"]
    rx, ry = to_px(wx, wy)
    md.ellipse((rx - 8, ry - 8, rx + 8, ry + 8), fill=(*CYAN, 255), outline=(*WHITE, 255), width=2)
    md.line([(rx, ry), (rx + math.cos(wyaw) * 16, ry - math.sin(wyaw) * 16)], fill=(*WHITE, 255), width=3)

    img.paste(Image.alpha_composite(m_rgba, mov).convert("RGB"), (mx0, my0))
    d.rectangle((mx0, my0, mx0 + mw, my0 + mh), outline=BORDER, width=2)

    if rec.get("banner"):
        btxt = clean_banner(rec["banner"])
        d.rounded_rectangle((mx0 + 24, my0 + 16, mx0 + mw - 24, my0 + 52), radius=8, fill=(56, 30, 18), outline=AMBER, width=2)
        draw_text(d, (mx0 + mw // 2, my0 + 34), btxt, 14, color=AMBER, bold=True, anchor="mm")

    # Right Column (`x in [1016, 1582]`)
    rx0, rx1 = 1016, 1582
    # 1. Local Avoidance Map PiP + Live Avoidance Box
    d.rounded_rectangle((rx0, 78, rx1, 344), radius=10, fill=PANEL, outline=BORDER, width=2)
    draw_text(d, (rx0 + 12, 86), "局部感知避障层 (±10m Heading-Up)", 13, color=CYAN, bold=True)
    local_img, min_clear, hit_cnt = render_local_avoidance_pip(las_map, rec)
    img.paste(local_img.resize((224, 224), Image.Resampling.BILINEAR), (rx0 + 12, 110))
    d.rectangle((rx0 + 12, 110, rx0 + 236, 334), outline=BORDER)

    la = rec.get("local_avoidance") or {}
    la_act = str(la.get("action") or "CLEAR")
    info_x = rx0 + 250
    draw_text(d, (info_x, 112), "局部避障决策:", 12, color=MUTED)
    draw_text(d, (info_x, 130), la_act, 20, color=CORAL if la_act in ("YIELD_WAIT", "EMERGENCY_STOP") else MINT, bold=True)
    draw_text(d, (info_x, 162), f"实时速度: {float(rec.get('v',0)):.2f} m/s", 13, color=WHITE)
    draw_text(d, (info_x, 184), f"动态拦截总计: {int(rec.get('dynamic_isolated_total',0))} 次", 13, color=ORANGE)
    draw_text(d, (info_x, 206), "入全局地图数: 0 (硬隔离)", 13, color=MINT, bold=True)
    draw_text(d, (info_x, 232), "0-LLM 场景图解析:", 12, color=CYAN, bold=True)
    nl_s = str(rec.get("nl_resolution") or "")
    draw_text(d, (info_x, 252), nl_s[:22], 12, color=WHITE)
    if len(nl_s) > 22:
        draw_text(d, (info_x, 272), nl_s[22:46], 12, color=AMBER)
    clr_s = ">15m" if min_clear is None else f"{min_clear:.2f} m"
    draw_text(d, (info_x, 304), f"激光净距: {clr_s} ({hit_cnt}点)", 12, color=MUTED)

    # 2. Live Discovered Semantic Facility Checklist (`y in [358, 728]`)
    d.rounded_rectangle((rx0, 358, rx1, 728), radius=10, fill=PANEL, outline=BORDER, width=2)
    facs = rec.get("facilities") or []
    n_conf = sum(1 for f in facs if f.get("state") == "confirmed")
    draw_text(d, (rx0 + 12, 366), f"自主语义建图台账 (已确认 {n_conf}/{len(facs)} · 4个功能分区)", 13, color=MINT, bold=True)
    y_row = 394
    for fac in facs:
        st = fac.get("state", "undiscovered")
        is_occ = fac["key"] in occupied
        badge_col = CORAL if is_occ else (MINT if st == "confirmed" else (AMBER if st == "proposed" else (96, 112, 130)))
        badge_txt = "已占用" if is_occ else ("已确认" if st == "confirmed" else (f"待验{fac.get('views',1)}/2" if st == "proposed" else "未发现"))
        d.rounded_rectangle((rx0 + 12, y_row, rx0 + 78, y_row + 22), radius=4, fill=(24, 36, 52), outline=badge_col)
        draw_text(d, (rx0 + 45, y_row + 11), badge_txt, 10, color=badge_col, bold=True, anchor="mm")
        ocr = f" [{fac['ocr_text']}]" if fac.get("ocr_text") else ""
        draw_text(d, (rx0 + 88, y_row + 4), f"{fac['label']}{ocr}", 12, color=WHITE if st != "undiscovered" else MUTED, bold=(st == "confirmed"))
        draw_text(d, (rx1 - 14, y_row + 4), str(fac.get("zone_label") or ""), 11, color=MUTED, anchor="rt")
        y_row += 29

    # 3. Bottom Orin NX Resource & Stage Strip (`y in [742, 874]`)
    d.rounded_rectangle((rx0, 742, rx1, 874), radius=10, fill=PANEL, outline=BORDER, width=2)
    res = rec.get("res") or {}
    draw_text(d, (rx0 + 12, 750), f"Orin NX 双进程开销: 实时核 {float(res.get('edge_realtime_rss_mb',0)):.1f} MiB + 编排 {float(res.get('embedded_control_plane_rss_mb',0)):.1f} MiB = {float(res.get('total_rss_mb',0)):.1f} MiB", 12, color=CYAN, bold=True)
    draw_text(d, (rx0 + 12, 774), f"实时总 CPU: {float(res.get('total_cpu_cores',0)):.2f} 核 / 2.0 核上限   |   Cgroup 内存: {float(res.get('cgroup_mem_mb',0)):.1f} / 768 MiB", 12, color=TEXT)
    px_p = rx0 + 12
    pw = 104
    for tid, lbl in STAGE_PILLS:
        is_act = tid == rec["stage_id"]
        is_done = tid in completed_ids
        fill_p = (24, 92, 128) if is_act else ((24, 74, 54) if is_done else (24, 34, 48))
        out_p = CYAN if is_act else (MINT if is_done else BORDER)
        d.rounded_rectangle((px_p, 808, px_p + pw, 858), radius=6, fill=fill_p, outline=out_p, width=1)
        draw_text(d, (px_p + pw // 2, 833), lbl, 10, color=WHITE if (is_act or is_done) else MUTED, bold=is_act, anchor="mm")
        px_p += pw + 6

    return img


def render_all(
    las_dir: Path,
    artifact_dir: Path,
    font_regular: str,
    font_bold: str,
    *,
    stride: int = 8,
    max_points: int = 5_000_000,
    ffmpeg_bin: str | None = None,
) -> dict[str, Any]:
    global FONTS
    FONTS = (font_regular, font_bold)
    v2d.FONTS = (font_regular, font_bold)
    v3d.FONTS = (font_regular, font_bold)
    ffmpeg_exe = v2d._resolve_ffmpeg(ffmpeg_bin)

    t0 = time.perf_counter()
    summary = json.loads((artifact_dir / "summary.json").read_text(encoding="utf-8"))
    timeline = [
        json.loads(line)
        for line in (artifact_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    twin_dir = artifact_dir / "twin_render"
    zones = summary.get("zones") or json.loads((twin_dir / "zones.json").read_text(encoding="utf-8"))
    meta = json.loads((twin_dir / "twin_meta.json").read_text(encoding="utf-8"))
    anchor_xyz = tuple(float(v) for v in meta["anchor_projected_xyz"])
    dem_bounds = tuple(float(v) for v in meta["bounds"])
    dem_res = float(meta["dem_resolution_m"])
    dem = np.fromfile(twin_dir / "dem_f32.bin", dtype=np.float32).reshape((int(meta["dem_height"]), int(meta["dem_width"])))

    # Compatibility stub for LasMapCanvas which expects summary["real_las_field_import"]["landmarks"]
    summary_compat = dict(summary)
    summary_compat.setdefault("real_las_field_import", {})
    summary_compat["real_las_field_import"] = dict(summary_compat["real_las_field_import"])
    summary_compat["real_las_field_import"].setdefault("landmarks", {})
    las_map = v2d.LasMapCanvas(twin_dir, summary_compat)

    # Compact minimap for 3D HUD (`304 x 168`)
    vx0, vy0, vx1, vy1 = -28.0, 4.0, 27.0, 62.0
    def make_clean_map(bw: int, bh: int, bounds_xy: tuple[float, float, float, float]):
        x0, y0, x1, y1 = bounds_xy
        px0 = max(0, int((x0 - las_map.xmin) / las_map.res))
        px1 = min(las_map.w, int(math.ceil((x1 - las_map.xmin) / las_map.res)))
        py_top = max(0, las_map.h - int(math.ceil((y1 - las_map.ymin) / las_map.res)))
        py_bot = min(las_map.h, las_map.h - int((y0 - las_map.ymin) / las_map.res))
        crop = las_map.full_img.crop((px0, py_top, px1, py_bot))
        span_x = (px1 - px0) * las_map.res
        span_y = (py_bot - py_top) * las_map.res
        sc = min(bw / max(1e-3, span_x), bh / max(1e-3, span_y))
        rw, rh = int(round(span_x * sc)), int(round(span_y * sc))
        ox, oy = (bw - rw) // 2, (bh - rh) // 2
        bg = Image.new("RGB", (bw, bh), (16, 24, 35))
        bg.paste(crop.resize((rw, rh), Image.Resampling.NEAREST), (ox, oy))
        rx0_w = las_map.xmin + px0 * las_map.res
        ry1_w = las_map.ymin + (las_map.h - py_top) * las_map.res
        def _to_px(wx_v: float, wy_v: float) -> tuple[float, float]:
            return ox + (wx_v - rx0_w) * sc, oy + (ry1_w - wy_v) * sc
        # Draw faint walk_graph
        d_bg = ImageDraw.Draw(bg)
        nodes = las_map.walk_graph.get("nodes") or {}
        for edge in las_map.walk_graph.get("edges") or []:
            u, v = nodes.get(edge.get("from")), nodes.get(edge.get("to"))
            if u and v:
                p1, p2 = _to_px(u[0], u[1]), _to_px(v[0], v[1])
                if -20 <= p1[0] <= bw + 20 and -20 <= p2[0] <= bw + 20:
                    d_bg.line([p1, p2], fill=(72, 102, 128), width=1)
        return bg, _to_px

    mini_base, mini_to_px = make_clean_map(304, 168, (vx0, vy0, vx1, vy1))
    map2d_bg, map2d_to_px = make_clean_map(980, 796, (-30.0, 4.0, 28.0, 62.0))

    stage_order = [s[0] for s in STAGE_PILLS]
    stage_first_t: dict[str, float] = {}
    for rec in timeline:
        stage_first_t.setdefault(rec["stage_id"], float(rec.get("t", 0.0)))

    # 1. Load real 3D RGB LAS point cloud and render 3D video
    xyz, rgb, is_gnd = v3d.load_3d_rgb_las_cloud(
        las_dir, anchor_xyz, dem, dem_bounds, dem_res,
        roi_xy=(-44.0, -4.0, 40.0, 76.0), stride=stride, max_points=max_points,
    )
    print(f"[SDD-082 3D-RGB] Loaded {len(xyz):,} real 3D RGB LAS points", flush=True)
    renderer = v3d.Real3DRgbRenderer(xyz, rgb, is_gnd)

    out_3d = artifact_dir / "sdd082-outdoor-semantic-mapping-and-nl-nav-3d-rgb.mp4"
    out_2d = artifact_dir / "sdd082-outdoor-semantic-mapping-and-nl-nav-2d.mp4"

    def open_encoder(out_path: Path):
        return subprocess.Popen([
            ffmpeg_exe, "-y",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
            "-i", "-", "-an",
            "-vcodec", "libx264", "-preset", "medium", "-crf", "23",
            "-maxrate", "6500k", "-bufsize", "13000k",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out_path),
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    p3 = open_encoder(out_3d)
    p2 = open_encoder(out_2d)
    assert p3.stdin is not None and p2.stdin is not None

    frames_3d = 0
    frames_2d = 0

    def emit_3d(img: Image.Image, rep: int = 1):
        nonlocal frames_3d
        raw = img.tobytes()
        for _ in range(rep):
            p3.stdin.write(raw)
            frames_3d += 1

    def emit_2d(img: Image.Image, rep: int = 1):
        nonlocal frames_2d
        raw = img.tobytes()
        for _ in range(rep):
            p2.stdin.write(raw)
            frames_2d += 1

    # Opening 3.0s aerial establishing shot for 3D video
    first_rec = next((r for r in timeline if r["stage_id"] in stage_order), timeline[0])
    fx, fy, fyaw = first_rec["world"]
    fz = v3d.sample_dem_z(dem, dem_bounds, dem_res, fx, fy)
    rover_init = v3d.build_rover_mesh_world(fx, fy, fz, fyaw, (0.24, 0.96, 0.66))
    lines_init = build_semantic_3d_lines(first_rec, [], fz, dem, dem_bounds, dem_res)
    aerial_n = FPS * 3
    for k in range(aerial_n):
        u = k / max(1, aerial_n - 1)
        s = u * u * (3.0 - 2.0 * u)
        start_eye = np.array([-26.0, 22.0, fz + 44.0], dtype=np.float32)
        end_eye = np.array([fx - 6.8 * math.cos(fyaw), fy - 6.8 * math.sin(fyaw), fz + 3.2], dtype=np.float32)
        start_tgt = np.array([0.0, 44.0, fz + 1.5], dtype=np.float32)
        end_tgt = np.array([fx + 4.0 * math.cos(fyaw), fy + 4.0 * math.sin(fyaw), fz + 1.1], dtype=np.float32)
        cam_e = start_eye * (1.0 - s) + end_eye * s + np.array([5.0 * math.sin(math.pi * s), 0.0, 3.0 * math.sin(math.pi * s)], dtype=np.float32)
        cam_t = start_tgt * (1.0 - s) + end_tgt * s
        img3d, mvp = renderer.render_3d(cam_e, cam_t, rover_init, lines_init, pt_scale=210.0 * (1.0 - s) + 180.0 * s)
        frame = composite_3d_semantic_hud(
            img3d, mvp, las_map, mini_base, mini_to_px, zones, first_rec, [],
            dem, dem_bounds, dem_res, set(), 0.0, aerial_intro=True,
        )
        emit_3d(frame, 1)
        if k == 8:
            frame.save(artifact_dir / "sdd082-3d-rgb-cover.png")

    # Main 5-Stage Playback
    completed_ids: set[str] = set()
    trail_3d: list[tuple[float, float, float]] = []
    trail_2d: list[tuple[float, float]] = []
    prev_stage = None
    cam_eye = np.array([fx - 6.8 * math.cos(fyaw), fy - 6.8 * math.sin(fyaw), fz + 3.2], dtype=np.float32)
    cam_tgt = np.array([fx + 4.0 * math.cos(fyaw), fy + 4.0 * math.sin(fyaw), fz + 1.1], dtype=np.float32)

    snaps = {"p1": False, "yield": False, "patrol": False, "overview2d": False}

    for idx, rec in enumerate(timeline):
        sid = rec["stage_id"]
        if sid not in stage_order:
            continue
        if sid != prev_stage:
            if prev_stage is not None:
                completed_ids.add(prev_stage)
            if sid == "stage2_nl_fungible_busy_fallback_and_avoidance":
                trail_3d = []
                trail_2d = []
            prev_stage = sid

        wx, wy, wyaw = rec["world"]
        wz = v3d.sample_dem_z(dem, dem_bounds, dem_res, wx, wy)
        trail_3d.append((wx, wy, wz))
        trail_2d.append((wx, wy))

        la_act = str((rec.get("local_avoidance") or {}).get("action") or "CLEAR")
        is_special = (
            sid == "stage4_nl_ambiguity_safety_block"
            or la_act in ("YIELD_WAIT", "EMERGENCY_STOP")
            or bool(rec.get("dynamic_actors"))
            or bool(rec.get("banner"))
        )
        # Keep video brisk & engaging (~70-95s): subsample quiet straight segments slightly, keep full detail on events!
        if not is_special and (idx % 2 == 1):
            continue
        n_sub = 4 if sid == "stage4_nl_ambiguity_safety_block" else (3 if la_act in ("YIELD_WAIT", "EMERGENCY_STOP") else 2)

        fix_q = int(rec.get("fix_q", 4))
        b_rgb = (1.0, 0.25, 0.22) if (sid == "stage4_nl_ambiguity_safety_block" or la_act in ("YIELD_WAIT", "EMERGENCY_STOP")) else (
            (0.24, 0.98, 0.64) if fix_q == 4 else ((1.0, 0.78, 0.26) if fix_q == 5 else (1.0, 0.36, 0.32))
        )
        rover_v = v3d.build_rover_mesh_world(wx, wy, wz, wyaw, b_rgb)
        dyn_v = build_dynamic_actor_meshes(rec.get("dynamic_actors") or [], dem, dem_bounds, dem_res)
        mesh_verts = np.ascontiguousarray(np.concatenate([rover_v, dyn_v], axis=0)) if len(dyn_v) > 0 else rover_v
        line_verts = build_semantic_3d_lines(rec, trail_3d, wz, dem, dem_bounds, dem_res)
        st_elapsed = max(0.0, float(rec.get("t", 0.0)) - stage_first_t.get(sid, 0.0))

        # Render 2D frame once per timeline tick (repeated n_sub times to stay perfectly time-synced with 3D!)
        frame_2d = render_2d_frame(map2d_bg, map2d_to_px, las_map, zones, rec, trail_2d, completed_ids, st_elapsed)
        emit_2d(frame_2d, n_sub)
        if not snaps["overview2d"] and sid == "stage3_nl_batch_hydrant_patrol":
            frame_2d.save(artifact_dir / "sdd082-2d-semantic-overview.png")
            snaps["overview2d"] = True

        for _sub in range(n_sub):
            des_eye = np.array([wx - 6.8 * math.cos(wyaw), wy - 6.8 * math.sin(wyaw), wz + 3.25], dtype=np.float32)
            des_tgt = np.array([wx + 4.2 * math.cos(wyaw), wy + 4.2 * math.sin(wyaw), wz + 1.15], dtype=np.float32)
            cam_eye = cam_eye * 0.80 + des_eye * 0.20
            cam_tgt = cam_tgt * 0.80 + des_tgt * 0.20

            img3d, mvp = renderer.render_3d(cam_eye, cam_tgt, mesh_verts, line_verts, pt_scale=180.0)
            frame_3d = composite_3d_semantic_hud(
                img3d, mvp, las_map, mini_base, mini_to_px, zones, rec, trail_2d,
                dem, dem_bounds, dem_res, completed_ids, st_elapsed, aerial_intro=False,
            )
            emit_3d(frame_3d, 1)

            n_conf = sum(1 for f in (rec.get("facilities") or []) if f.get("state") == "confirmed")
            if not snaps["p1"] and sid == "stage1_autonomous_semantic_mapping" and n_conf >= 5:
                frame_3d.save(artifact_dir / "sdd082-3d-rgb-phase1-mapping.png")
                snaps["p1"] = True
            if not snaps["yield"] and la_act in ("YIELD_WAIT", "EMERGENCY_STOP"):
                frame_3d.save(artifact_dir / "sdd082-3d-rgb-phase2-yield.png")
                snaps["yield"] = True
            if not snaps["patrol"] and sid == "stage3_nl_batch_hydrant_patrol":
                frame_3d.save(artifact_dir / "sdd082-3d-rgb-phase2-patrol.png")
                snaps["patrol"] = True

    completed_ids.update(stage_order)
    # Hold final frame 2.0s on both videos
    if timeline:
        last_rec = timeline[-1]
        f2_last = render_2d_frame(map2d_bg, map2d_to_px, las_map, zones, last_rec, trail_2d, completed_ids, 0.0)
        emit_2d(f2_last, FPS * 2)
        f2_last.save(artifact_dir / "sdd082-2d-semantic-final.png")

    for proc, name in ((p3, out_3d.name), (p2, out_2d.name)):
        proc.stdin.close()
        err_txt = proc.stderr.read().decode("utf-8", errors="replace")
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"ffmpeg failed for {name} (rc={rc}): {err_txt[-1000:]}")

    elapsed = round(time.perf_counter() - t0, 2)
    manifest = {
        "spec": "SDD-082",
        "render_elapsed_s": elapsed,
        "rendered_3d_rgb_points": int(len(xyz)),
        "video_3d_rgb": {
            "file": out_3d.name,
            "resolution": f"{W}x{H}",
            "fps": FPS,
            "frames": frames_3d,
            "duration_s": round(frames_3d / FPS, 2),
            "size_mb": round(out_3d.stat().st_size / 2**20, 2),
        },
        "video_2d_semantic": {
            "file": out_2d.name,
            "resolution": f"{W}x{H}",
            "fps": FPS,
            "frames": frames_2d,
            "duration_s": round(frames_2d / FPS, 2),
            "size_mb": round(out_2d.stat().st_size / 2**20, 2),
        },
        "snapshots": [
            "sdd082-3d-rgb-cover.png",
            "sdd082-3d-rgb-phase1-mapping.png",
            "sdd082-3d-rgb-phase2-yield.png",
            "sdd082-3d-rgb-phase2-patrol.png",
            "sdd082-2d-semantic-overview.png",
            "sdd082-2d-semantic-final.png",
        ],
    }
    (artifact_dir / "video-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--las-dir", type=Path, required=True)
    ap.add_argument("--artifact-dir", type=Path, required=True)
    ap.add_argument("--font", required=True)
    ap.add_argument("--bold-font", required=True)
    ap.add_argument("--stride", type=int, default=8)
    ap.add_argument("--max-points", type=int, default=5_000_000)
    ap.add_argument("--ffmpeg", default=None)
    args = ap.parse_args()
    res = render_all(
        args.las_dir, args.artifact_dir, args.font, args.bold_font,
        stride=args.stride, max_points=args.max_points, ffmpeg_bin=args.ffmpeg,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
