"""Publish one immutable occupancy map and its provenance at the end of a bounded operation."""
import array
import base64
import hashlib
import json
import math
import mmap
import os
from pathlib import Path
import tempfile
import threading


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


# Valid signed int8 occupancy values [-1..100] correspond to unsigned bytes {0..100, 255}.
_VALID_CELL_UNSIGNED = bytes([*range(0, 101), 255])
_ZERO_CLAMP_TABLE = bytes([0 if b == 255 else b for b in range(256)])


class SharedGridRing:
    """Bounded POSIX /dev/shm mmap ring buffer for zero-JSON binary grid handoff."""

    SLOT_BYTES = 262_144  # Supports grids up to 512x512 (262,144 int8 cells)
    NUM_SLOTS = 8

    def __init__(self, shm_dir: str | os.PathLike | None = None, prefix: str = "edge_grid_ring"):
        self._lock = threading.Lock()
        self._slot = 0
        self._prefix = str(prefix)
        self._path: str | None = None
        self._fd: int | None = None
        self._mm: mmap.mmap | None = None
        if shm_dir is not None:
            d = str(shm_dir)
            self._shm_dir = d
            self._enabled = os.path.isdir(d) and os.access(d, os.W_OK)
        else:
            self._shm_dir = "/dev/shm"
            self._enabled = os.name == "posix" and os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK)

    def _ensure_open(self) -> bool:
        if not self._enabled:
            return False
        if self._mm is not None:
            return True
        try:
            path = os.path.join(self._shm_dir, f"{self._prefix}_{os.getpid()}.bin")
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            total = self.SLOT_BYTES * self.NUM_SLOTS
            if os.name == "posix":
                os.ftruncate(fd, total)
            else:
                os.lseek(fd, total - 1, os.SEEK_SET)
                os.write(fd, b"\x00")
            mm = mmap.mmap(fd, total, access=mmap.ACCESS_WRITE)
            self._path, self._fd, self._mm = path, fd, mm
            return True
        except OSError:
            self._enabled = False
            return False

    def close(self) -> None:
        with self._lock:
            if self._mm is not None:
                try:
                    self._mm.close()
                except Exception:
                    pass
                self._mm = None
            if self._fd is not None:
                try:
                    os.close(self._fd)
                except OSError:
                    pass
                self._fd = None

    def write(self, raw_bytes: bytes) -> dict | None:
        n = len(raw_bytes)
        if n == 0 or n > self.SLOT_BYTES:
            return None
        with self._lock:
            if not self._ensure_open() or self._mm is None or self._path is None:
                return None
            slot = self._slot
            self._slot = (slot + 1) % self.NUM_SLOTS
            offset = slot * self.SLOT_BYTES
            self._mm[offset : offset + n] = raw_bytes
            digest16 = hashlib.blake2s(raw_bytes, digest_size=8).hexdigest()
            return {"path": self._path, "offset": offset, "size": n, "tag": digest16}


_SHM_RING = SharedGridRing()


def _raw_bytes_from_shm(spec: dict) -> bytes | None:
    if not isinstance(spec, dict):
        return None
    path = spec.get("path")
    offset = spec.get("offset")
    size = spec.get("size")
    tag = spec.get("tag")
    if (
        not isinstance(path, str)
        or not path.startswith("/dev/shm/edge_grid_ring_")
        or type(offset) is not int
        or type(size) is not int
        or offset < 0
        or not 1 <= size <= 262_144
    ):
        return None
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            st = os.fstat(fd)
            if offset + size > st.st_size:
                return None
            with mmap.mmap(fd, st.st_size, access=mmap.ACCESS_READ) as mm:
                data = mm[offset : offset + size]
        finally:
            os.close(fd)
        if isinstance(tag, str) and hashlib.blake2s(data, digest_size=8).hexdigest() != tag:
            return None
        return data
    except OSError:
        return None


def grid_cells_bytes(grid: dict) -> bytes:
    """Extract validated raw signed-int8 bytes from any v1/v2 Grid dict in C speed."""
    if not isinstance(grid, dict):
        raise ValueError("invalid_grid_geometry")
    # If a caller explicitly attached `cells` onto a copied binary grid dict (`{**raw, "cells": ...}`),
    # honor the explicit `cells` override rather than stale `cells_bin`/`cells_b64`/`shm_grid`.
    has_explicit_cells = "cells" in grid
    raw: bytes | None = None
    if not has_explicit_cells:
        cbin = grid.get("cells_bin")
        if isinstance(cbin, (bytes, bytearray, memoryview)):
            raw = bytes(cbin)
        elif isinstance(cbin, array.array) and cbin.typecode == "b":
            raw = cbin.tobytes()
        if raw is None and "shm_grid" in grid:
            raw = _raw_bytes_from_shm(grid["shm_grid"])
        if raw is None and isinstance(grid.get("cells_b64"), str):
            try:
                raw = base64.b64decode(grid["cells_b64"], validate=True)
            except Exception as exc:
                raise ValueError("invalid_grid_values") from exc
        if raw is not None:
            if raw.translate(None, _VALID_CELL_UNSIGNED):
                raise ValueError("invalid_grid_values")
            return raw

    cells = grid.get("cells")
    if isinstance(cells, array.array) and cells.typecode == "b":
        raw = cells.tobytes()
        if raw.translate(None, _VALID_CELL_UNSIGNED):
            raise ValueError("invalid_grid_values")
        return raw
    if isinstance(cells, (bytes, bytearray)):
        raw = bytes(cells)
        if raw.translate(None, _VALID_CELL_UNSIGNED):
            raise ValueError("invalid_grid_values")
        return raw
    if not isinstance(cells, (list, tuple)):
        raise ValueError("invalid_grid_values")
    if any(type(v) is not int or not -1 <= v <= 100 for v in cells):
        raise ValueError("invalid_grid_values")
    arr = array.array("b", cells)
    return arr.tobytes()


def grid_cells_view(grid: dict) -> array.array:
    """Return compact 1-byte-per-cell signed int8 array ('b') from any v1/v2 Grid dict."""
    if isinstance(grid, dict) and "cells" not in grid:
        cbin = grid.get("cells_bin")
        if isinstance(cbin, array.array) and cbin.typecode == "b":
            raw = cbin.tobytes()
            if raw.translate(None, _VALID_CELL_UNSIGNED):
                raise ValueError("invalid_grid_values")
            return cbin
    cells = grid.get("cells") if isinstance(grid, dict) else None
    if isinstance(cells, array.array) and cells.typecode == "b":
        raw = cells.tobytes()
        if raw.translate(None, _VALID_CELL_UNSIGNED):
            raise ValueError("invalid_grid_values")
        return cells
    raw = grid_cells_bytes(grid)
    out = array.array("b")
    out.frombytes(raw)
    return out


def clamp_negative_cells_to_free(grid: dict) -> dict:
    """Return a copy of grid where unknown (-1) cells are clamped to 0 in C speed."""
    raw = grid_cells_bytes(grid)
    clamped = raw.translate(_ZERO_CLAMP_TABLE)
    out = {k: v for k, v in grid.items() if k not in ("cells", "cells_b64", "shm_grid")}
    out["cells_bin"] = clamped
    return out


def pack_grid_wire(grid: dict, *, use_shm: bool = True) -> dict:
    """Pack a Grid dict for JSON-free-of-large-arrays wire/checkpoint transport."""
    if not isinstance(grid, dict) or ("cells" not in grid and "cells_bin" not in grid and "cells_b64" not in grid):
        return grid
    if os.environ.get("EDGE_DISABLE_BINARY_GRID") == "1":
        return materialize_grid_cells_list(grid)
    raw = grid_cells_bytes(grid)
    out = {k: v for k, v in grid.items() if k not in ("cells", "cells_bin", "shm_grid")}
    out["cells_b64"] = base64.b64encode(raw).decode("ascii")
    if use_shm:
        shm = _SHM_RING.write(raw)
        if shm is not None:
            out["shm_grid"] = shm
    return out


def pack_payload_grids_wire(payload: dict, *, use_shm: bool = True) -> dict:
    """Convert any nested grid fields in an HTTP request/response into binary/shm form."""
    if not isinstance(payload, dict) or os.environ.get("EDGE_DISABLE_BINARY_GRID") == "1":
        return payload
    out = dict(payload)
    for key in ("grid", "published_grid", "live_grid", "corridor_grid", "indoor_reloc_grid"):
        val = out.get(key)
        if isinstance(val, dict) and ("width" in val and "height" in val):
            out[key] = pack_grid_wire(val, use_shm=use_shm)
    return out


def materialize_grid_cells_list(grid: dict | None) -> dict | None:
    """Materialize legacy `cells: list[int]` when serving external HTTP UI / status consumers."""
    if not isinstance(grid, dict):
        return grid
    if isinstance(grid.get("cells"), list):
        if "cells_bin" not in grid and "shm_grid" not in grid:
            return grid
        out = {k: v for k, v in grid.items() if k not in ("cells_bin", "shm_grid", "cells_b64")}
        return out
    if "cells_bin" in grid or "cells_b64" in grid or "shm_grid" in grid or isinstance(grid.get("cells"), array.array):
        arr = grid_cells_view(grid)
        out = {k: v for k, v in grid.items() if k not in ("cells_bin", "shm_grid", "cells_b64")}
        out["cells"] = arr.tolist()
        return out
    return grid


def sanitize_checkpoint_rows(rows: dict) -> dict:
    """Ensure durable JSON checkpoints convert any in-memory `cells_bin` bytes to compact `cells_b64`."""
    if not isinstance(rows, dict):
        return rows
    out = {}
    grid_keys = ("grid", "loaded", "indoor_reloc_grid", "raw_map_subgrid")
    for row_id, row in rows.items():
        if not isinstance(row, dict):
            out[row_id] = row
            continue
        needs_copy = any(
            isinstance(row.get(gk), dict) and ("cells_bin" in row[gk] or "shm_grid" in row[gk] or "cells" in row[gk])
            for gk in grid_keys
        ) or (
            isinstance(row.get("publish_input"), dict)
            and isinstance(row["publish_input"].get("grid"), dict)
        )
        if not needs_copy:
            out[row_id] = row
            continue
        rc = dict(row)
        for gk in grid_keys:
            gv = rc.get(gk)
            if isinstance(gv, dict) and ("width" in gv and "height" in gv):
                rc[gk] = pack_grid_wire(gv, use_shm=False)
        pub = rc.get("publish_input")
        if isinstance(pub, dict) and isinstance(pub.get("grid"), dict):
            pc = dict(pub)
            pc["grid"] = pack_grid_wire(pub["grid"], use_shm=False)
            rc["publish_input"] = pc
        out[row_id] = rc
    return out


class Grid:
    """The same ROS row-major layout and origin convention as the map viewer."""

    def __init__(self, grid):
        self.width, self.height = grid["width"], grid["height"]
        self.resolution = grid["resolution"]
        self.frame = grid["frame"]
        if (type(self.width) is not int or type(self.height) is not int
                or not 1 <= self.width <= 4096 or not 1 <= self.height <= 4096
                or self.width*self.height > 262144 or not finite(self.resolution)
                or not 0.001 <= self.resolution <= 1000 or not isinstance(self.frame, str)
                or not self.frame.strip() or len(self.frame) > 200):
            raise ValueError("invalid_grid_geometry")
        self.ox, self.oy, self.yaw = grid["origin"]
        if not all(finite(v) for v in (self.ox, self.oy, self.yaw)):
            raise ValueError("invalid_grid_origin")
        height_offset = grid.get("origin_z", 0)
        if not finite(height_offset) or abs(height_offset) > 1e-6:
            raise ValueError("nonplanar_grid_origin")
        self.c, self.s = math.cos(self.yaw), math.sin(self.yaw)
        self.cells = grid_cells_view(grid)
        if len(self.cells) != self.width * self.height:
            raise ValueError("invalid_grid_values")

    def local(self, point):
        dx, dy = point[0]-self.ox, point[1]-self.oy
        return ((self.c*dx+self.s*dy)/self.resolution, (-self.s*dx+self.c*dy)/self.resolution)

    def index(self, point):
        u, v = self.local(point)
        x, y = math.floor(u), math.floor(v)
        return y*self.width+x if 0 <= x < self.width and 0 <= y < self.height else -1

    def center(self, index):
        x = (index % self.width+.5)*self.resolution
        y = (index // self.width+.5)*self.resolution
        return [self.ox+self.c*x-self.s*y, self.oy+self.s*x+self.c*y]

    def neighbors(self, i):
        x = i % self.width
        if x+1 < self.width:
            yield i+1
        if i+self.width < len(self.cells):
            yield i+self.width
        if x:
            yield i-1
        if i >= self.width:
            yield i-self.width


def clearance_mask(grid, radius_m):
    """Traversable cells after conservative square inflation of obstacles, unknowns and map edges."""
    if not finite(radius_m) or radius_m < 0:
        raise ValueError("invalid_footprint_radius")
    w, h = grid.width, grid.height
    pad = math.ceil(radius_m/grid.resolution)
    safe = bytearray(w*h)
    if 2*pad >= min(w, h):
        return safe, pad
    if pad == 0:
        return bytearray(cell == 0 for cell in grid.cells), pad
    from edge_contracts.fast_grid_native import native_clearance_mask
    native_safe = native_clearance_mask(grid.cells, w, h, pad)
    if native_safe is not None:
        return native_safe, pad
    stride = w+1
    prefix = [0]*(stride*(h+1))
    cells = grid.cells
    for y in range(h):
        row_sum = 0
        row_off = y * w
        p_cur = (y + 1) * stride
        p_prev = y * stride
        for x in range(w):
            row_sum += cells[row_off + x] != 0
            prefix[p_cur + x + 1] = prefix[p_prev + x + 1] + row_sum
    for y in range(pad, h-pad):
        top, bottom = (y-pad)*stride, (y+pad+1)*stride
        row_off = y * w
        for x in range(pad, w-pad):
            left, right = x-pad, x+pad+1
            safe[row_off + x] = prefix[bottom+right]-prefix[top+right]-prefix[bottom+left]+prefix[top+left] == 0
    return safe, pad


def _json(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                       separators=(",", ":"))+"\n").encode("utf-8")


def _sync_directory(directory):
    if os.name == "posix":
        fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def save_map(destination, grid, *, metadata):
    """Write Nav2 trinary PGM/YAML, original cells and a manifest with SHA256.

    Replaying an operation with the identical payload returns its verified manifest.
    A destination conflict or a damaged original raises ValueError. No file is replaced.
    """
    g = Grid(grid)
    for key in ("robot_id","calibration_id","operation_id","state","reason"):
        if not isinstance(metadata.get(key), str) or not metadata[key].strip():
            raise ValueError("missing_map_metadata:"+key)
    if type(metadata.get("stamp_ns")) is not int or metadata["stamp_ns"] <= 0:
        raise ValueError("invalid_map_stamp")
    data = {"frame":g.frame, "origin":[g.ox,g.oy,g.yaw], "width":g.width, "height":g.height,
            "resolution":g.resolution, "cells":g.cells.tolist()}
    # PGM row zero is the top row. ROS cell zero is in the bottom row.
    pixels = bytearray()
    for y in reversed(range(g.height)):
        pixels.extend(205 if v<0 else (254 if v==0 else 0)
                      for v in g.cells[y*g.width:(y+1)*g.width])
    files = {"occupancy.json":_json(data),
             "map.pgm":f"P5\n{g.width} {g.height}\n255\n".encode("ascii")+pixels,
             "map.yaml":("image: map.pgm\nmode: trinary\n"
                         f"resolution: {g.resolution}\norigin: {json.dumps(data['origin'])}\n"
                         "negate: 0\noccupied_thresh: 0.65\nfree_thresh: 0.196\n").encode("ascii")}
    manifest = {"schema_version":1, "frame":g.frame, "origin":data["origin"],
                "resolution":g.resolution, "width":g.width, "height":g.height,
                "known_cells":sum(v>=0 for v in g.cells), "total_cells":len(g.cells),
                "metadata":metadata, "sha256":{k:hashlib.sha256(v).hexdigest() for k,v in files.items()}}
    files["manifest.json"] = _json(manifest)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    def verify_existing():
        for name, expected in files.items():
            path = destination/name
            if not path.is_file() or path.read_bytes() != expected:
                raise ValueError("map_artifact_conflict")
        return manifest

    if destination.exists():
        return verify_existing()
    with tempfile.TemporaryDirectory(prefix=".map-stage-", dir=destination.parent) as tmp:
        stage = Path(tmp)/"map"
        stage.mkdir()
        for name, value in files.items():
            with (stage/name).open("wb") as out:
                out.write(value)
                out.flush()
                os.fsync(out.fileno())
        _sync_directory(stage)
        try:
            stage.rename(destination)
        except OSError:
            if not destination.is_dir():
                raise
            return verify_existing()
        _sync_directory(destination.parent)
    return manifest
