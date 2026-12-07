#!/usr/bin/env python3
"""Render SDD-077 Real Outdoor LAS Field Experiment Video (MP4) and Telemetry Charts (PNG).

Consumes real recorded simulation artifacts (`summary.json`, `timeline.jsonl`, and `twin_render/`)
produced by `tests/system/real_field_las_orin_nx_sim.py --record-video-data` and renders:
  1. `sdd077-real-field-experiment.mp4`   (1600x900 H.264 20fps full 7-task experiment video)
  2. `sdd077-video-cover.png`             (1600x900 cover frame)
  3. `sdd077-field-map-overview.png`      (1600x900 full real LAS map + GNSS zones + trajectories)
  4. `sdd077-orin-nx-resource-charts.png` (1600x900 4-panel real Orin NX RSS/CPU/per-task/16GB budget chart)
"""
from __future__ import annotations

import argparse
import array
from functools import lru_cache
import json
import math
from pathlib import Path
import subprocess
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 1600, 900, 20

# Dark telemetry console palette
BG = (12, 18, 28)
PANEL = (20, 30, 44)
PANEL_ALT = (26, 39, 57)
BORDER = (48, 70, 96)
TEXT = (242, 246, 250)
MUTED = (154, 176, 198)
CYAN = (56, 217, 245)       # C++20 edge_realtime / ground-truth trail
MINT = (74, 232, 168)       # RTK_FIXED / PASS / canopy
AMBER = (255, 196, 86)      # Python control-plane / RTK_FLOAT / warnings
CORAL = (255, 108, 92)      # NO_FIX / Obstacles / Emergency Stop
PURPLE = (176, 132, 255)    # Cgroup / Building shadow
WHITE = (255, 255, 255)

FONTS = ("", "")


@lru_cache(maxsize=48)
def get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    path = FONTS[1 if bold else 0]
    return ImageFont.truetype(path, size)


def draw_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, size: int,
              color=TEXT, bold: bool = False, anchor: str = "lt") -> None:
    s = str(text)
    font = get_font(size, bold)
    if "\n" in s:
        draw.multiline_text(xy, s, fill=color, font=font, spacing=4)
    else:
        draw.text(xy, s, fill=color, font=font, anchor=anchor)


def draw_legend(draw: ImageDraw.ImageDraw, x: int, y: int, items: list[tuple[tuple[int, int, int], str]],
                size: int = 11, gap: int = 12) -> None:
    font = get_font(size, False)
    cx = x
    for col, label in items:
        draw.rectangle((cx, y + 2, cx + 9, y + 11), fill=col)
        cx += 13
        draw.text((cx, y), label, fill=TEXT, font=font, anchor="lt")
        bbox = draw.textbbox((cx, y), label, font=font, anchor="lt")
        cx = int(bbox[2]) + gap


def rounded_box(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], fill=PANEL,
                outline=BORDER, radius: int = 12, width: int = 1) -> None:
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


class LasMapCanvas:
    """Pre-renders the real 11.29 GB LAS 2.5D map into a crisp zoomable RGBA basemap."""

    def __init__(self, twin_dir: Path, summary: dict) -> None:
        meta = json.loads((twin_dir / "twin_meta.json").read_text(encoding="utf-8"))
        self.bounds = [float(v) for v in meta["bounds"]]
        self.xmin, self.ymin, self.xmax, self.ymax = self.bounds
        self.w = int(meta["hd_width"])
        self.h = int(meta["hd_height"])
        self.res = float(meta["hd_resolution_m"])
        self.landmarks = summary["real_las_field_import"]["landmarks"]
        wg_path = twin_dir / "walk_graph.json"
        self.walk_graph = json.loads(wg_path.read_text(encoding="utf-8")) if wg_path.is_file() else {"nodes": {}, "edges": []}

        occ = np.frombuffer((twin_dir / "occ_i8.bin").read_bytes(), dtype=np.int8).reshape((self.h, self.w))
        canopy = np.frombuffer((twin_dir / "canopy_u8.bin").read_bytes(), dtype=np.uint8).reshape((self.h, self.w))
        shadow = np.frombuffer((twin_dir / "shadow_u8.bin").read_bytes(), dtype=np.uint8).reshape((self.h, self.w))

        # Focus view window tightly around the active campus operating region (`x in [-50, 35], y in [-10, 62]`)
        # while also keeping a full-field render for the overview chart.
        rgb = np.zeros((self.h, self.w, 3), dtype=np.uint8)
        # Base unknown (-1)
        rgb[:, :] = (22, 31, 44)
        # Free drivable road (0)
        free = occ == 0
        rgb[free] = (54, 71, 90)
        # Overhanging tree canopy (RTK_FLOAT) over free roads -> rich emerald tint
        can_free = free & (canopy > 0) & (shadow == 0)
        rgb[can_free] = (46, 108, 86)
        # Building GNSS shadow (NO_FIX) over free roads -> subtle indigo-amber tint
        sh_free = free & (shadow > 0)
        rgb[sh_free] = (78, 62, 92)
        # Solid obstacles / building walls (100) -> crisp coral/terracotta
        obs = occ > 49
        rgb[obs] = (218, 108, 84)
        # Flip vertically so North (+Y) is UP
        rgb_flip = np.flipud(rgb)
        self.full_img = Image.fromarray(rgb_flip, mode="RGB")

        # Precompute Local Control Costmap (Real LAS Occupancy + 2-tier safety inflation)
        self.occ = occ
        obs_pad = np.pad(obs, 2, mode="constant", constant_values=False)
        infl1 = np.zeros_like(obs)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                infl1 |= obs_pad[2 + dy : 2 + dy + self.h, 2 + dx : 2 + dx + self.w]
        infl2 = np.zeros_like(obs)
        for dy in (-2, -1, 0, 1, 2):
            for dx in (-2, -1, 0, 1, 2):
                if dx * dx + dy * dy <= 5:
                    infl2 |= obs_pad[2 + dy : 2 + dy + self.h, 2 + dx : 2 + dx + self.w]

        local_rgb = np.zeros((self.h, self.w, 3), dtype=np.uint8)
        local_rgb[:, :] = (16, 23, 34)           # unknown (-1)
        local_rgb[free] = (28, 42, 58)           # drivable free cell
        local_rgb[infl2 & (~obs)] = (74, 52, 46) # 0.8 m caution gradient
        local_rgb[infl1 & (~obs)] = (138, 56, 52)# 0.4 m lethal safety inflation
        local_rgb[obs] = (232, 98, 78)           # real LAS wall obstacle
        self.local_costmap_rgb = local_rgb

        # Precompute Heading-Up pixel sampling grid for 292x292 (+/-10.0m) local viewport
        self.local_sz = 292
        self.local_half_m = 10.0
        self.local_scale = self.local_sz / (2.0 * self.local_half_m)
        cx = self.local_sz * 0.5
        cy = self.local_sz * 0.5
        xs = (cx - np.arange(self.local_sz, dtype=np.float32)) / self.local_scale   # +left
        ys = (cy - np.arange(self.local_sz, dtype=np.float32)) / self.local_scale   # +fwd
        self._l_left, self._l_fwd = np.meshgrid(xs, ys)

    def render_local_viewport(self, rec: dict) -> tuple[Image.Image, float | None, int]:
        """Render a 292x292 Heading-Up (+/-10m) local rolling control costmap centered on the robot."""
        sz = self.local_sz
        sc = self.local_scale
        cx, cy = sz * 0.5, sz * 0.5
        wx, wy, wyaw = rec["world"]
        featureless = bool(rec.get("featureless", False))

        if featureless:
            arr = np.full((sz, sz, 3), (26, 44, 54), dtype=np.uint8)
            img = Image.fromarray(arr, mode="RGB")
        else:
            ca, sa = math.cos(wyaw), math.sin(wyaw)
            world_x = wx + self._l_fwd * ca - self._l_left * sa
            world_y = wy + self._l_fwd * sa + self._l_left * ca
            gx = np.floor((world_x - self.xmin) / self.res).astype(np.int32)
            gy = np.floor((world_y - self.ymin) / self.res).astype(np.int32)
            valid = (gx >= 0) & (gx < self.w) & (gy >= 0) & (gy < self.h)
            arr = np.full((sz, sz, 3), (16, 23, 34), dtype=np.uint8)
            arr[valid] = self.local_costmap_rgb[gy[valid], gx[valid]]
            img = Image.fromarray(arr, mode="RGB")

        d = ImageDraw.Draw(img)

        # Subtle Cartesian local metric grid (every 2m) + Polar range rings (3m / 6m / 9m)
        for m in (-8, -6, -4, -2, 2, 4, 6, 8):
            p = cx + m * sc
            d.line([(p, 0), (p, sz)], fill=(36, 52, 68), width=1)
            d.line([(0, p), (sz, p)], fill=(36, 52, 68), width=1)
        for r_m in (3.0, 6.0, 9.0):
            rp = r_m * sc
            d.ellipse((cx - rp, cy - rp, cx + rp, cy + rp), outline=(58, 84, 108), width=1)
            draw_text(d, (cx + 4, cy - rp + 2), f"{int(r_m)}m", 10, color=(122, 152, 178))
        # Forward heading axis line
        d.line([(cx, cy), (cx, 12)], fill=(54, 96, 118), width=1)

        # World -> Heading-Up local pixel helper
        ca, sa = math.cos(wyaw), math.sin(wyaw)
        def to_local_px(px_w: float, py_w: float) -> tuple[float, float]:
            dx, dy = px_w - wx, py_w - wy
            fwd = dx * ca + dy * sa
            left = -dx * sa + dy * ca
            return cx - left * sc, cy - fwd * sc

        # Live LiDAR rays & scan hits + nearest obstacle clearance
        hits = rec.get("scan_hits") or []
        min_clear: float | None = None
        nearest_px: tuple[float, float] | None = None
        for hx, hy in hits:
            dist = math.hypot(hx - wx, hy - wy)
            sx, sy = to_local_px(hx, hy)
            if min_clear is None or dist < min_clear:
                min_clear = dist
                nearest_px = (sx, sy)
            if 0 <= sx <= sz and 0 <= sy <= sz:
                d.line([(cx, cy), (sx, sy)], fill=(48, 116, 132), width=1)
                d.ellipse((sx - 2.5, sy - 2.5, sx + 2.5, sy + 2.5), fill=(255, 224, 108))

        # Nearest obstacle clearance vector
        if min_clear is not None and nearest_px is not None and min_clear <= self.local_half_m:
            nx, ny = nearest_px
            c_col = CORAL if min_clear < 1.2 else (AMBER if min_clear < 2.2 else MINT)
            d.line([(cx, cy), (nx, ny)], fill=c_col, width=2)
            d.ellipse((nx - 4, ny - 4, nx + 4, ny + 4), outline=c_col, width=2)
            mx_l = min(max(26.0, cx + 0.72 * (nx - cx)), sz - 26.0)
            my_l = min(max(14.0, cy + 0.72 * (ny - cy)), sz - 34.0)
            d.rounded_rectangle((mx_l - 22, my_l - 9, mx_l + 22, my_l + 9), radius=4, fill=(12, 18, 28), outline=c_col)
            draw_text(d, (mx_l, my_l), f"{min_clear:.1f}m", 10, color=c_col, bold=True, anchor="mm")

        # Forward 3.0s kinematic rollout trajectory arc (v, w)
        v_cmd = float(rec.get("v", 0.0))
        w_cmd = float(rec.get("w", 0.0))
        if abs(v_cmd) > 0.015:
            arc_pts = [(cx, cy)]
            af, al, ath = 0.0, 0.0, 0.0
            dt = 0.15
            for _ in range(24):
                af += v_cmd * math.cos(ath) * dt
                al += v_cmd * math.sin(ath) * dt
                ath += w_cmd * dt
                arc_pts.append((cx - al * sc, cy - af * sc))
            d.line(arc_pts, fill=MINT, width=3)
            # Endpoint dot
            ex, ey = arc_pts[-1]
            d.ellipse((ex - 3.5, ey - 3.5, ex + 3.5, ey + 3.5), fill=CYAN, outline=WHITE)

        # Robot safety envelope rings (0.45m inscribed + 0.75m caution) & Heading-Up chassis arrow
        sid = rec["stage_id"]
        is_alert = sid in ("task5_nofix_featureless_safety_block", "task6_cpp_gateway_estop_latch")
        env_col = CORAL if is_alert else CYAN
        r_in = 0.45 * sc
        r_caut = 0.85 * sc
        d.ellipse((cx - r_caut, cy - r_caut, cx + r_caut, cy + r_caut), outline=(145, 86, 66) if is_alert else (54, 130, 152), width=1)
        d.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), outline=env_col, width=2)
        d.polygon([(cx, cy - 11), (cx - 7, cy + 8), (cx, cy + 4), (cx + 7, cy + 8)], fill=WHITE, outline=(12, 18, 28))

        # Rotating North (N) compass indicator on outer rim
        r_comp = sz * 0.5 - 15
        ncx = cx - math.cos(wyaw) * r_comp
        ncy = cy - math.sin(wyaw) * r_comp
        d.ellipse((ncx - 9, ncy - 9, ncx + 9, ncy + 9), fill=(18, 30, 46), outline=AMBER, width=1)
        draw_text(d, (ncx, ncy), "N", 10, color=AMBER, bold=True, anchor="mm")

        # Featureless or E-Stop corner badge inside local map
        if featureless:
            d.rounded_rectangle((8, sz - 28, sz - 8, sz - 6), radius=5, fill=(36, 28, 18), outline=AMBER, width=1)
            draw_text(d, (cx, sz - 17), "空旷区无先验墙体特征 (激光 0 击中)", 11, color=AMBER, bold=True, anchor="mm")
        elif sid == "task6_cpp_gateway_estop_latch":
            d.rounded_rectangle((8, sz - 28, sz - 8, sz - 6), radius=5, fill=(58, 22, 22), outline=CORAL, width=1)
            draw_text(d, (cx, sz - 17), "C++20 /stop_cmd_vel 急停锁存 0.00 m/s", 11, color=CORAL, bold=True, anchor="mm")
        else:
            d.rounded_rectangle((8, 8, 108, 27), radius=4, fill=(12, 18, 28), outline=BORDER)
            draw_text(d, (58, 17), "车头朝上 ±10m", 10, color=CYAN, bold=True, anchor="mm")

        return img, min_clear, len(hits)

    def make_viewport(self, box_w: int, box_h: int, view_bounds: tuple[float, float, float, float]):
        vx0, vy0, vx1, vy1 = view_bounds
        # Crop pixel coordinates from full_img (y flipped)
        px0 = max(0, int((vx0 - self.xmin) / self.res))
        px1 = min(self.w, int(math.ceil((vx1 - self.xmin) / self.res)))
        py_top = max(0, self.h - int(math.ceil((vy1 - self.ymin) / self.res)))
        py_bot = min(self.h, self.h - int((vy0 - self.ymin) / self.res))
        crop = self.full_img.crop((px0, py_top, px1, py_bot))
        # Preserve aspect ratio inside (box_w, box_h)
        span_x = (px1 - px0) * self.res
        span_y = (py_bot - py_top) * self.res
        scale = min(box_w / max(1e-3, span_x), box_h / max(1e-3, span_y))
        rw = max(1, int(round(span_x * scale)))
        rh = max(1, int(round(span_y * scale)))
        off_x = (box_w - rw) // 2
        off_y = (box_h - rh) // 2
        bg = Image.new("RGB", (box_w, box_h), (16, 24, 35))
        bg.paste(crop.resize((rw, rh), Image.Resampling.NEAREST), (off_x, off_y))

        real_x0 = self.xmin + px0 * self.res
        real_y1 = self.ymin + (self.h - py_top) * self.res

        def to_px(wx: float, wy: float) -> tuple[float, float]:
            sx = off_x + (wx - real_x0) * scale
            sy = off_y + (real_y1 - wy) * scale
            return sx, sy

        # Draw faint topological walk_graph on static basemap
        d = ImageDraw.Draw(bg)
        nodes = self.walk_graph.get("nodes") or {}
        for edge in self.walk_graph.get("edges") or []:
            u = nodes.get(edge.get("from"))
            v = nodes.get(edge.get("to"))
            if u and v:
                p1, p2 = to_px(u[0], u[1]), to_px(v[0], v[1])
                if (-40 <= p1[0] <= box_w + 40 and -40 <= p2[0] <= box_w + 40):
                    d.line([p1, p2], fill=(76, 108, 134), width=1)
        for pt in nodes.values():
            sx, sy = to_px(pt[0], pt[1])
            if 2 <= sx <= box_w - 2 and 2 <= sy <= box_h - 2:
                d.ellipse((sx - 2, sy - 2, sx + 2, sy + 2), fill=(95, 135, 165))

        # Draw named landmarks
        lm_colors = {
            "plaza.open_square": MINT,
            "avenue.tree_canopy": (110, 245, 160),
            "courtyard.building_gate": CORAL,
            "junction.north_hub": CYAN,
            "station.south_dock": AMBER,
        }
        for key, lm in self.landmarks.items():
            ax, ay = lm["anchor"]
            sx, sy = to_px(ax, ay)
            if not (8 <= sx <= box_w - 8 and 8 <= sy <= box_h - 8):
                continue
            col = lm_colors.get(key, WHITE)
            d.ellipse((sx - 7, sy - 7, sx + 7, sy + 7), fill=(16, 24, 35), outline=col, width=3)
            label = lm["name"]
            tw = len(label) * 14 + 14
            lx = min(max(6, int(sx + 10)), box_w - tw - 6)
            ly = max(6, int(sy - 24))
            d.rounded_rectangle((lx, ly, lx + tw, ly + 22), radius=5, fill=(14, 22, 34), outline=col, width=1)
            draw_text(d, (lx + 6, ly + 3), label, 13, color=WHITE, bold=True)

        # Map legend bar at bottom-left
        d.rounded_rectangle((10, box_h - 38, box_w - 10, box_h - 8), radius=6, fill=(12, 18, 28), outline=BORDER, width=1)
        items = [
            ((54, 71, 90), "开阔道路(RTK_FIXED)"),
            ((46, 108, 86), "树冠林荫(RTK_FLOAT)"),
            ((78, 62, 92), "楼宇阴影(NO_FIX)"),
            ((218, 108, 84), "真实LAS立面墙体"),
            (CYAN, "真值轨迹"),
        ]
        cx = 20
        for col, txt in items:
            d.rectangle((cx, box_h - 28, cx + 12, box_h - 16), fill=col)
            draw_text(d, (cx + 17, box_h - 29), txt, 12, color=MUTED)
            cx += 17 + len(txt) * 10 + 18

        return bg, to_px, scale


def gnss_badge_info(fix_q: int, sats: int, featureless: bool) -> tuple[str, tuple[int, int, int]]:
    if fix_q == 4:
        suffix = " · 无特征开阔场" if featureless else ""
        return f"RTK_FIXED ({sats}星){suffix}", MINT
    if fix_q == 5:
        return f"RTK_FLOAT 树荫降级 ({sats}星)", AMBER
    suffix = " · 无特征双失效" if featureless else " · 楼宇遮挡"
    return f"NO_FIX 无RTK{suffix}", CORAL


def draw_live_chart(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int],
                    hist: list[dict], cur_t: float, max_t: float) -> None:
    x0, y0, x1, y1 = box
    rounded_box(draw, box, fill=PANEL, outline=BORDER, radius=12)
    draw_text(draw, (x0 + 16, y0 + 10), "Orin NX 实时双进程资源消耗曲线 (实测 /proc + cgroup v2)", 16, color=TEXT, bold=True)
    draw_text(draw, (x1 - 16, y0 + 12), "限额: 2.0 核 / 768 MiB / 0 Swap", 13, color=MUTED, anchor="rt")

    # Two side-by-side mini charts inside box: Left = RSS (MiB), Right = CPU (cores)
    mid_x = (x0 + x1) // 2
    # --- Memory Chart ---
    mx0, my0, mx1, my1 = x0 + 46, y0 + 42, mid_x - 18, y1 - 30
    draw.rectangle((mx0, my0, mx1, my1), fill=(14, 22, 34), outline=(38, 56, 78))
    y_max_mem = 180.0
    for gv in (0, 45, 90, 135, 180):
        gy = my1 - (gv / y_max_mem) * (my1 - my0)
        draw.line([(mx0, gy), (mx1, gy)], fill=(28, 42, 58), width=1)
        draw_text(draw, (mx0 - 6, gy), f"{gv}", 11, color=MUTED, anchor="rm")
    draw_text(draw, (mx0 + 6, my0 + 4), "物理内存 RSS (MiB)", 12, color=TEXT, bold=True)

    # --- CPU Chart ---
    cx0, cy0, cx1, cy1 = mid_x + 42, y0 + 42, x1 - 16, y1 - 30
    draw.rectangle((cx0, cy0, cx1, cy1), fill=(14, 22, 34), outline=(38, 56, 78))
    y_max_cpu = 1.0
    for gv in (0.0, 0.25, 0.50, 0.75, 1.0):
        gy = cy1 - (gv / y_max_cpu) * (cy1 - cy0)
        draw.line([(cx0, gy), (cx1, gy)], fill=(28, 42, 58), width=1)
        draw_text(draw, (cx0 - 6, gy), f"{gv:.2f}", 11, color=MUTED, anchor="rm")
    draw_text(draw, (cx0 + 6, cy0 + 4), "CPU 核数占用 (Cores)", 12, color=TEXT, bold=True)

    # Plot curves up to cur_t
    pts = [p for p in hist if p["t_rel_s"] <= cur_t + 0.01]
    span_t = max(10.0, max_t)
    if len(pts) >= 2:
        def _poly(series_key: str, bx0: int, by0: int, bx1: int, by1: int, ymax: float, col, w: int = 2):
            coords = []
            for p in pts:
                px = bx0 + min(1.0, max(0.0, p["t_rel_s"] / span_t)) * (bx1 - bx0)
                py = by1 - min(1.0, max(0.0, float(p[series_key]) / ymax)) * (by1 - by0)
                coords.append((px, py))
            draw.line(coords, fill=col, width=w)

        _poly("cgroup_mem_mb", mx0, my0, mx1, my1, y_max_mem, PURPLE, 1)
        _poly("total_rss_mb", mx0, my0, mx1, my1, y_max_mem, WHITE, 2)
        _poly("embedded_control_plane_rss_mb", mx0, my0, mx1, my1, y_max_mem, AMBER, 2)
        _poly("edge_realtime_rss_mb", mx0, my0, mx1, my1, y_max_mem, CYAN, 2)

        _poly("total_cpu_cores", cx0, cy0, cx1, cy1, y_max_cpu, MINT, 2)
        _poly("embedded_control_plane_cpu_cores", cx0, cy0, cx1, cy1, y_max_cpu, AMBER, 1)
        _poly("edge_realtime_cpu_cores", cx0, cy0, cx1, cy1, y_max_cpu, CYAN, 1)

    # Legends below mini charts (color-coded swatches)
    draw_legend(draw, mx0, y1 - 22, [
        (CYAN, "C++实时"),
        (AMBER, "Python编排"),
        (WHITE, "双进程总计"),
        (PURPLE, "容器cgroup"),
    ], size=11, gap=10)
    draw_legend(draw, cx0, y1 - 22, [
        (MINT, "总CPU(均0.34核)"),
        (AMBER, "Python控制面"),
        (CYAN, "C++实时核"),
    ], size=11, gap=10)


def draw_task_scorecard(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int],
                        per_task: list[dict], active_stage_id: str, completed_ids: set[str]) -> None:
    x0, y0, x1, y1 = box
    rounded_box(draw, box, fill=PANEL, outline=BORDER, radius=12)
    draw_text(draw, (x0 + 16, y0 + 10), "全场景 7 项实验任务实时进度与单任务消耗 (全程 LLM 调用 = 0 次)", 15, color=TEXT, bold=True)

    headers = [("任务", x0 + 16), ("工况 / RTK 状态", x0 + 240), ("耗时", x0 + 495), ("内存峰", x0 + 565), ("CPU均", x0 + 640), ("状态", x0 + 710)]
    hy = y0 + 36
    for htxt, hx in headers:
        draw_text(draw, (hx, hy), htxt, 12, color=MUTED, bold=True)
    draw.line([(x0 + 12, hy + 18), (x1 - 12, hy + 18)], fill=BORDER, width=1)

    short_names = {
        "task0_las_compile": "T0 外场LAS流式建图",
        "task1_outdoor_multistop_tour": "T1 室外三态多站巡航",
        "task2_indoor_nofix_zero_motion_reloc": "T2 室内无RTK零位移重定位",
        "task3_indoor_to_outdoor_rtk_nav": "T3 室内→室外切帧返程",
        "task4_barren_open_rtk_active_bootstrap": "T4 无特征开阔场RTK微动",
        "task5_nofix_featureless_safety_block": "T5 双失效安全边界拦截",
        "task6_cpp_gateway_estop_latch": "T6 C++网关急停锁存",
    }
    short_rtk = {
        "task0_las_compile": "11.29GB / 3.32亿点",
        "task1_outdoor_multistop_tour": "RTK_FIX→FLOAT→NO_FIX",
        "task2_indoor_nofix_zero_motion_reloc": "NO_FIX 纯激光结构锁定",
        "task3_indoor_to_outdoor_rtk_nav": "NO_FIX → RTK_FIXED",
        "task4_barren_open_rtk_active_bootstrap": "RTK_FIXED 无墙短基线",
        "task5_nofix_featureless_safety_block": "NO_FIX + 无特征对照",
        "task6_cpp_gateway_estop_latch": "/stop_cmd_vel 硬件级",
    }

    ry = hy + 24
    row_h = 26
    for item in per_task:
        tid = item["task_id"]
        is_act = tid == active_stage_id
        is_done = tid in completed_ids or tid == "task0_las_compile"
        if is_act:
            draw.rounded_rectangle((x0 + 10, ry - 3, x1 - 10, ry + row_h - 5), radius=5, fill=(30, 50, 74))
        name_col = CYAN if is_act else (TEXT if is_done else MUTED)
        draw_text(draw, (x0 + 16, ry), short_names.get(tid, tid), 13, color=name_col, bold=is_act)
        draw_text(draw, (x0 + 240, ry), short_rtk.get(tid, ""), 12, color=TEXT if (is_act or is_done) else MUTED)
        if is_done:
            draw_text(draw, (x0 + 495, ry), f"{item['elapsed_s']:.1f}s", 12, color=TEXT)
            res = item.get("resources") or {}
            if "total_rss_mb" in res:
                draw_text(draw, (x0 + 565, ry), f"{res['total_rss_mb']['peak']:.1f}M", 12, color=AMBER)
                draw_text(draw, (x0 + 640, ry), f"{res['total_cpu_cores']['mean']:.2f}核", 12, color=MINT)
            else:
                draw_text(draw, (x0 + 565, ry), f"+{res.get('cgroup_delta_mb', 0):.0f}M", 12, color=AMBER)
                draw_text(draw, (x0 + 640, ry), "流式", 12, color=MINT)
            st_txt = "拦截OK" if item["state"] == "BLOCKED" else "PASS"
            draw_text(draw, (x0 + 710, ry), st_txt, 12, color=MINT, bold=True)
        elif is_act:
            draw_text(draw, (x0 + 495, ry), "运行中", 12, color=CYAN)
            draw_text(draw, (x0 + 710, ry), "RUN", 12, color=CYAN, bold=True)
        else:
            draw_text(draw, (x0 + 710, ry), "WAIT", 12, color=(95, 112, 130))
        ry += row_h


def draw_local_control_panel(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: tuple[int, int, int, int],
    las_map: LasMapCanvas,
    rec: dict,
) -> None:
    x0, y0, x1, y1 = box
    rounded_box(draw, box, fill=PANEL, outline=CYAN, radius=12, width=2)
    draw_text(draw, (x0 + 14, y0 + 9), "局部控制地图（控制核心 · 车体中心 ±10m 滚动代价栅格）", 15, color=CYAN, bold=True)
    draw_text(draw, (x1 - 14, y0 + 11), "5 Hz BIN/SHM 零拷贝 · 20 Hz 限幅控车", 12, color=MINT, anchor="rt")

    # Left: 292x292 Heading-Up Local Costmap
    local_img, min_clear, hit_cnt = las_map.render_local_viewport(rec)
    lx0, ly0 = x0 + 14, y0 + 36
    canvas.paste(local_img, (lx0, ly0))
    draw.rectangle((lx0, ly0, lx0 + las_map.local_sz, ly0 + las_map.local_sz), outline=BORDER, width=2)

    # Right inside Local Panel: Control Core Telemetry (`x in [x0+318, x1-14]`)
    tx0, tx1 = x0 + 318, x1 - 14
    card_w = (tx1 - tx0 - 16) // 3
    v_cmd = float(rec.get("v", 0.0))
    w_cmd = float(rec.get("w", 0.0))

    if min_clear is None:
        clr_val, clr_sub, clr_col = "> 15.0 m", "开阔无障碍", AMBER if rec.get("featureless") else MINT
    else:
        clr_val = f"{min_clear:.2f} m"
        if min_clear < 1.2:
            clr_sub, clr_col = "近距避障警戒", CORAL
        elif min_clear < 2.2:
            clr_sub, clr_col = "连廊近壁控速", AMBER
        else:
            clr_sub, clr_col = "安全净距充足", MINT

    feat_val = f"{hit_cnt} 点"
    feat_sub = "无先验墙体特征" if rec.get("featureless") else ("墙体锚点丰富" if hit_cnt >= 30 else "稀疏边界特征")
    feat_col = AMBER if rec.get("featureless") else CYAN

    mini_cards = [
        ("最近障碍净距", clr_val, clr_sub, clr_col),
        ("局部激光特征", feat_val, feat_sub, feat_col),
        ("实时控车指令", f"{v_cmd:.2f} m/s", f"ω = {w_cmd:+.2f} rad/s", MINT if abs(v_cmd) > 0.01 else WHITE),
    ]
    for i, (lbl, val, sub, col) in enumerate(mini_cards):
        cx0 = tx0 + i * (card_w + 8)
        rounded_box(draw, (cx0, ly0, cx0 + card_w, ly0 + 74), fill=PANEL_ALT, outline=BORDER, radius=8)
        draw_text(draw, (cx0 + 10, ly0 + 7), lbl, 11, color=MUTED)
        draw_text(draw, (cx0 + 10, ly0 + 25), val, 18, color=col, bold=True)
        draw_text(draw, (cx0 + 10, ly0 + 51), sub, 11, color=TEXT)

    # Middle Box: Kinematic Clamp & Control Core Guard State (`y in [ly0+84, ly0+214]`)
    gy0, gy1 = ly0 + 84, ly0 + 216
    rounded_box(draw, (tx0, gy0, tx1, gy1), fill=PANEL_ALT, outline=BORDER, radius=8)

    sid = rec["stage_id"]
    fix_q = rec["gnss"][0]
    if sid == "task6_cpp_gateway_estop_latch":
        g_txt, g_col = "安全门控：C++20 /stop_cmd_vel 硬件级急停锁存 (0.00 m/s)", CORAL
    elif sid == "task5_nofix_featureless_safety_block":
        g_txt, g_col = "安全门控：NO_FIX + 无特征双失效 → 零误动作安全拦截", CORAL
    elif sid == "task4_barren_open_rtk_active_bootstrap":
        g_txt, g_col = "控制核心：单天线 RTK 短基线主动微动（规划无障碍 1m 航向解算）", AMBER
    elif sid == "task2_indoor_nofix_zero_motion_reloc":
        g_txt, g_col = "控制核心：建筑连廊 NO_FIX → 纯激光先验零位移锁定", CYAN
    elif fix_q == 0:
        g_txt, g_col = "控制核心：INDOOR_ODOM_HOLD + 局部占据安全包络实时避障", PURPLE
    elif fix_q == 5:
        g_txt, g_col = "控制核心：RTK_FLOAT 林荫多径门控 + 局部滚动栅格平滑巡航", AMBER
    else:
        g_txt, g_col = "控制核心：轮式运动学限幅 + 5 Hz 二进制局部栅格实时控车", MINT
    draw_text(draw, (tx0 + 10, gy0 + 8), g_txt, 12, color=g_col, bold=True)

    # Linear velocity bar (0 .. 0.45 m/s)
    bx0, bx1 = tx0 + 86, tx1 - 74
    draw_text(draw, (tx0 + 10, gy0 + 36), "线速度限幅", 11, color=MUTED)
    draw.rounded_rectangle((bx0, gy0 + 38, bx1, gy0 + 50), radius=4, fill=(16, 24, 36), outline=BORDER)
    v_frac = min(1.0, max(0.0, abs(v_cmd) / 0.45))
    if v_frac > 0.01:
        draw.rounded_rectangle((bx0, gy0 + 38, bx0 + max(6, int((bx1 - bx0) * v_frac)), gy0 + 50), radius=4, fill=MINT)
    draw_text(draw, (bx1 + 8, gy0 + 36), f"{v_cmd:.2f}/0.45", 11, color=TEXT)

    # Angular velocity centered bar (-0.8 .. +0.8 rad/s)
    draw_text(draw, (tx0 + 10, gy0 + 62), "角速度转向", 11, color=MUTED)
    draw.rounded_rectangle((bx0, gy0 + 64, bx1, gy0 + 76), radius=4, fill=(16, 24, 36), outline=BORDER)
    mid_b = (bx0 + bx1) // 2
    draw.line([(mid_b, gy0 + 62), (mid_b, gy0 + 78)], fill=MUTED, width=1)
    w_frac = max(-1.0, min(1.0, w_cmd / 0.80))
    if abs(w_frac) > 0.02:
        wx_end = mid_b + int((bx1 - bx0) * 0.5 * w_frac)
        draw.rectangle((min(mid_b, wx_end), gy0 + 65, max(mid_b, wx_end), gy0 + 75), fill=CYAN)
    draw_text(draw, (bx1 + 8, gy0 + 62), f"{w_cmd:+.2f} r/s", 11, color=TEXT)

    yaw_deg = math.degrees(rec["world"][2])
    draw_text(draw, (tx0 + 10, gy0 + 90), f"坐标链: map → odom → base_foot (航向 {yaw_deg:+.1f}°)   |   分辨率: 0.4 m/格", 11, color=MUTED)
    draw_text(draw, (tx0 + 10, gy0 + 110), "内核管线: /scan → edge_perception_cpp → rolling_map(BIN) → edge_gateway", 11, color=(135, 168, 198))

    # Bottom Box: Local Costmap Legend (`y in [ly0+226, ly0+292]`)
    lg0, lg1 = ly0 + 226, ly0 + 292
    rounded_box(draw, (tx0, lg0, tx1, lg1), fill=(14, 21, 32), outline=BORDER, radius=8)
    draw_text(draw, (tx0 + 10, lg0 + 6), "局部控制地图图例（实采 LAS 墙体 + 实时激光 + 运动学推演）", 11, color=MUTED, bold=True)
    draw_legend(draw, tx0 + 10, lg0 + 26, [
        ((232, 98, 78), "占据墙体"),
        ((138, 56, 52), "0.4m 安全膨胀"),
        ((74, 52, 46), "0.8m 预警梯度"),
    ], size=11, gap=14)
    draw_legend(draw, tx0 + 10, lg0 + 46, [
        ((255, 224, 108), "实时激光击中"),
        (MINT, "3s 预测控车弧"),
        (CYAN, "车体安全包络"),
    ], size=11, gap=14)


def render_frame(
    las_map: LasMapCanvas,
    map_bg: Image.Image,
    to_px,
    global_scale: float,
    rec: dict,
    trail_pts: list[tuple[float, float]],
    summary: dict,
    hist: list[dict],
    max_t: float,
    completed_ids: set[str],
    stage_elapsed_s: float,
) -> Image.Image:
    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)

    # Top Header Bar
    d.rectangle((0, 0, W, 62), fill=(15, 24, 38))
    d.line([(0, 62), (W, 62)], fill=BORDER, width=2)
    draw_text(d, (24, 12), "EDGE-AGENT-ROS  ·  Jetson Orin NX 双容器极致收敛 × 真实外场 11.29 GB LAS 闭环实验", 22, color=WHITE, bold=True)
    draw_text(d, (24, 40), "真实外场扫描 3.32 亿点 | 全局宏观地图 + 车体中心局部控制地图 | 严格限额 2.0 CPU / 768 MiB / 0 Swap | 严格 2 进程", 13, color=MUTED)
    draw_text(d, (W - 24, 16), f"实验时钟  T = {rec['t_rel_s']:6.1f} s", 20, color=CYAN, bold=True, anchor="rt")
    draw_text(d, (W - 24, 42), f"当前阶段用时: {stage_elapsed_s:.1f} s", 13, color=MUTED, anchor="rt")

    # Top-Left Global Map Card (`760 x 452`, y in [78, 530])
    # Top 62px = dedicated GNSS/RTK status header (zero overlap with landmarks!);
    # Bottom 388px = hardware-clipped real-LAS global map viewport (`756 x 386`).
    gx_box, gy_box, gw_box, gh_box = 20, 78, 760, 452
    rounded_box(d, (gx_box, gy_box, gx_box + gw_box, gy_box + gh_box), fill=PANEL, outline=BORDER, radius=12, width=2)

    fix_q, sats, hdop = rec["gnss"]
    gnss_txt, gnss_col = gnss_badge_info(fix_q, sats, rec.get("featureless", False))
    d.rounded_rectangle((gx_box + 10, gy_box + 8, gx_box + 474, gy_box + 56), radius=8, fill=(12, 18, 28), outline=gnss_col, width=2)
    draw_text(d, (gx_box + 20, gy_box + 13), f"GNSS/RTK: {gnss_txt}", 14, color=gnss_col, bold=True)
    draw_text(d, (gx_box + 20, gy_box + 34), f"定位: {rec['loc_mode']}  |  重定位: {rec['reloc_method'] or '待收敛'}", 11, color=TEXT)
    draw_text(d, (gx_box + gw_box - 14, gy_box + 14), "全局真实外场地图 (11.29 GB LAS)", 14, color=WHITE, bold=True, anchor="rt")
    draw_text(d, (gx_box + gw_box - 14, gy_box + 36), "青色旋转框 = 下方 ±10m 局部控制地图", 11, color=CYAN, anchor="rt")

    mx, my, mw, mh = gx_box + 2, gy_box + 62, gw_box - 4, gh_box - 64
    g_img = map_bg.copy()
    gd = ImageDraw.Draw(g_img)

    # Draw world trajectory trail (clipped inside g_img)
    if len(trail_pts) >= 2:
        screen_trail = [to_px(px, py) for px, py in trail_pts]
        gd.line(screen_trail, fill=CYAN, width=3)

    # Draw live LiDAR scan hits on global map (clipped inside g_img)
    wx, wy, wyaw = rec["world"]
    rx, ry = to_px(wx, wy)
    for hx, hy in rec.get("scan_hits") or []:
        sx, sy = to_px(hx, hy)
        if 2 <= sx <= mw - 2 and 2 <= sy <= mh - 36:
            gd.line([(rx, ry), (sx, sy)], fill=(45, 95, 118), width=1)
            gd.ellipse((sx - 1.8, sy - 1.8, sx + 1.8, sy + 1.8), fill=(255, 224, 120))

    # Draw rotating +/-10m Local Control Map ROI box on Global Map (100% clipped inside g_img!)
    ca, sa = math.cos(wyaw), math.sin(wyaw)
    roi_corners = []
    for df, dl in ((10.0, 10.0), (10.0, -10.0), (-10.0, -10.0), (-10.0, 10.0)):
        cwx = wx + df * ca - dl * sa
        cwy = wy + df * sa + dl * ca
        roi_corners.append(to_px(cwx, cwy))
    gd.polygon(roi_corners, outline=CYAN)
    gd.line([roi_corners[0], roi_corners[1]], fill=MINT, width=2)

    # Draw estimated map pose halo (if aligned)
    if rec.get("est_map"):
        ex, ey = rec["est_map"]
        esx, esy = to_px(ex, ey)
        gd.ellipse((esx - 8, esy - 8, esx + 8, esy + 8), outline=MINT, width=2)

    # Draw robot chassis triangle arrow (ground truth)
    arrow_len = 10.0
    p_tip = (rx + arrow_len * math.cos(wyaw), ry - arrow_len * math.sin(wyaw))
    p_l = (rx + 7.0 * math.cos(wyaw + 2.4), ry - 7.0 * math.sin(wyaw + 2.4))
    p_r = (rx + 7.0 * math.cos(wyaw - 2.4), ry - 7.0 * math.sin(wyaw - 2.4))
    gd.polygon([p_tip, p_l, p_r], fill=WHITE, outline=(12, 18, 28))

    # Active disturbance / milestone banner across global map top-center
    if rec.get("banner"):
        btxt = rec["banner"]
        gd.rounded_rectangle((12, 8, mw - 12, 42), radius=8, fill=(58, 34, 24), outline=AMBER, width=2)
        draw_text(gd, (mw // 2, 25), btxt, 15, color=AMBER, bold=True, anchor="mm")

    canvas.paste(g_img, (mx, my))
    d.line([(gx_box + 2, my), (gx_box + gw_box - 2, my)], fill=BORDER, width=1)

    # Bottom-Left Local Control Map Panel (`760 x 340`, y in [542, 882])
    draw_local_control_panel(canvas, d, (20, 542, 780, 882), las_map, rec)

    # Right Side Column (`x in [800, 1580]`)
    rx0, rx1 = 800, 1580

    # Panel 1: Live Mission, Kinematics & Resource KPIs (`y in [78, 314]`)
    rounded_box(d, (rx0, 78, rx1, 314), fill=PANEL, outline=BORDER, radius=12)
    draw_text(d, (rx0 + 16, 88), rec["stage_label"], 18, color=CYAN, bold=True)
    cmd_disp = f"自然语言/控制指令：「{rec['command_text']}」" if rec["command_text"] else "系统就绪"
    draw_text(d, (rx0 + 16, 118), cmd_disp, 15, color=WHITE, bold=True)
    draw_text(d, (rx0 + 16, 144), f"执行引擎: {rec['provider']}   |   确定性优先(SDD-074) · LLM 调用: 0 次", 13, color=MINT)

    # 4 KPI Cards inside Panel 1
    kpis = [
        ("C++20 实时容器", f"{rec['rt_rss_mb']:.1f} MiB", f"CPU {rec['rt_cpu']:.2f} 核", CYAN),
        ("Python 编排容器", f"{rec['cp_rss_mb']:.1f} MiB", f"CPU {rec['cp_cpu']:.2f} 核", AMBER),
        ("双进程合计 RSS", f"{rec['tot_rss_mb']:.1f} MiB", f"总CPU {rec['tot_cpu']:.2f} 核", WHITE),
        ("底盘速度 / 里程", f"{rec['v']:.2f} m/s", f"本段 {rec['dist_m']:.1f} m", MINT),
    ]
    kw = 180
    for idx, (k_lbl, k_val, k_sub, k_col) in enumerate(kpis):
        kx0 = rx0 + 16 + idx * (kw + 10)
        rounded_box(d, (kx0, 172, kx0 + kw, 256), fill=PANEL_ALT, outline=BORDER, radius=8)
        draw_text(d, (kx0 + 12, 180), k_lbl, 12, color=MUTED)
        draw_text(d, (kx0 + 12, 200), k_val, 22, color=k_col, bold=True)
        draw_text(d, (kx0 + 12, 232), k_sub, 12, color=TEXT)

    # World Pose & Resilience counters line
    err_txt = "—"
    if rec.get("est_map"):
        em = rec["est_map"]
        err_txt = f"{math.hypot(em[0] - wx, em[1] - wy):.3f} m"
    draw_text(
        d,
        (rx0 + 16, 270),
        f"世界真值: ({wx:.2f}, {wy:.2f}) m   估计误差: {err_txt}   |   多径剔除: {rec['outliers_rejected']} 次   LIVO跳变桥接: {rec['degeneration_events']} 次",
        13,
        color=MUTED,
    )
    draw_text(
        d,
        (rx0 + 16, 290),
        f"容器总 cgroup 内存: {rec['cg_mb']:.1f} / 768.0 MiB   |   容器内总进程数: {rec['pids']} (含模拟器；自治栈严格 2 进程)",
        12,
        color=PURPLE,
    )

    # Panel 2: Live Memory & CPU Curves (`y in [328, 594]`)
    draw_live_chart(d, (rx0, 328, rx1, 594), hist, rec["t_rel_s"], max_t)

    # Panel 3: 7-Task Scorecard (`y in [608, 882]`)
    draw_task_scorecard(d, (rx0, 608, rx1, 882), summary["per_task_telemetry"], rec["stage_id"], completed_ids)

    return canvas


def render_title_card(title: str, subtitle: str, bullets: list[str], accent=CYAN) -> Image.Image:
    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)
    rounded_box(d, (120, 140, W - 120, H - 140), fill=PANEL, outline=accent, radius=18, width=3)
    draw_text(d, (W // 2, 220), "EDGE-AGENT-ROS  ·  SDD-077 真实外场全场景实验实录", 22, color=accent, bold=True, anchor="mm")
    draw_text(d, (W // 2, 300), title, 40, color=WHITE, bold=True, anchor="mm")
    draw_text(d, (W // 2, 360), subtitle, 22, color=MUTED, anchor="mm")
    d.line([(240, 405), (W - 240, 405)], fill=BORDER, width=2)
    by = 445
    for b in bullets:
        draw_text(d, (250, by), f"•  {b}", 22, color=TEXT)
        by += 48
    return canvas


def render_overview_map_png(las_map: LasMapCanvas, timeline: list[dict], summary: dict, out_path: Path) -> None:
    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)
    draw_text(d, (28, 18), "真实外场 11.29 GB LAS 扫描模型 · GNSS/RTK 遮挡分布与全场景实走轨迹总览", 26, color=WHITE, bold=True)
    draw_text(d, (28, 52), "数据来源: 0.las..3.las (332,019,490 点, WGS84 120°E → ENU) | 71 拓扑路网节点 / 218 边 | 11,637 树荫格 / 35,505 楼宇阴影格", 14, color=MUTED)

    bg, to_px, _ = las_map.make_viewport(1080, 780, (-45.0, -5.0, 32.0, 62.0))
    mx, my = 28, 88
    canvas.paste(bg, (mx, my))
    d.rectangle((mx, my, mx + 1080, my + 780), outline=BORDER, width=2)

    # Plot trajectories by task
    stage_colors = {
        "task1_outdoor_multistop_tour": CYAN,
        "task3_indoor_to_outdoor_rtk_nav": MINT,
        "task4_barren_open_rtk_active_bootstrap": AMBER,
    }
    by_stage: dict[str, list[tuple[float, float]]] = {}
    for rec in timeline:
        sid = rec["stage_id"]
        if sid in stage_colors:
            by_stage.setdefault(sid, []).append((rec["world"][0], rec["world"][1]))
    for sid, pts in by_stage.items():
        if len(pts) >= 2:
            s_pts = [(mx + to_px(px, py)[0], my + to_px(px, py)[1]) for px, py in pts]
            d.line(s_pts, fill=stage_colors[sid], width=4)

    # Right summary card
    rx0, rx1 = 1130, 1572
    rounded_box(d, (rx0, 88, rx1, 868), fill=PANEL, outline=BORDER, radius=14)
    draw_text(d, (rx0 + 20, 108), "轨迹与实测精度汇总", 20, color=WHITE, bold=True)
    legend_rows = [
        (CYAN, "任务1: 室外广场→林荫道→建筑连廊", f"行驶 {summary['scenario_a_open_plaza_bootstrap_and_tour']['distance_m']}m | 误差 {summary['scenario_a_open_plaza_bootstrap_and_tour']['stop1_canopy_avenue_error_m']}m / {summary['scenario_a_open_plaza_bootstrap_and_tour']['stop2_building_gate_error_m']}m"),
        (CORAL, "任务2: 无RTK建筑连廊零位移重定位", f"位移 {summary['scenario_b_zero_motion_cpp_scan_reloc_and_nav']['reloc_chassis_displacement_m']}m | 误差 {summary['scenario_b_zero_motion_cpp_scan_reloc_and_nav']['reloc_position_error_m']}m"),
        (MINT, "任务3: 室内遮挡→室外RTK返程导航", f"行驶 {summary['scenario_b_zero_motion_cpp_scan_reloc_and_nav']['nav_distance_m']}m | 误差 {summary['scenario_b_zero_motion_cpp_scan_reloc_and_nav']['plaza_arrival_error_m']}m"),
        (AMBER, "任务4: 无特征场单天线RTK主动微动", f"微动 {summary['scenario_d_barren_open_rtk_active_bootstrap']['bootstrap_displacement_m']}m | 误差 {summary['scenario_d_barren_open_rtk_active_bootstrap']['position_error_m']}m"),
        (PURPLE, "任务5: 无RTK+无特征安全边界拦截", f"终态 {summary['scenario_e_nofix_featureless_safety_block']['task_state']} | 位移 {summary['scenario_e_nofix_featureless_safety_block']['chassis_displacement_m']}m"),
        (WHITE, "任务6: C++网关 /stop_cmd_vel 急停", f"锁存线速度 {summary['scenario_c_cpp_gateway_estop_latch']['latched_cmd_vel_mps']} m/s"),
    ]
    ly = 152
    for col, t1, t2 in legend_rows:
        rounded_box(d, (rx0 + 16, ly, rx1 - 16, ly + 82), fill=PANEL_ALT, outline=col, radius=8)
        d.rectangle((rx0 + 26, ly + 14, rx0 + 36, ly + 30), fill=col)
        draw_text(d, (rx0 + 46, ly + 12), t1, 14, color=WHITE, bold=True)
        draw_text(d, (rx0 + 26, ly + 44), t2, 13, color=MUTED)
        ly += 94

    tel = summary["orin_nx_consolidated_telemetry"]
    tot_gib = tel["total_services_peak_rss_mb"] / 1024.0
    rounded_box(d, (rx0 + 16, 725, rx1 - 16, 850), fill=(16, 36, 48), outline=CYAN, radius=10, width=2)
    draw_text(d, (rx0 + 28, 738), "Orin NX 双进程全栈实测总开销", 16, color=CYAN, bold=True)
    draw_text(d, (rx0 + 28, 768), f"C++实时核: {tel['per_service_peak_rss_mb']['edge_realtime']:.2f} MiB  |  Python控制面: {tel['per_service_peak_rss_mb']['embedded_control_plane']:.2f} MiB", 13, color=WHITE)
    draw_text(d, (rx0 + 28, 794), f"全栈合计峰值 RSS: {tel['total_services_peak_rss_mb']:.2f} MiB (仅 {tot_gib:.2f} GiB!)", 14, color=MINT, bold=True)
    draw_text(d, (rx0 + 28, 820), f"均值 CPU: {tel['mean_services_cpu_cores']:.3f} 核  |  50Hz 位姿 p95: {tel['framerates']['tracking_pose_50hz']['p95_dt_ms']:.2f} ms", 13, color=AMBER)

    canvas.save(out_path)


def render_resource_charts_png(summary: dict, out_path: Path) -> None:
    canvas = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(canvas)
    tel = summary["orin_nx_consolidated_telemetry"]
    hist = tel.get("resource_timeline_1hz") or []
    per_task = summary["per_task_telemetry"]
    max_t = max((p["t_rel_s"] for p in hist), default=100.0)

    draw_text(d, (28, 16), "Jetson Orin NX 双容器架构全周期资源开销实测报告 (1 Hz /proc + cgroup v2 连续采样)", 24, color=WHITE, bold=True)
    draw_text(d, (28, 48), f"采样数: {len(hist)} 秒  |  严格限额: 2.0 CPU / 768 MiB / 0 Swap  |  全栈峰值 RSS: {tel['total_services_peak_rss_mb']:.2f} MiB  |  均值 CPU: {tel['mean_services_cpu_cores']:.3f} 核", 14, color=MUTED)

    # Panel 1 (Top-Left): Memory Timeline
    p1 = (24, 78, 788, 466)
    rounded_box(d, p1, fill=PANEL, outline=BORDER, radius=12)
    draw_text(d, (42, 92), "1. 物理内存 RSS 随任务演化曲线 (MiB)", 17, color=WHITE, bold=True)
    gx0, gy0, gx1, gy1 = 84, 130, 766, 420
    d.rectangle((gx0, gy0, gx1, gy1), fill=(14, 22, 34), outline=(42, 60, 82))
    ymax_m = 180.0
    for gv in (0, 30, 60, 90, 120, 150, 180):
        gy = gy1 - (gv / ymax_m) * (gy1 - gy0)
        d.line([(gx0, gy), (gx1, gy)], fill=(28, 42, 58))
        draw_text(d, (gx0 - 8, gy), f"{gv}", 12, color=MUTED, anchor="rm")
    if len(hist) >= 2:
        # Stage vertical bands
        prev_st = None
        for p in hist:
            if p["stage_id"] != prev_st:
                px = gx0 + (p["t_rel_s"] / max(1.0, max_t)) * (gx1 - gx0)
                d.line([(px, gy0), (px, gy1)], fill=(45, 62, 85), width=1)
                prev_st = p["stage_id"]
        for key, col, w in (
            ("cgroup_mem_mb", PURPLE, 2),
            ("total_rss_mb", WHITE, 3),
            ("embedded_control_plane_rss_mb", AMBER, 2),
            ("edge_realtime_rss_mb", CYAN, 3),
        ):
            coords = [(gx0 + (p["t_rel_s"] / max(1.0, max_t)) * (gx1 - gx0),
                       gy1 - min(1.0, float(p[key]) / ymax_m) * (gy1 - gy0)) for p in hist]
            d.line(coords, fill=col, width=w)
    draw_legend(d, gx0, 434, [
        (CYAN, f"C++实时(峰 {tel['per_service_peak_rss_mb']['edge_realtime']:.1f}M)"),
        (AMBER, f"Python控制面(峰 {tel['per_service_peak_rss_mb']['embedded_control_plane']:.1f}M)"),
        (WHITE, f"双进程总计(峰 {tel['total_services_peak_rss_mb']:.1f}M)"),
        (PURPLE, f"容器cgroup(峰 {tel['cgroup_container_peak_mem_mb']:.1f}M)"),
    ], size=12, gap=12)

    # Panel 2 (Top-Right): CPU Timeline
    p2 = (812, 78, 1576, 466)
    rounded_box(d, p2, fill=PANEL, outline=BORDER, radius=12)
    draw_text(d, (830, 92), "2. CPU 核数消耗随任务演化曲线 (Cores)", 17, color=WHITE, bold=True)
    cx0, cy0, cx1, cy1 = 872, 130, 1554, 420
    d.rectangle((cx0, cy0, cx1, cy1), fill=(14, 22, 34), outline=(42, 60, 82))
    ymax_c = 1.0
    for gv in (0.0, 0.2, 0.4, 0.6, 0.8, 1.0):
        gy = cy1 - (gv / ymax_c) * (cy1 - cy0)
        d.line([(cx0, gy), (cx1, gy)], fill=(28, 42, 58))
        draw_text(d, (cx0 - 8, gy), f"{gv:.1f}", 12, color=MUTED, anchor="rm")
    if len(hist) >= 2:
        for key, col, w in (
            ("total_cpu_cores", MINT, 3),
            ("embedded_control_plane_cpu_cores", AMBER, 2),
            ("edge_realtime_cpu_cores", CYAN, 2),
        ):
            coords = [(cx0 + (p["t_rel_s"] / max(1.0, max_t)) * (cx1 - cx0),
                       cy1 - min(1.0, float(p[key]) / ymax_c) * (cy1 - cy0)) for p in hist]
            d.line(coords, fill=col, width=w)
    draw_legend(d, cx0, 434, [
        (MINT, f"双进程总CPU(均 {tel['mean_services_cpu_cores']:.3f} / 峰 {tel['peak_services_cpu_cores']:.3f} 核)"),
        (AMBER, "Python控制面"),
        (CYAN, "C++实时核(50+10+20Hz)"),
    ], size=12, gap=14)

    # Panel 3 (Bottom-Left): Per-Task Duration & Resource Bars
    p3 = (24, 486, 788, 876)
    rounded_box(d, p3, fill=PANEL, outline=BORDER, radius=12)
    draw_text(d, (42, 500), "3. 各独立任务实测耗时、峰值内存与均值 CPU 对比", 17, color=WHITE, bold=True)
    draw_legend(d, 500, 504, [(CYAN, "C++ 实时核 RSS"), (AMBER, "Python 控制面 RSS")], size=12, gap=12)
    ry = 540
    bar_labels = [
        ("T1 室外三态巡航", "task1_outdoor_multistop_tour"),
        ("T2 室内无RTK重定位", "task2_indoor_nofix_zero_motion_reloc"),
        ("T3 室内→室外返程", "task3_indoor_to_outdoor_rtk_nav"),
        ("T4 无特征RTK微动", "task4_barren_open_rtk_active_bootstrap"),
        ("T5 双失效安全拦截", "task5_nofix_featureless_safety_block"),
        ("T6 C++急停锁存", "task6_cpp_gateway_estop_latch"),
    ]
    by_id = {it["task_id"]: it for it in per_task}
    for lbl, tid in bar_labels:
        it = by_id[tid]
        res = it["resources"]
        rt_m = res["edge_realtime_rss_mb"]["peak"]
        cp_m = res["embedded_control_plane_rss_mb"]["peak"]
        cpu_m = res["total_cpu_cores"]["mean"]
        draw_text(d, (42, ry + 4), lbl, 13, color=TEXT, bold=True)
        bx0 = 196
        scale_m = 2.6  # px per MiB
        w_rt = int(rt_m * scale_m)
        w_cp = int(cp_m * scale_m)
        d.rounded_rectangle((bx0, ry + 2, bx0 + w_rt, ry + 26), radius=4, fill=CYAN)
        d.rounded_rectangle((bx0 + w_rt + 2, ry + 2, bx0 + w_rt + 2 + w_cp, ry + 26), radius=4, fill=AMBER)
        draw_text(d, (bx0 + w_rt + w_cp + 12, ry + 5), f"{rt_m + cp_m:.1f} MiB | {cpu_m:.2f} 核 | {it['elapsed_s']:.1f}s", 13, color=WHITE)
        ry += 52
    tot_gib = round(tel["total_services_peak_rss_mb"] / 1024.0, 2)
    draw_text(d, (42, 850), f"说明: 7 项任务全周期内存稳定在 126–{tel['total_services_peak_rss_mb']:.1f} MiB ({tot_gib:.2f} GiB)，均值 CPU 0.31–0.35 核，全程 LLM = 0", 12, color=MUTED)

    # Panel 4 (Bottom-Right): Orin NX 16 GB Whole-Board Memory Stack Comparison
    p4 = (812, 486, 1576, 876)
    rounded_box(d, p4, fill=PANEL, outline=BORDER, radius=12)
    draw_text(d, (830, 500), "4. Jetson Orin NX 16 GB 整板共享内存对比 (GiB)", 17, color=WHITE, bold=True)
    stacks = [
        ("同事原方案\n(无Harness+常驻语义+VLM)", [
            ("OS+ROS+DDS", 1.8, (88, 110, 138)),
            ("驱动+SLAM+规划", 2.4, (70, 148, 175)),
            ("YOLOE+CLIP+点云", 1.5, CORAL),
            ("llama-server(Gemma4)", 4.8, AMBER),
            ("CUDA上下文", 0.9, PURPLE),
            ("原Agent/Skill", 0.3, (140, 165, 190)),
        ]),
        ("优化前 10 容器\nEdge-Agent + VLM", [
            ("OS+ROS+DDS", 1.8, (88, 110, 138)),
            ("驱动+FAST-LIVO2", 1.9, (70, 148, 175)),
            ("旧10容器Agent", 1.2, CORAL),
            ("llama-server按需", 4.8, AMBER),
            ("CUDA上下文", 0.7, PURPLE),
        ]),
        ("SDD-077 双容器\n+ 0-LLM确定性Harness", [
            ("OS+ROS+DDS", 1.8, (88, 110, 138)),
            ("驱动+FAST-LIVO2", 1.9, (70, 148, 175)),
            (f"SDD-077全栈({tot_gib:.2f}G)", tot_gib, CYAN),
            ("llama-server(可选)", 4.8, AMBER),
            ("CUDA上下文", 0.7, PURPLE),
        ]),
        ("SDD-077 双容器\n日常纯确定性巡检(0-VLM)", [
            ("OS+ROS+DDS", 1.8, (88, 110, 138)),
            ("驱动+FAST-LIVO2", 1.9, (70, 148, 175)),
            (f"SDD-077全栈({tot_gib:.2f}G)", tot_gib, CYAN),
        ]),
    ]
    sy = 548
    bar_x0, bar_w_max = 1018, 430  # represents 16.0 GiB; leaves room to right of 16G line or clean spacing
    # 16 GiB limit line
    d.line([(bar_x0 + bar_w_max, 534), (bar_x0 + bar_w_max, 825)], fill=CORAL, width=2)
    draw_text(d, (bar_x0 + bar_w_max, 520), "16 GiB 上限", 11, color=CORAL, anchor="mt")
    for title, segs in stacks:
        draw_text(d, (830, sy + 6), title, 12, color=TEXT, bold=True)
        cx = bar_x0
        tot_g = sum(v for _, v, _ in segs)
        for _, val_g, col in segs:
            sw = max(4, int(round((val_g / 16.0) * bar_w_max)))
            d.rectangle((cx, sy + 6, cx + sw, sy + 42), fill=col, outline=(14, 22, 34))
            cx += sw
        rem = 16.0 - tot_g
        lbl_x = cx + 8
        # If label would cross the 16 GiB line, put it cleanly to the right of the red line!
        if lbl_x + 125 > bar_x0 + bar_w_max:
            lbl_x = bar_x0 + bar_w_max + 8
        draw_text(d, (lbl_x, sy + 14), f"{tot_g:.2f}G (余{rem:.2f}G)", 12, color=MINT if rem >= 6.0 else AMBER, bold=True)
        sy += 70
    draw_legend(d, 830, 848, [
        ((88, 110, 138), "OS/ROS"),
        ((70, 148, 175), "驱动+SLAM"),
        (CYAN, f"SDD-077({tot_gib:.2f}G)"),
        (AMBER, "VLM推理"),
        (PURPLE, "CUDA"),
        (CORAL, "已省高耗模块"),
    ], size=11, gap=10)

    canvas.save(out_path)


def _resolve_ffmpeg(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    import shutil
    found = shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError as exc:
        raise RuntimeError("ffmpeg not found on PATH and imageio_ffmpeg not installed") from exc


def build_video(artifact_dir: Path, font_regular: str, font_bold: str, ffmpeg_bin: str | None = None) -> dict:
    global FONTS
    FONTS = (font_regular, font_bold)
    ffmpeg_exe = _resolve_ffmpeg(ffmpeg_bin)

    summary = json.loads((artifact_dir / "summary.json").read_text(encoding="utf-8"))
    timeline = [
        json.loads(line)
        for line in (artifact_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    hist = summary["orin_nx_consolidated_telemetry"].get("resource_timeline_1hz") or []
    max_t = max((p["t_rel_s"] for p in hist), default=max(r["t_rel_s"] for r in timeline))

    twin_dir = artifact_dir / "twin_render"
    las_map = LasMapCanvas(twin_dir, summary)

    # 1. Render static summary PNGs first
    render_overview_map_png(las_map, timeline, summary, artifact_dir / "sdd077-field-map-overview.png")
    render_resource_charts_png(summary, artifact_dir / "sdd077-orin-nx-resource-charts.png")

    # 2. Build viewport for video frames (Top-Left Global Map 756x388 under 62px header; Bottom-Left Local Control Map 760x340)
    map_bg, to_px, global_scale = las_map.make_viewport(756, 388, (-46.0, 2.0, 34.0, 62.0))

    # Smart playback sampling so the entire 11-minute run becomes a smooth ~75-85s HD video:
    # - Keep every 2 Hz frame during short tasks (Task 2, Task 4, Task 5, Task 6) and around banners/events;
    # - Subsample long cruises (Task 1, Task 3) by taking every 2nd timeline sample (1 Hz real -> 20 fps = 20x, or hold 2 frames = 10x!).
    stage_order = [
        "task1_outdoor_multistop_tour",
        "task2_indoor_nofix_zero_motion_reloc",
        "task3_indoor_to_outdoor_rtk_nav",
        "task4_barren_open_rtk_active_bootstrap",
        "task5_nofix_featureless_safety_block",
        "task6_cpp_gateway_estop_latch",
    ]
    stage_first_t: dict[str, float] = {}
    stage_last_t: dict[str, float] = {}
    for rec in timeline:
        sid = rec["stage_id"]
        stage_first_t.setdefault(sid, rec["t_rel_s"])
        stage_last_t[sid] = rec["t_rel_s"]

    out_mp4 = artifact_dir / "sdd077-real-field-experiment.mp4"
    cmd = [
        ffmpeg_exe, "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
        "-i", "-",
        "-an",
        "-vcodec", "libx264", "-preset", "medium", "-crf", "21",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    total_frames = 0
    cover_saved = False

    def write_img(img: Image.Image, repeat: int = 1) -> None:
        nonlocal total_frames
        raw = img.tobytes()
        for _ in range(repeat):
            proc.stdin.write(raw)
            total_frames += 1

    # Opening Title Card (3.0s)
    tel = summary["orin_nx_consolidated_telemetry"]
    intro = render_title_card(
        "真实外场 11.29 GB LAS 模型 · 全场景闭环实验",
        "Jetson Orin NX 双容器三刀极致收敛（C++20 零拷贝 + Python 单解释器 + 二进制栅格）",
        [
            f"真实外场扫描数据：0.las..3.las 共 332,019,490 点，流式编译仅 {summary['real_las_field_import']['stats']['compile_elapsed_s']:.2f} 秒",
            "双视口联动：全局外场拓扑/RTK遮挡图 + 车体中心 ±10m 局部控制地图（滚动代价栅格、安全膨胀、预测控车弧）",
            f"严格资源限额：2.0 CPU / 768 MiB RAM / 0 Swap，自治全栈仅 2 进程，峰 RSS {tel['total_services_peak_rss_mb']:.2f} MiB / 均值 CPU {tel['mean_services_cpu_cores']:.2f} 核",
            "覆盖全场景：室外三态 GNSS / 室内零位移重定位 / 跨场景返程 / 无特征短基线微动 / 双失效安全拦截 / C++20 急停锁存",
        ],
        accent=CYAN,
    )
    write_img(intro, repeat=FPS * 3)

    # Stream all stages chronologically
    completed_ids: set[str] = {"task0_las_compile"}
    trail_pts: list[tuple[float, float]] = []
    prev_stage = None

    for idx, rec in enumerate(timeline):
        sid = rec["stage_id"]
        if sid not in stage_order:
            continue
        if sid != prev_stage:
            if prev_stage is not None:
                completed_ids.add(prev_stage)
            # Clear trail on cold-boot teleport stages
            if sid in ("task1_outdoor_multistop_tour", "task2_indoor_nofix_zero_motion_reloc",
                       "task4_barren_open_rtk_active_bootstrap", "task5_nofix_featureless_safety_block"):
                trail_pts = []
            prev_stage = sid

        trail_pts.append((rec["world"][0], rec["world"][1]))

        # Adaptive pacing:
        # Task 1 & Task 3 (~420s + ~210s -> 1260 samples): emit 1 frame per sample = 63s at 20fps (10x speed!),
        # slow down (repeat=3) when banner is active so disturbances/arrivals are crystal clear.
        # Short tasks (Task 2, 4, 5, 6): repeat=4 so each short reloc/block/estop lasts 2.5-6s clearly!
        is_long = sid in ("task1_outdoor_multistop_tour", "task3_indoor_to_outdoor_rtk_nav")
        if is_long and not rec.get("banner") and (idx % 2 == 1):
            continue
        repeat = 1 if is_long else 4
        if rec.get("banner"):
            repeat = 2 if is_long else 4

        st_elapsed = max(0.0, rec["t_rel_s"] - stage_first_t.get(sid, rec["t_rel_s"]))
        frame_img = render_frame(las_map, map_bg, to_px, global_scale, rec, trail_pts, summary, hist, max_t, completed_ids, st_elapsed)
        write_img(frame_img, repeat=repeat)

        # Save an action-rich cover frame during Task 1 once robot has moved > 12m
        if not cover_saved and sid == "task1_outdoor_multistop_tour" and rec["dist_m"] >= 12.0:
            frame_img.save(artifact_dir / "sdd077-video-cover.png")
            cover_saved = True

    completed_ids.update(stage_order)

    # Closing Resource Summary Slide (4.0s) — reuse our crisp 4-panel chart!
    charts_img = Image.open(artifact_dir / "sdd077-orin-nx-resource-charts.png").convert("RGB")
    write_img(charts_img, repeat=FPS * 4)

    proc.stdin.close()
    stderr_out = proc.stderr.read().decode("utf-8", errors="replace")
    ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"ffmpeg failed (rc={ret}): {stderr_out[-1200:]}")

    meta_out = {
        "video_file": out_mp4.name,
        "resolution": f"{W}x{H}",
        "fps": FPS,
        "frames": total_frames,
        "duration_s": round(total_frames / FPS, 2),
        "size_mb": round(out_mp4.stat().st_size / 2**20, 2),
        "charts": [
            "sdd077-video-cover.png",
            "sdd077-field-map-overview.png",
            "sdd077-orin-nx-resource-charts.png",
        ],
    }
    (artifact_dir / "video-manifest.json").write_text(json.dumps(meta_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return meta_out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--artifact-dir", type=Path, required=True)
    ap.add_argument("--font", required=True)
    ap.add_argument("--bold-font", required=True)
    ap.add_argument("--ffmpeg", default=None)
    args = ap.parse_args()
    res = build_video(args.artifact_dir, args.font, args.bold_font, ffmpeg_bin=args.ffmpeg)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
