"""Backwards-compatible re-export shim for perception.slam_map_builder (SDD-065/069)."""
from perception.slam_map_builder import (  # noqa: F401
    build_semantic_map_from_livo_points,
    build_semantic_map_from_point_cloud,
    encode_rgb_png,
    load_colored_point_cloud,
)
