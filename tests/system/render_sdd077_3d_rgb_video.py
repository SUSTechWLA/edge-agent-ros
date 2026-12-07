#!/usr/bin/env python3
"""GPU-accelerated (ModernGL + Eye-Dome Lighting) 3D True-Color RGB Point-Cloud Video Renderer (SDD-077).

Streams millions of real true-color 3D RGB points directly from the 11.29 GB outdoor `.las` scan
(`D:\\project\\外场模型\\0.las..3.las`) in exact ENU alignment with `twin_render/dem_f32.bin` and
`timeline.jsonl`, renders a cinematic 3rd-person chase-cam walkthrough of the 3D wheeled rover
executing all 7 real-field tasks inside the actual 3D RGB buildings/trees/roads with Eye-Dome
Lighting (EDL), live 3D LiDAR fan rays, 3D trajectory ribbon, 3D predicted control arc, and a
synchronized bottom-left Local Control Map (控制核心) PiP + sleek Orin NX telemetry HUD.
"""
from __future__ import annotations

import argparse
from functools import lru_cache
import json
import math
from pathlib import Path
import struct
import subprocess
import time
from typing import Any

import moderngl
import numpy as np
from PIL import Image, ImageDraw, ImageFont

# Reuse the Local Control Map & helper components from our 2D telemetry renderer
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import render_sdd077_experiment_video as v2d

W, H = 1600, 900
FPS = 20

# Palette
CYAN = (56, 206, 248)
MINT = (74, 236, 172)
AMBER = (255, 198, 86)
CORAL = (255, 106, 92)
PURPLE = (182, 138, 255)
WHITE = (255, 255, 255)
TEXT = (238, 244, 252)
MUTED = (168, 184, 204)
BORDER = (62, 86, 114)

FONTS = ("", "")


@lru_cache(maxsize=48)
def get_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS[1 if bold else 0], size)


def draw_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, size: int,
              color=TEXT, bold: bool = False, anchor: str = "lt") -> None:
    draw.text(xy, str(text), fill=color, font=get_font(size, bold), anchor=anchor)


# ---------------------------------------------------------------------------
# 1. Fast Streaming Loader for True-Color 3D RGB LAS Points in Active Campus
# ---------------------------------------------------------------------------

def load_3d_rgb_las_cloud(
    las_dir: Path,
    anchor_xyz: tuple[float, float, float],
    dem: np.ndarray,
    dem_bounds: tuple[float, float, float, float],
    dem_res: float,
    *,
    roi_xy: tuple[float, float, float, float] = (-62.0, -22.0, 52.0, 92.0),
    z_range: tuple[float, float] = (10.0, 56.0),
    stride: int = 8,
    max_points: int = 5_500_000,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Stream real 3D RGB points inside `roi_xy` from `0.las..3.las` using NumPy chunk reads.

    Returns:
        xyz: (N, 3) float32 in ENU x, y and raw elevation z (matching `dem_f32.bin`)
        rgb: (N, 3) float32 in [0, 1]
        is_ground: (N,) float32 (1.0 if near ground surface, 0.0 if building/tree above ground)
    """
    ax, ay, _az = anchor_xyz
    rx0, ry0, rx1, ry1 = roi_xy
    zmin_r, zmax_r = z_range
    d_xmin, d_ymin, _, _ = dem_bounds
    dh, dw = dem.shape

    dt = np.dtype([
        ("x", "<i4"), ("y", "<i4"), ("z", "<i4"),
        ("pad", "V16"),
        ("r", "<u2"), ("g", "<u2"), ("b", "<u2"),
    ])
    rec_bytes = 34
    chunk_pts = 500_000

    xyz_parts: list[np.ndarray] = []
    rgb_parts: list[np.ndarray] = []
    gnd_parts: list[np.ndarray] = []
    total_kept = 0

    for p in sorted(las_dir.glob("*.las")):
        with p.open("rb") as f:
            hdr = f.read(375)
            ver_maj, ver_min = hdr[24], hdr[25]
            off_pts, = struct.unpack_from("<I", hdr, 96)
            pt_fmt = hdr[104] & 0x3F
            pt_len, = struct.unpack_from("<H", hdr, 105)
            n_pts, = struct.unpack_from("<I", hdr, 107)
            if (ver_maj, ver_min) >= (1, 4) and len(hdr) >= 255:
                n64 = struct.unpack_from("<Q", hdr, 247)[0]
                if n64 > 0:
                    n_pts = int(n64)
            sx, sy, sz, ox, oy, oz = struct.unpack_from("<6d", hdr, 131)
            fmax_x, fmin_x, fmax_y, fmin_y, _, _ = struct.unpack_from("<6d", hdr, 179)

            # Skip files outside ROI completely
            if (fmax_x - ax) < rx0 or (fmin_x - ax) > rx1 or (fmax_y - ay) < ry0 or (fmin_y - ay) > ry1:
                continue
            if pt_fmt != 3 or pt_len != rec_bytes:
                continue

            f.seek(off_pts)
            rem = n_pts
            while rem > 0:
                take = min(rem, chunk_pts)
                raw = f.read(take * rec_bytes)
                if not raw:
                    break
                actual = len(raw) // rec_bytes
                rem -= actual
                arr = np.frombuffer(raw[: actual * rec_bytes], dtype=dt)[::stride]
                if len(arr) == 0:
                    continue

                ex = arr["x"].astype(np.float64) * sx + (ox - ax)
                ey = arr["y"].astype(np.float64) * sy + (oy - ay)
                ez = arr["z"].astype(np.float64) * sz + oz

                mask = (ex >= rx0) & (ex <= rx1) & (ey >= ry0) & (ey <= ry1) & (ez >= zmin_r) & (ez <= zmax_r)
                if not np.any(mask):
                    continue

                ex = ex[mask].astype(np.float32)
                ey = ey[mask].astype(np.float32)
                ez = ez[mask].astype(np.float32)
                r = arr["r"][mask].astype(np.float32)
                g = arr["g"][mask].astype(np.float32)
                b = arr["b"][mask].astype(np.float32)
                if r.max() > 255.0 or g.max() > 255.0 or b.max() > 255.0:
                    scale_c = 1.0 / 65535.0
                else:
                    scale_c = 1.0 / 255.0
                rgb = np.stack([r * scale_c, g * scale_c, b * scale_c], axis=-1)
                # Subtle natural daylight gamma & saturation lift for crisp visual realism
                rgb = np.clip(np.power(np.clip(rgb, 0.0, 1.0), 0.90) * 1.12, 0.0, 1.0).astype(np.float32)

                # Classify ground vs above-ground structure using the real DEM
                dx_i = np.clip(np.floor((ex - d_xmin) / dem_res).astype(np.int32), 0, dw - 1)
                dy_i = np.clip(np.floor((ey - d_ymin) / dem_res).astype(np.int32), 0, dh - 1)
                zg = dem[dy_i, dx_i]
                is_gnd = ((ez - zg) <= 0.42).astype(np.float32)

                xyz_parts.append(np.stack([ex, ey, ez], axis=-1))
                rgb_parts.append(rgb)
                gnd_parts.append(is_gnd)
                total_kept += len(ex)

    if not xyz_parts:
        raise RuntimeError(f"No LAS points loaded inside ROI {roi_xy} from {las_dir}")

    xyz = np.concatenate(xyz_parts, axis=0)
    rgb = np.concatenate(rgb_parts, axis=0)
    is_gnd = np.concatenate(gnd_parts, axis=0)

    if len(xyz) > max_points:
        step = max(1, len(xyz) // max_points)
        xyz = xyz[::step]
        rgb = rgb[::step]
        is_gnd = is_gnd[::step]

    return np.ascontiguousarray(xyz), np.ascontiguousarray(rgb), np.ascontiguousarray(is_gnd)


# ---------------------------------------------------------------------------
# 2. 3D Math Helpers & Procedural 3D Rover Mesh
# ---------------------------------------------------------------------------

def mat4_perspective(fovy_deg: float, aspect: float, znear: float, zfar: float) -> np.ndarray:
    f = 1.0 / math.tan(math.radians(fovy_deg) * 0.5)
    m = np.zeros((4, 4), dtype=np.float32)
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = (zfar + znear) / (znear - zfar)
    m[2, 3] = (2.0 * zfar * znear) / (znear - zfar)
    m[3, 2] = -1.0
    return m


def mat4_look_at(eye: np.ndarray, target: np.ndarray, up: np.ndarray) -> np.ndarray:
    f = target - eye
    f = f / max(1e-6, float(np.linalg.norm(f)))
    s = np.cross(f, up)
    s = s / max(1e-6, float(np.linalg.norm(s)))
    u = np.cross(s, f)
    m = np.eye(4, dtype=np.float32)
    m[0, :3] = s
    m[1, :3] = u
    m[2, :3] = -f
    m[0, 3] = -float(np.dot(s, eye))
    m[1, 3] = -float(np.dot(u, eye))
    m[2, 3] = float(np.dot(f, eye))
    return m


def project_world_to_screen(pt: np.ndarray, mvp: np.ndarray) -> tuple[float, float, bool]:
    v = mvp @ np.array([pt[0], pt[1], pt[2], 1.0], dtype=np.float32)
    if v[3] <= 0.25:
        return 0.0, 0.0, False
    ndc_x = v[0] / v[3]
    ndc_y = v[1] / v[3]
    if abs(ndc_x) > 1.08 or abs(ndc_y) > 1.08:
        return 0.0, 0.0, False
    sx = (ndc_x * 0.5 + 0.5) * W
    sy = (0.5 - ndc_y * 0.5) * H
    return float(sx), float(sy), True


def _box_mesh(cx: float, cy: float, cz: float, sx: float, sy: float, sz: float,
              color: tuple[float, float, float]) -> tuple[list[list[float]], list[list[float]], list[list[float]]]:
    """Generate lit triangle vertices (pos, normal, color) for an axis-aligned box."""
    hx, hy, hz = sx * 0.5, sy * 0.5, sz * 0.5
    faces = [
        ((1, 0, 0), [(hx, -hy, -hz), (hx, hy, -hz), (hx, hy, hz), (hx, -hy, hz)]),
        ((-1, 0, 0), [(-hx, hy, -hz), (-hx, -hy, -hz), (-hx, -hy, hz), (-hx, hy, hz)]),
        ((0, 1, 0), [(hx, hy, -hz), (-hx, hy, -hz), (-hx, hy, hz), (hx, hy, hz)]),
        ((0, -1, 0), [(-hx, -hy, -hz), (hx, -hy, -hz), (hx, -hy, hz), (-hx, -hy, hz)]),
        ((0, 0, 1), [(-hx, -hy, hz), (hx, -hy, hz), (hx, hy, hz), (-hx, hy, hz)]),
        ((0, 0, -1), [(-hx, hy, -hz), (hx, hy, -hz), (hx, -hy, -hz), (-hx, -hy, -hz)]),
    ]
    pos, nrm, col = [], [], []
    for n, quad in faces:
        q = [(cx + p[0], cy + p[1], cz + p[2]) for p in quad]
        for tri in ((q[0], q[1], q[2]), (q[0], q[2], q[3])):
            for v in tri:
                pos.append(list(v))
                nrm.append(list(n))
                col.append(list(color))
    return pos, nrm, col


def build_rover_mesh_world(wx: float, wy: float, wz: float, yaw: float,
                           beacon_rgb: tuple[float, float, float]) -> np.ndarray:
    """Build a detailed 3D wheeled LingAo-style rover mesh transformed to `(wx, wy, wz, yaw)`.

    Returns interleaved float32 array `(M, 9)` = `[x, y, z, nx, ny, nz, r, g, b]`.
    """
    parts = [
        # Main lower chassis body (gunmetal)
        _box_mesh(0.0, 0.0, 0.25, 0.86, 0.52, 0.22, (0.20, 0.24, 0.30)),
        # Top white/silver robotics instrument deck
        _box_mesh(-0.02, 0.0, 0.39, 0.72, 0.44, 0.08, (0.86, 0.90, 0.94)),
        # Front cyan sensor bumper bar
        _box_mesh(0.45, 0.0, 0.24, 0.06, 0.48, 0.12, (0.18, 0.82, 0.98)),
        # Front dual LED headlights (warm bright white)
        _box_mesh(0.46, 0.16, 0.28, 0.05, 0.09, 0.06, (1.0, 0.98, 0.85)),
        _box_mesh(0.46, -0.16, 0.28, 0.05, 0.09, 0.06, (1.0, 0.98, 0.85)),
        # Rear amber tail light bar
        _box_mesh(-0.44, 0.0, 0.27, 0.04, 0.38, 0.06, (1.0, 0.38, 0.26)),
        # 4 rugged wheels (dark rubber + visible height)
        _box_mesh(0.28, 0.31, 0.16, 0.28, 0.11, 0.32, (0.10, 0.11, 0.13)),
        _box_mesh(0.28, -0.31, 0.16, 0.28, 0.11, 0.32, (0.10, 0.11, 0.13)),
        _box_mesh(-0.28, 0.31, 0.16, 0.28, 0.11, 0.32, (0.10, 0.11, 0.13)),
        _box_mesh(-0.28, -0.31, 0.16, 0.28, 0.11, 0.32, (0.10, 0.11, 0.13)),
        # Wheel hubs (bright silver)
        _box_mesh(0.28, 0.37, 0.16, 0.12, 0.03, 0.12, (0.72, 0.78, 0.84)),
        _box_mesh(0.28, -0.37, 0.16, 0.12, 0.03, 0.12, (0.72, 0.78, 0.84)),
        _box_mesh(-0.28, 0.37, 0.16, 0.12, 0.03, 0.12, (0.72, 0.78, 0.84)),
        _box_mesh(-0.28, -0.37, 0.16, 0.12, 0.03, 0.12, (0.72, 0.78, 0.84)),
        # Sensor mast + Orin NX compute enclosure
        _box_mesh(-0.08, 0.0, 0.56, 0.10, 0.10, 0.30, (0.28, 0.34, 0.42)),
        # Livox Mid-360 LiDAR head (sleek titanium + cyan band)
        _box_mesh(-0.06, 0.0, 0.74, 0.16, 0.16, 0.13, (0.16, 0.20, 0.26)),
        # RTK / GNSS mushroom antenna + dynamic status beacon
        _box_mesh(-0.06, 0.0, 0.88, 0.20, 0.20, 0.09, beacon_rgb),
    ]
    all_p, all_n, all_c = [], [], []
    for p, n, c in parts:
        all_p.extend(p)
        all_n.extend(n)
        all_c.extend(c)
    P = np.array(all_p, dtype=np.float32)
    N = np.array(all_n, dtype=np.float32)
    C = np.array(all_c, dtype=np.float32)

    ca, sa = math.cos(yaw), math.sin(yaw)
    R = np.array([[ca, -sa, 0.0], [sa, ca, 0.0], [0.0, 0.0, 1.0]], dtype=np.float32)
    P_w = (P @ R.T) + np.array([wx, wy, wz], dtype=np.float32)
    N_w = N @ R.T
    return np.ascontiguousarray(np.concatenate([P_w, N_w, C], axis=-1))


# ---------------------------------------------------------------------------
# 3. ModernGL Shaders (Point Splat + Lit Mesh + 3D Lines + Eye-Dome Lighting)
# ---------------------------------------------------------------------------

POINT_VS = """
#version 330
in vec3 in_pos;
in vec3 in_col;
in float in_gnd;

uniform mat4 u_view;
uniform mat4 u_proj;
uniform float u_hide_structures;
uniform float u_pt_scale;

out vec3 v_col;
out float v_lin_depth;

void main() {
    if (u_hide_structures > 0.5 && in_gnd < 0.5) {
        gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
        gl_PointSize = 0.0;
        v_col = vec3(0.0);
        v_lin_depth = 1000.0;
        return;
    }
    vec4 vpos = u_view * vec4(in_pos, 1.0);
    float dist = -vpos.z;
    gl_Position = u_proj * vpos;
    gl_PointSize = clamp(u_pt_scale / max(dist, 0.8), 1.8, 6.4);
    v_col = in_col;
    v_lin_depth = dist;
}
"""

POINT_FS = """
#version 330
in vec3 v_col;
in float v_lin_depth;

layout(location = 0) out vec4 out_color;
layout(location = 1) out float out_depth;

void main() {
    vec2 c = gl_PointCoord - vec2(0.5);
    float r2 = dot(c, c);
    if (r2 > 0.25) discard;
    // Soft daylight atmospheric horizon fog
    float fog = smoothstep(48.0, 135.0, v_lin_depth);
    vec3 sky_horizon = vec3(0.66, 0.76, 0.86);
    vec3 col = mix(v_col, sky_horizon, fog * 0.65);
    out_color = vec4(col, 1.0);
    out_depth = v_lin_depth;
}
"""

MESH_VS = """
#version 330
in vec3 in_pos;
in vec3 in_nrm;
in vec3 in_col;

uniform mat4 u_view;
uniform mat4 u_proj;

out vec3 v_col;
out vec3 v_nrm;
out float v_lin_depth;

void main() {
    vec4 vpos = u_view * vec4(in_pos, 1.0);
    gl_Position = u_proj * vpos;
    v_nrm = normalize(in_nrm);
    v_col = in_col;
    v_lin_depth = -vpos.z;
}
"""

MESH_FS = """
#version 330
in vec3 v_col;
in vec3 v_nrm;
in float v_lin_depth;

layout(location = 0) out vec4 out_color;
layout(location = 1) out float out_depth;

void main() {
    vec3 sun = normalize(vec3(0.45, 0.55, 0.82));
    float diff = max(dot(normalize(v_nrm), sun), 0.0);
    vec3 lit = v_col * (0.48 + 0.62 * diff);
    out_color = vec4(clamp(lit, 0.0, 1.0), 1.0);
    out_depth = v_lin_depth;
}
"""

LINE_VS = """
#version 330
in vec3 in_pos;
in vec4 in_col;

uniform mat4 u_view;
uniform mat4 u_proj;

out vec4 v_col;
out float v_lin_depth;

void main() {
    vec4 vpos = u_view * vec4(in_pos, 1.0);
    gl_Position = u_proj * vpos;
    v_col = in_col;
    v_lin_depth = -vpos.z;
}
"""

LINE_FS = """
#version 330
in vec4 v_col;
in float v_lin_depth;

layout(location = 0) out vec4 out_color;
layout(location = 1) out float out_depth;

void main() {
    out_color = v_col;
    out_depth = v_lin_depth;
}
"""

# Post-process Eye-Dome Lighting (EDL) + Realistic Daylight Sky Gradient
EDL_VS = """
#version 330
in vec2 in_xy;
out vec2 v_uv;
void main() {
    v_uv = in_xy * 0.5 + 0.5;
    gl_Position = vec4(in_xy, 0.0, 1.0);
}
"""

EDL_FS = """
#version 330
in vec2 v_uv;
uniform sampler2D u_color_tex;
uniform sampler2D u_depth_tex;
uniform vec2 u_texel;

out vec4 frag_color;

void main() {
    float d = texture(u_depth_tex, v_uv).r;
    if (d <= 0.001 || d > 500.0) {
        // Realistic outdoor clear sky gradient
        vec3 sky_low = vec3(0.68, 0.79, 0.89);
        vec3 sky_high = vec3(0.24, 0.44, 0.68);
        float t = smoothstep(0.32, 0.96, v_uv.y);
        frag_color = vec4(mix(sky_low, sky_high, t), 1.0);
        return;
    }
    vec3 col = texture(u_color_tex, v_uv).rgb;
    float ld = log2(max(d, 0.1));
    float resp = 0.0;
    vec2 offs[8] = vec2[](
        vec2( 1.0,  0.0), vec2(-1.0,  0.0), vec2( 0.0,  1.0), vec2( 0.0, -1.0),
        vec2( 1.0,  1.0), vec2(-1.0,  1.0), vec2( 1.0, -1.0), vec2(-1.0, -1.0)
    );
    for (int i = 0; i < 8; ++i) {
        float nd = texture(u_depth_tex, v_uv + offs[i] * u_texel * 1.4).r;
        if (nd > 0.001 && nd < 500.0) {
            float lnd = log2(max(nd, 0.1));
            resp += max(0.0, ld - lnd);
        }
    }
    resp /= 8.0;
    float shade = exp(-resp * 1.40);
    col = col * (0.50 + 0.50 * shade);
    frag_color = vec4(clamp(col, 0.0, 1.0), 1.0);
}
"""


class Real3DRgbRenderer:
    """Headless RTX ModernGL renderer for real 3D RGB `.las` scenes + rover + overlays."""

    def __init__(self, xyz: np.ndarray, rgb: np.ndarray, is_gnd: np.ndarray) -> None:
        self.ctx = moderngl.create_standalone_context()
        self.ctx.enable(moderngl.DEPTH_TEST | moderngl.PROGRAM_POINT_SIZE | moderngl.BLEND)
        self.ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA

        # Scene FBO (Color RGBA8 + Linear Depth R32F + Hardware Depth Renderbuffer)
        self.col_tex = self.ctx.texture((W, H), 4, dtype="f1")
        self.dep_tex = self.ctx.texture((W, H), 1, dtype="f4")
        self.col_tex.filter = (moderngl.LINEAR, moderngl.LINEAR)
        self.dep_tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
        self.depth_rb = self.ctx.depth_renderbuffer((W, H))
        self.scene_fbo = self.ctx.framebuffer(
            color_attachments=[self.col_tex, self.dep_tex],
            depth_attachment=self.depth_rb,
        )

        # Output FBO after EDL post-pass
        self.out_tex = self.ctx.texture((W, H), 4, dtype="f1")
        self.out_fbo = self.ctx.framebuffer(color_attachments=[self.out_tex])

        # Programs
        self.pt_prog = self.ctx.program(vertex_shader=POINT_VS, fragment_shader=POINT_FS)
        self.mesh_prog = self.ctx.program(vertex_shader=MESH_VS, fragment_shader=MESH_FS)
        self.line_prog = self.ctx.program(vertex_shader=LINE_VS, fragment_shader=LINE_FS)
        self.edl_prog = self.ctx.program(vertex_shader=EDL_VS, fragment_shader=EDL_FS)

        # Upload static 3D RGB point cloud ONCE to GPU VRAM
        packed = np.ascontiguousarray(np.concatenate([xyz, rgb, is_gnd[:, None]], axis=-1), dtype=np.float32)
        self.n_pts = len(xyz)
        self.pt_vbo = self.ctx.buffer(packed.tobytes())
        self.pt_vao = self.ctx.vertex_array(self.pt_prog, [(self.pt_vbo, "3f 3f 1f", "in_pos", "in_col", "in_gnd")])

        # Dynamic buffers for rover mesh & 3D lines (preallocated cleanly)
        self.mesh_vbo = self.ctx.buffer(reserve=400_000)
        self.mesh_vao = self.ctx.vertex_array(self.mesh_prog, [(self.mesh_vbo, "3f 3f 3f", "in_pos", "in_nrm", "in_col")])

        self.line_vbo = self.ctx.buffer(reserve=600_000)
        self.line_vao = self.ctx.vertex_array(self.line_prog, [(self.line_vbo, "3f 4f", "in_pos", "in_col")])

        # Fullscreen quad for EDL post-process
        quad = np.array([-1, -1, 1, -1, -1, 1, 1, -1, 1, 1, -1, 1], dtype=np.float32)
        self.quad_vbo = self.ctx.buffer(quad.tobytes())
        self.quad_vao = self.ctx.vertex_array(self.edl_prog, [(self.quad_vbo, "2f", "in_xy")])

        self.proj = mat4_perspective(50.0, W / float(H), 0.25, 180.0)

    def render_3d(
        self,
        cam_eye: np.ndarray,
        cam_target: np.ndarray,
        rover_verts: np.ndarray,
        line_verts: np.ndarray,
        *,
        hide_structures: bool = False,
        pt_scale: float = 250.0,
    ) -> tuple[Image.Image, np.ndarray]:
        view = mat4_look_at(cam_eye, cam_target, np.array([0.0, 0.0, 1.0], dtype=np.float32))
        mvp = self.proj @ view
        # ModernGL expects column-major bytes -> transpose row-major numpy matrices!
        view_b = np.ascontiguousarray(view.T, dtype=np.float32).tobytes()
        proj_b = np.ascontiguousarray(self.proj.T, dtype=np.float32).tobytes()

        # Pass 1: Render 3D RGB Point Cloud + Lit Rover + 3D Lines
        # IMPORTANT: disable BLEND on MRT FBO so R32F linear depth attachment (`float out_depth`)
        # is never multiplied by an implicit alpha=0!
        self.scene_fbo.use()
        self.ctx.viewport = (0, 0, W, H)
        self.ctx.enable(moderngl.DEPTH_TEST | moderngl.PROGRAM_POINT_SIZE)
        self.ctx.disable(moderngl.BLEND)
        self.ctx.clear(0.0, 0.0, 0.0, 1.0, depth=1.0)

        self.pt_prog["u_view"].write(view_b)
        self.pt_prog["u_proj"].write(proj_b)
        self.pt_prog["u_hide_structures"].value = 1.0 if hide_structures else 0.0
        self.pt_prog["u_pt_scale"].value = float(pt_scale)
        self.pt_vao.render(mode=moderngl.POINTS, vertices=self.n_pts)

        if len(rover_verts) > 0:
            self.mesh_vbo.write(rover_verts.tobytes())
            self.mesh_prog["u_view"].write(view_b)
            self.mesh_prog["u_proj"].write(proj_b)
            self.mesh_vao.render(mode=moderngl.TRIANGLES, vertices=len(rover_verts))

        if len(line_verts) > 0:
            self.line_vbo.write(line_verts.tobytes())
            self.line_prog["u_view"].write(view_b)
            self.line_prog["u_proj"].write(proj_b)
            self.ctx.line_width = 1.6
            self.line_vao.render(mode=moderngl.LINES, vertices=len(line_verts))

        # Pass 2: Eye-Dome Lighting (EDL) + Realistic Daylight Sky
        self.out_fbo.use()
        self.ctx.disable(moderngl.DEPTH_TEST)
        self.col_tex.use(location=0)
        self.dep_tex.use(location=1)
        self.edl_prog["u_color_tex"].value = 0
        self.edl_prog["u_depth_tex"].value = 1
        self.edl_prog["u_texel"].value = (1.0 / W, 1.0 / H)
        self.quad_vao.render(mode=moderngl.TRIANGLES, vertices=6)

        raw = self.out_fbo.read(components=3)
        img = Image.frombytes("RGB", (W, H), raw).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        return img, mvp


# ---------------------------------------------------------------------------
# 4. 3D Scene Overlays (LiDAR Rays, Trajectory Ribbon, Control Arc, Landmarks)
# ---------------------------------------------------------------------------

def sample_dem_z(dem: np.ndarray, bounds: tuple[float, float, float, float], res: float, wx: float, wy: float) -> float:
    xmin, ymin, _, _ = bounds
    h, w = dem.shape
    ix = min(max(0, int((wx - xmin) / res)), w - 1)
    iy = min(max(0, int((wy - ymin) / res)), h - 1)
    val = float(dem[iy, ix])
    return val if math.isfinite(val) else 15.985


def build_3d_overlay_lines(
    rec: dict,
    trail_pts: list[tuple[float, float, float]],
    wz: float,
    dem: np.ndarray,
    dem_bounds: tuple[float, float, float, float],
    dem_res: float,
    landmarks: dict[str, Any],
) -> np.ndarray:
    """Build 3D LINES vertex array `(M, 7)` = `[x, y, z, r, g, b, a]`."""
    segs: list[list[float]] = []

    def add_seg(p0, p1, rgba):
        segs.append([p0[0], p0[1], p0[2], rgba[0], rgba[1], rgba[2], rgba[3]])
        segs.append([p1[0], p1[1], p1[2], rgba[0], rgba[1], rgba[2], rgba[3]])

    wx, wy, wyaw = rec["world"]
    sid = rec["stage_id"]

    # 1. Glowing 3D trajectory ribbon (dual parallel lines slightly above road)
    if len(trail_pts) >= 2:
        t_col = (0.22, 0.88, 1.0, 0.95) if sid == "task1_outdoor_multistop_tour" else (
            (0.28, 0.96, 0.68, 0.95) if sid == "task3_indoor_to_outdoor_rtk_nav" else (1.0, 0.78, 0.30, 0.95)
        )
        for i in range(1, len(trail_pts)):
            p0 = (trail_pts[i - 1][0], trail_pts[i - 1][1], trail_pts[i - 1][2] + 0.16)
            p1 = (trail_pts[i][0], trail_pts[i][1], trail_pts[i][2] + 0.16)
            add_seg(p0, p1, t_col)
            add_seg((p0[0], p0[1], p0[2] + 0.07), (p1[0], p1[1], p1[2] + 0.07), (1.0, 1.0, 1.0, 0.55))

    # 2. Ground safety envelope circle around rover (`r = 0.65 m` & `1.15 m`)
    is_alert = sid in ("task5_nofix_featureless_safety_block", "task6_cpp_gateway_estop_latch")
    ring_col = (1.0, 0.32, 0.28, 0.95) if is_alert else (0.20, 0.86, 1.0, 0.90)
    for r_m, col_r in ((0.68, ring_col), (1.20, (ring_col[0], ring_col[1], ring_col[2], 0.42))):
        n_seg = 28
        for k in range(n_seg):
            a0 = 2.0 * math.pi * k / n_seg
            a1 = 2.0 * math.pi * (k + 1) / n_seg
            add_seg(
                (wx + r_m * math.cos(a0), wy + r_m * math.sin(a0), wz + 0.08),
                (wx + r_m * math.cos(a1), wy + r_m * math.sin(a1), wz + 0.08),
                col_r,
            )

    # 3. Live 3D LiDAR rays from Mid-360 head (`wz + 0.74`) to real 3D RGB walls (subsampled for crisp visibility!)
    lidar_o = (wx, wy, wz + 0.74)
    hits = rec.get("scan_hits") or []
    for hi, (hx, hy) in enumerate(hits):
        dist = math.hypot(hx - wx, hy - wy)
        if dist > 20.0:
            continue
        hz = wz + 0.74
        if hi % 2 == 0:
            add_seg(lidar_o, (hx, hy, hz), (0.18, 0.80, 0.96, 0.75))
        # Crisp golden vertical hit cross marker on the 3D wall
        add_seg((hx, hy, hz - 0.18), (hx, hy, hz + 0.18), (1.0, 0.88, 0.30, 1.0))

    # 4. Forward 3.0s predicted kinematic control arc on the road (`v, w`)
    v_cmd = float(rec.get("v", 0.0))
    w_cmd = float(rec.get("w", 0.0))
    if abs(v_cmd) > 0.015:
        px, py, pth = wx, wy, wyaw
        dt = 0.15
        for _ in range(22):
            nx = px + v_cmd * math.cos(pth) * dt
            ny = py + v_cmd * math.sin(pth) * dt
            pth += w_cmd * dt
            z0 = sample_dem_z(dem, dem_bounds, dem_res, px, py) + 0.14
            z1 = sample_dem_z(dem, dem_bounds, dem_res, nx, ny) + 0.14
            add_seg((px, py, z0), (nx, ny, z1), (0.26, 0.98, 0.66, 0.95))
            px, py = nx, ny

    # 5. Landmark 3D light beacons
    lm_cols = {
        "plaza.open_square": (0.28, 0.94, 0.66, 0.85),
        "avenue.tree_canopy": (0.42, 0.96, 0.62, 0.85),
        "courtyard.building_gate": (1.0, 0.42, 0.36, 0.85),
        "junction.north_hub": (0.22, 0.82, 0.98, 0.85),
    }
    for key, lm in landmarks.items():
        if key not in lm_cols:
            continue
        lx, ly = lm["anchor"]
        lz = sample_dem_z(dem, dem_bounds, dem_res, lx, ly)
        add_seg((lx, ly, lz + 0.05), (lx, ly, lz + 4.8), lm_cols[key])

    if not segs:
        return np.zeros((0, 7), dtype=np.float32)
    return np.ascontiguousarray(np.array(segs, dtype=np.float32))


# ---------------------------------------------------------------------------
# 5. Sleek Glassmorphism HUD Overlay (Keeping >80% Screen Pure 3D RGB Reality!)
# ---------------------------------------------------------------------------

def composite_3d_hud(
    base_img: Image.Image,
    mvp: np.ndarray,
    las_map: v2d.LasMapCanvas,
    mini_global: Image.Image,
    mini_to_px,
    rec: dict,
    trail_2d: list[tuple[float, float]],
    summary: dict,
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

    # 1. Project 3D Landmark Floating Chinese Labels into the 3D RGB scene!
    lm_cols = {
        "plaza.open_square": MINT,
        "avenue.tree_canopy": (110, 245, 160),
        "courtyard.building_gate": CORAL,
        "junction.north_hub": CYAN,
    }
    for key, lm in summary["real_las_field_import"]["landmarks"].items():
        if key not in lm_cols:
            continue
        lx, ly = lm["anchor"]
        lz = sample_dem_z(dem, dem_bounds, dem_res, lx, ly) + 5.2
        sx, sy, ok = project_world_to_screen(np.array([lx, ly, lz], dtype=np.float32), mvp)
        if ok and 76 < sy < H - 120 and 80 < sx < W - 80:
            col = lm_cols[key]
            lbl = lm["name"]
            tw = len(lbl) * 14 + 20
            d.rounded_rectangle((sx - tw // 2, sy - 14, sx + tw // 2, sy + 14), radius=7,
                                fill=(12, 20, 32, 205), outline=(*col, 240), width=2)
            draw_text(d, (sx, sy), lbl, 13, color=(*WHITE, 255), bold=True, anchor="mm")

    # 2. Top Translucent Glass Header Bar (`y in [0, 62]`)
    d.rectangle((0, 0, W, 62), fill=(11, 18, 29, 212))
    d.line([(0, 62), (W, 62)], fill=(*BORDER, 210), width=2)
    draw_text(d, (22, 10), "EDGE-AGENT-ROS  ·  真实外场 3D RGB 点云实景自主任务实录 (11.29 GB LAS)", 20, color=(*WHITE, 255), bold=True)
    if aerial_intro:
        draw_text(d, (22, 37), "实采 3.32 亿点真彩 3D 外场环境鸟瞰总览 | Jetson Orin NX 双容器极致收敛 (峰 RSS 141 MiB / 均值 CPU 0.34 核 / LLM = 0)", 13, color=(*CYAN, 255))
    else:
        cmd_s = f"指令：「{rec['command_text']}」" if rec["command_text"] else "系统就绪"
        draw_text(d, (22, 37), f"{rec['stage_label']}   |   {cmd_s}   |   执行引擎: {rec['provider']} (LLM: 0 次)", 13, color=(*MINT, 255))

    # Top-right GNSS/RTK pill + Clock inside top bar
    fix_q, sats, _ = rec["gnss"]
    gnss_txt, gnss_col = v2d.gnss_badge_info(fix_q, sats, rec.get("featureless", False))
    d.rounded_rectangle((W - 430, 11, W - 180, 51), radius=8, fill=(14, 24, 38, 225), outline=(*gnss_col, 245), width=2)
    draw_text(d, (W - 305, 22), f"GNSS: {gnss_txt}", 12, color=(*gnss_col, 255), bold=True, anchor="mm")
    draw_text(d, (W - 305, 40), f"{rec['loc_mode']} · {rec['reloc_method'] or '待收敛'}", 10, color=(*TEXT, 235), anchor="mm")

    draw_text(d, (W - 20, 14), f"T = {rec['t_rel_s']:6.1f} s", 18, color=(*CYAN, 255), bold=True, anchor="rt")
    draw_text(d, (W - 20, 39), f"阶段 {stage_elapsed_s:.1f} s", 12, color=(*MUTED, 240), anchor="rt")

    # Active disturbance / milestone center-top glass toast
    if not aerial_intro and rec.get("banner"):
        btxt = (
            rec["banner"]
            .replace("✅", "[完成]")
            .replace("⚠️", "[告警]")
            .replace("⚡", "[跳变]")
            .replace("🛑", "[急停]")
            .replace("🧭", "[重定位]")
            .replace("🚧", "[拦截]")
            .replace("🏁", "[到达]")
        )
        # Strip any remaining high-plane emoji characters unsupported by msyh.ttc
        btxt = "".join(ch for ch in btxt if ord(ch) < 0x10000).strip()
        bw = min(920, max(440, len(btxt) * 18 + 60))
        d.rounded_rectangle((W // 2 - bw // 2, 74, W // 2 + bw // 2, 112), radius=10,
                            fill=(54, 28, 18, 225), outline=(*AMBER, 250), width=2)
        draw_text(d, (W // 2, 93), btxt, 16, color=(*AMBER, 255), bold=True, anchor="mm")

    if aerial_intro:
        # Subtle bottom caption during opening aerial drone sweep
        d.rounded_rectangle((W // 2 - 420, H - 72, W // 2 + 420, H - 22), radius=12,
                            fill=(11, 18, 29, 210), outline=(*CYAN, 220), width=2)
        draw_text(d, (W // 2, H - 47), "真实外场 11.29 GB LAS 真彩 3D 点云环境 · 覆盖室外 RTK_FIXED / 林荫 RTK_FLOAT / 建筑连廊 NO_FIX 全场景", 15, color=(*WHITE, 255), bold=True, anchor="mm")
        return Image.alpha_composite(rgba, ov).convert("RGB")

    # 3. Bottom-Left PiP: Local Control Map (控制核心 · 236x236 Heading-Up Rolling Costmap)
    pip_sz = 232
    px0, py0 = 18, H - pip_sz - 46
    d.rounded_rectangle((px0 - 8, py0 - 30, px0 + pip_sz + 8, py0 + pip_sz + 26), radius=12,
                        fill=(12, 19, 30, 220), outline=(*CYAN, 235), width=2)
    draw_text(d, (px0, py0 - 22), "局部控制地图（控制核心 ±10m）", 13, color=(*CYAN, 255), bold=True)

    local_full, min_clear, hit_cnt = las_map.render_local_viewport(rec)
    local_small = local_full.resize((pip_sz, pip_sz), Image.Resampling.BILINEAR).convert("RGBA")
    ov.paste(local_small, (px0, py0))
    d.rectangle((px0, py0, px0 + pip_sz, py0 + pip_sz), outline=(*BORDER, 240), width=1)
    clr_txt = ">15m 开阔" if min_clear is None else f"净距 {min_clear:.2f}m"
    draw_text(d, (px0 + 2, py0 + pip_sz + 5), f"{clr_txt}  |  特征 {hit_cnt}点  |  5Hz BIN", 11, color=(*MINT, 255), bold=True)

    # 4. Top-Right PiP: Compact Global Minimap (`210 x 162`)
    mw, mh = 210, 162
    mx0, my0 = W - mw - 18, 76
    d.rounded_rectangle((mx0 - 6, my0 - 22, mx0 + mw + 6, my0 + mh + 6), radius=10,
                        fill=(12, 19, 30, 212), outline=(*BORDER, 225), width=1)
    draw_text(d, (mx0, my0 - 17), "全局外场小地图 (红点=当前位置)", 11, color=(*TEXT, 240), bold=True)
    mg = mini_global.copy()
    mgd = ImageDraw.Draw(mg)
    if len(trail_2d) >= 2:
        mgd.line([mini_to_px(x, y) for x, y in trail_2d], fill=CYAN, width=2)
    wx, wy, wyaw = rec["world"]
    rx, ry = mini_to_px(wx, wy)
    mgd.ellipse((rx - 4, ry - 4, rx + 4, ry + 4), fill=CORAL, outline=WHITE, width=1)
    ov.paste(mg.convert("RGBA"), (mx0, my0))
    d.rectangle((mx0, my0, mx0 + mw, my0 + mh), outline=(*BORDER, 220), width=1)

    # 5. Bottom-Right Sleek Orin NX Telemetry & 7-Task Strip (`560 x 134`)
    tx0, ty0, tx1, ty1 = W - 578, H - 150, W - 18, H - 18
    d.rounded_rectangle((tx0, ty0, tx1, ty1), radius=12, fill=(12, 19, 30, 218), outline=(*BORDER, 225), width=2)
    draw_text(d, (tx0 + 14, ty0 + 8), "Jetson Orin NX 双容器实时资源开销 (限额 2.0 核 / 768 MiB / 0 Swap)", 12, color=(*CYAN, 255), bold=True)

    kpis = [
        ("C++20 实时核", f"{rec['rt_rss_mb']:.1f} MiB", f"CPU {rec['rt_cpu']:.2f}核", CYAN),
        ("Python 编排", f"{rec['cp_rss_mb']:.1f} MiB", f"CPU {rec['cp_cpu']:.2f}核", AMBER),
        ("双进程合计", f"{rec['tot_rss_mb']:.1f} MiB", f"总CPU {rec['tot_cpu']:.2f}核", WHITE),
        ("实时控车", f"{rec['v']:.2f} m/s", f"ω {rec['w']:+.2f} r/s", MINT),
    ]
    kw = 128
    for i, (kl, kv, ks, kc) in enumerate(kpis):
        kx = tx0 + 14 + i * (kw + 7)
        d.rounded_rectangle((kx, ty0 + 30, kx + kw, ty0 + 92), radius=7, fill=(20, 31, 46, 225), outline=(*BORDER, 200))
        draw_text(d, (kx + 8, ty0 + 35), kl, 10, color=(*MUTED, 240))
        draw_text(d, (kx + 8, ty0 + 50), kv, 16, color=(*kc, 255), bold=True)
        draw_text(d, (kx + 8, ty0 + 72), ks, 10, color=(*TEXT, 235))

    # 7-Task compact pill bar at bottom of telemetry card (`T0..T6`)
    pills = [
        ("task0_las_compile", "T0建图"),
        ("task1_outdoor_multistop_tour", "T1三态巡航"),
        ("task2_indoor_nofix_zero_motion_reloc", "T2室内零移"),
        ("task3_indoor_to_outdoor_rtk_nav", "T3跨场返程"),
        ("task4_barren_open_rtk_active_bootstrap", "T4无墙微动"),
        ("task5_nofix_featureless_safety_block", "T5安全拦截"),
        ("task6_cpp_gateway_estop_latch", "T6急停锁存"),
    ]
    px_p = tx0 + 14
    pw = 73
    for tid, lbl in pills:
        is_act = tid == rec["stage_id"]
        is_done = tid in completed_ids or tid == "task0_las_compile"
        fill_p = (24, 92, 128, 245) if is_act else ((24, 72, 54, 230) if is_done else (26, 36, 50, 200))
        out_p = (*CYAN, 255) if is_act else ((*MINT, 220) if is_done else (*BORDER, 180))
        txt_p = (*WHITE, 255) if (is_act or is_done) else (*MUTED, 200)
        d.rounded_rectangle((px_p, ty0 + 100, px_p + pw, ty0 + 123), radius=5, fill=fill_p, outline=out_p, width=1)
        draw_text(d, (px_p + pw // 2, ty0 + 111), lbl, 10, color=txt_p, bold=is_act, anchor="mm")
        px_p += pw + 4

    return Image.alpha_composite(rgba, ov).convert("RGB")


# ---------------------------------------------------------------------------
# 6. Main Video Pipeline
# ---------------------------------------------------------------------------

def build_3d_video(
    las_dir: Path,
    artifact_dir: Path,
    font_regular: str,
    font_bold: str,
    *,
    stride: int = 8,
    max_points: int = 5_500_000,
    ffmpeg_bin: str | None = None,
) -> dict[str, Any]:
    global FONTS
    FONTS = (font_regular, font_bold)
    v2d.FONTS = (font_regular, font_bold)
    ffmpeg_exe = v2d._resolve_ffmpeg(ffmpeg_bin)

    t0 = time.perf_counter()
    summary = json.loads((artifact_dir / "summary.json").read_text(encoding="utf-8"))
    timeline = [
        json.loads(line)
        for line in (artifact_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    twin_dir = artifact_dir / "twin_render"
    meta = json.loads((twin_dir / "twin_meta.json").read_text(encoding="utf-8"))
    anchor_xyz = tuple(float(v) for v in meta["anchor_projected_xyz"])
    dem_bounds = tuple(float(v) for v in meta["bounds"])
    dem_res = float(meta["dem_resolution_m"])
    dem = np.fromfile(twin_dir / "dem_f32.bin", dtype=np.float32).reshape((int(meta["dem_height"]), int(meta["dem_width"])))

    # 1. Load millions of real 3D RGB LAS points
    xyz, rgb, is_gnd = load_3d_rgb_las_cloud(
        las_dir, anchor_xyz, dem, dem_bounds, dem_res, stride=stride, max_points=max_points
    )
    t_load = time.perf_counter() - t0
    print(f"[3D-RGB] Loaded {len(xyz):,} true-color 3D LAS points in {t_load:.2f}s", flush=True)

    # 2. Initialize RTX ModernGL renderer + 2D Local Map helper
    renderer = Real3DRgbRenderer(xyz, rgb, is_gnd)
    las_map = v2d.LasMapCanvas(twin_dir, summary)
    # Compact global minimap (without big legend bar)
    mini_raw, mini_to_px, _ = las_map.make_viewport(210, 162, (-42.0, 2.0, 28.0, 62.0))
    # Crop away the bottom legend bar? Better: just build clean tiny map directly from las_map.full_img!
    vx0, vy0, vx1, vy1 = -42.0, 2.0, 28.0, 62.0
    px0 = max(0, int((vx0 - las_map.xmin) / las_map.res))
    px1 = min(las_map.w, int(math.ceil((vx1 - las_map.xmin) / las_map.res)))
    py_top = max(0, las_map.h - int(math.ceil((vy1 - las_map.ymin) / las_map.res)))
    py_bot = min(las_map.h, las_map.h - int((vy0 - las_map.ymin) / las_map.res))
    crop = las_map.full_img.crop((px0, py_top, px1, py_bot))
    span_x = (px1 - px0) * las_map.res
    span_y = (py_bot - py_top) * las_map.res
    mscale = min(210 / span_x, 162 / span_y)
    mrw, mrh = int(round(span_x * mscale)), int(round(span_y * mscale))
    moff_x, moff_y = (210 - mrw) // 2, (162 - mrh) // 2
    mini_global = Image.new("RGB", (210, 162), (16, 24, 35))
    mini_global.paste(crop.resize((mrw, mrh), Image.Resampling.NEAREST), (moff_x, moff_y))
    m_real_x0 = las_map.xmin + px0 * las_map.res
    m_real_y1 = las_map.ymin + (las_map.h - py_top) * las_map.res
    def clean_mini_to_px(wx_v: float, wy_v: float) -> tuple[float, float]:
        return moff_x + (wx_v - m_real_x0) * mscale, moff_y + (m_real_y1 - wy_v) * mscale

    stage_order = [
        "task1_outdoor_multistop_tour",
        "task2_indoor_nofix_zero_motion_reloc",
        "task3_indoor_to_outdoor_rtk_nav",
        "task4_barren_open_rtk_active_bootstrap",
        "task5_nofix_featureless_safety_block",
        "task6_cpp_gateway_estop_latch",
    ]
    stage_first_t: dict[str, float] = {}
    for rec in timeline:
        stage_first_t.setdefault(rec["stage_id"], rec["t_rel_s"])

    out_mp4 = artifact_dir / "sdd077-real-field-3d-rgb-experiment.mp4"
    cmd = [
        ffmpeg_exe, "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo",
        "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
        "-i", "-",
        "-an",
        "-vcodec", "libx264", "-preset", "medium", "-crf", "24",
        "-maxrate", "6500k", "-bufsize", "13000k",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None

    total_frames = 0
    def write_frame(img: Image.Image, repeat: int = 1) -> None:
        nonlocal total_frames
        raw = img.tobytes()
        for _ in range(repeat):
            proc.stdin.write(raw)
            total_frames += 1

    # --- Segment 0: Sweeping High-Altitude Aerial 3D RGB Drone Establishing Shot (3.5 s = 70 frames) ---
    # Starts high above all rooftops (46m over west plaza/track) and descends smoothly behind the rover.
    first_rec = next(r for r in timeline if r["stage_id"] == "task1_outdoor_multistop_tour")
    fx, fy, fyaw = first_rec["world"]
    fz = sample_dem_z(dem, dem_bounds, dem_res, fx, fy)
    rover_init = build_rover_mesh_world(fx, fy, fz, fyaw, (0.28, 0.96, 0.66))
    lines_init = build_3d_overlay_lines(first_rec, [], fz, dem, dem_bounds, dem_res, summary["real_las_field_import"]["landmarks"])
    aerial_frames = FPS * 3 + 10
    for k in range(aerial_frames):
        u = k / max(1, aerial_frames - 1)
        s = u * u * (3.0 - 2.0 * u)
        start_eye = np.array([-46.0, 26.0, fz + 42.0], dtype=np.float32)
        end_eye = np.array([fx - 6.6 * math.cos(fyaw), fy - 6.6 * math.sin(fyaw), fz + 3.15], dtype=np.float32)
        start_tgt = np.array([-8.0, 40.0, fz + 2.0], dtype=np.float32)
        end_tgt = np.array([fx + 4.2 * math.cos(fyaw), fy + 4.2 * math.sin(fyaw), fz + 1.15], dtype=np.float32)
        # Subtle lateral arc during descent
        arc_x = -8.0 * math.sin(math.pi * s)
        cam_e = start_eye * (1.0 - s) + end_eye * s + np.array([arc_x, 0.0, 4.0 * math.sin(math.pi * s)], dtype=np.float32)
        cam_t = start_tgt * (1.0 - s) + end_tgt * s
        img3d, mvp = renderer.render_3d(
            cam_e,
            cam_t,
            rover_init,
            lines_init,
            hide_structures=False,
            pt_scale=220.0 * (1.0 - s) + 180.0 * s,
        )
        frame = composite_3d_hud(
            img3d, mvp, las_map, mini_global, clean_mini_to_px, first_rec, [], summary,
            dem, dem_bounds, dem_res, {"task0_las_compile"}, 0.0, aerial_intro=True,
        )
        write_frame(frame, 1)
        if k == 10:
            frame.save(artifact_dir / "sdd077-3d-rgb-aerial.png")

    # --- Segments 1..6: Cinematic Below-Canopy 3rd-Person Chase-Cam Through Real 3D RGB Campus ---
    completed_ids: set[str] = {"task0_las_compile"}
    trail_3d: list[tuple[float, float, float]] = []
    trail_2d: list[tuple[float, float]] = []
    prev_stage = None

    # Smooth spring-damped chase camera (`6.6 m` behind, `3.15 m` high, looking `4.2 m` ahead -> rover framed in lower-center third!)
    cam_eye = np.array([fx - 6.6 * math.cos(fyaw), fy - 6.6 * math.sin(fyaw), fz + 3.15], dtype=np.float32)
    cam_tgt = np.array([fx + 4.2 * math.cos(fyaw), fy + 4.2 * math.sin(fyaw), fz + 1.15], dtype=np.float32)
    cover_saved = False
    indoor_snap_saved = False
    orbit_tick = 0

    for idx, rec in enumerate(timeline):
        sid = rec["stage_id"]
        if sid not in stage_order:
            continue
        if sid != prev_stage:
            if prev_stage is not None:
                completed_ids.add(prev_stage)
            if sid in ("task1_outdoor_multistop_tour", "task2_indoor_nofix_zero_motion_reloc",
                       "task4_barren_open_rtk_active_bootstrap", "task5_nofix_featureless_safety_block"):
                trail_3d = []
                trail_2d = []
                wx0, wy0, wyaw0 = rec["world"]
                wz0 = sample_dem_z(dem, dem_bounds, dem_res, wx0, wy0)
                cam_eye = np.array([wx0 - 6.6 * math.cos(wyaw0), wy0 - 6.6 * math.sin(wyaw0), wz0 + 3.15], dtype=np.float32)
                cam_tgt = np.array([wx0 + 4.2 * math.cos(wyaw0), wy0 + 4.2 * math.sin(wyaw0), wz0 + 1.15], dtype=np.float32)
            prev_stage = sid
            orbit_tick = 0

        wx, wy, wyaw = rec["world"]
        wz = sample_dem_z(dem, dem_bounds, dem_res, wx, wy)
        trail_3d.append((wx, wy, wz))
        trail_2d.append((wx, wy))

        is_long = sid in ("task1_outdoor_multistop_tour", "task3_indoor_to_outdoor_rtk_nav")
        if is_long and not rec.get("banner") and (idx % 2 == 1):
            continue
        n_sub = 1 if is_long else 4
        if rec.get("banner") and is_long:
            n_sub = 2

        # Beacon color by GNSS / alert state
        fix_q = rec["gnss"][0]
        if sid in ("task5_nofix_featureless_safety_block", "task6_cpp_gateway_estop_latch"):
            b_rgb = (1.0, 0.25, 0.22)
        elif fix_q == 4:
            b_rgb = (0.22, 0.98, 0.62)
        elif fix_q == 5:
            b_rgb = (1.0, 0.78, 0.26)
        else:
            b_rgb = (1.0, 0.36, 0.32)

        rover_verts = build_rover_mesh_world(wx, wy, wz, wyaw, b_rgb)
        line_verts = build_3d_overlay_lines(
            rec, trail_3d, wz, dem, dem_bounds, dem_res, summary["real_las_field_import"]["landmarks"]
        )
        st_elapsed = max(0.0, rec["t_rel_s"] - stage_first_t.get(sid, rec["t_rel_s"]))
        hide_struct = bool(rec.get("featureless", False))

        for _sub in range(n_sub):
            orbit_tick += 1
            if not is_long:
                ang = wyaw + math.pi + 0.32 * math.sin(orbit_tick * 0.08)
                des_eye = np.array([wx + 6.4 * math.cos(ang), wy + 6.4 * math.sin(ang), wz + 3.0], dtype=np.float32)
                des_tgt = np.array([wx + 2.0 * math.cos(wyaw), wy + 2.0 * math.sin(wyaw), wz + 1.0], dtype=np.float32)
            else:
                des_eye = np.array([wx - 6.6 * math.cos(wyaw), wy - 6.6 * math.sin(wyaw), wz + 3.15], dtype=np.float32)
                des_tgt = np.array([wx + 4.2 * math.cos(wyaw), wy + 4.2 * math.sin(wyaw), wz + 1.15], dtype=np.float32)

            alpha = 0.22 if is_long else 0.18
            cam_eye = cam_eye * (1.0 - alpha) + des_eye * alpha
            cam_tgt = cam_tgt * (1.0 - alpha) + des_tgt * alpha

            img3d, mvp = renderer.render_3d(
                cam_eye, cam_tgt, rover_verts, line_verts,
                hide_structures=hide_struct,
                pt_scale=180.0,
            )
            frame = composite_3d_hud(
                img3d, mvp, las_map, mini_global, clean_mini_to_px, rec, trail_2d, summary,
                dem, dem_bounds, dem_res, completed_ids, st_elapsed, aerial_intro=False,
            )
            write_frame(frame, 1)

            if not cover_saved and sid == "task1_outdoor_multistop_tour" and rec["dist_m"] >= 18.0:
                frame.save(artifact_dir / "sdd077-3d-rgb-cover.png")
                cover_saved = True
            if not indoor_snap_saved and sid == "task2_indoor_nofix_zero_motion_reloc":
                frame.save(artifact_dir / "sdd077-3d-rgb-indoor.png")
                indoor_snap_saved = True

    completed_ids.update(stage_order)
    # Closing Resource Charts Card (3.0 s)
    charts_path = artifact_dir / "sdd077-orin-nx-resource-charts.png"
    if charts_path.is_file():
        charts_img = Image.open(charts_path).convert("RGB")
        write_frame(charts_img, FPS * 3)

    proc.stdin.close()
    stderr_out = proc.stderr.read().decode("utf-8", errors="replace")
    ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"ffmpeg failed (rc={ret}): {stderr_out[-1200:]}")

    elapsed = time.perf_counter() - t0
    out_meta = {
        "video_file": out_mp4.name,
        "resolution": f"{W}x{H}",
        "fps": FPS,
        "frames": total_frames,
        "duration_s": round(total_frames / FPS, 2),
        "size_mb": round(out_mp4.stat().st_size / 2**20, 2),
        "rendered_3d_rgb_points": int(len(xyz)),
        "render_elapsed_s": round(elapsed, 2),
        "snapshots": [
            "sdd077-3d-rgb-aerial.png",
            "sdd077-3d-rgb-cover.png",
            "sdd077-3d-rgb-indoor.png",
        ],
    }
    (artifact_dir / "video-3d-rgb-manifest.json").write_text(
        json.dumps(out_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return out_meta


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--las-dir", type=Path, required=True)
    ap.add_argument("--artifact-dir", type=Path, required=True)
    ap.add_argument("--font", required=True)
    ap.add_argument("--bold-font", required=True)
    ap.add_argument("--stride", type=int, default=8)
    ap.add_argument("--max-points", type=int, default=5_500_000)
    ap.add_argument("--ffmpeg", default=None)
    args = ap.parse_args()
    res = build_3d_video(
        args.las_dir,
        args.artifact_dir,
        args.font,
        args.bold_font,
        stride=args.stride,
        max_points=args.max_points,
        ffmpeg_bin=args.ffmpeg,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
