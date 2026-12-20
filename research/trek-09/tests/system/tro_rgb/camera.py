"""Isolated SDD-173 camera, generated from the station side only."""
import random

from tests.system.tro_mission.world import SEARCH, truth

REGIMES = ("open", "post", "covered")
METHODS = ("oracle", "first", "repeat", "shift")


def layout(seed):
    scene = truth(f"sign-{seed}", seed, SEARCH)
    rng = random.Random(99000 + seed)
    groups = [e["group"] for e in scene["entities"]]
    rng.shuffle(groups)
    for e, g in zip(scene["entities"], groups):
        e["group"] = g
    selected = rng.choice([e["node"] for e in scene["entities"] if e["group"] != "red"])
    return scene, selected


def capture(seed, node, obj, selected, condition, index):
    """Pinhole projection, fixed sign yaw, camera translated laterally on shot 2."""
    import cv2
    import numpy as np
    rng = random.Random(seed * 50 + int(node))
    width, height, focal = 192, 144, 190.
    z, offset, angle = rng.uniform(.50, 1.04), rng.uniform(-.032, .032), rng.uniform(-.83, .83)
    light = rng.uniform(.58, 1.1)
    camera = .069 if index == 2 else 0.
    background = np.full((height, width, 3), 142, np.uint8)
    if obj is not None:
        tile = np.full((120, 120, 3), 34, np.uint8)
        tile[:, :, ("blue", "green", "red").index(obj["group"])] = 217
        tile[17:103, 17:103] = 254
        lib = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        glyph = cv2.aruco.generateImageMarker(lib, int(obj["id"][1:]), 60)
        tile[30:90, 30:90] = glyph[:, :, None]
        corners = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]], dtype=float) * .122
        x, y = corners.T
        depth = z + np.sin(angle) * x
        proj = np.column_stack([96 + focal * (offset + x * np.cos(angle) - camera) / depth,
                                72 + focal * y / depth])
        transform = cv2.getPerspectiveTransform(np.float32([[0,0],[119,0],[119,119],[0,119]]),
                                               np.float32(proj))
        cv2.warpPerspective(tile, transform, (width, height), dst=background,
                            borderMode=cv2.BORDER_TRANSPARENT)
        if node == selected and condition != "open":
            # A vertical post at a fraction of sign depth, centered on its first sight line.
            ratio = rng.uniform(.32, .68)
            centre = round(96 + focal * (ratio * offset - camera) / (ratio * z))
            half = round(focal * (.011 if condition == "post" else .115) / (ratio * z))
            background[:, max(0, centre-half):max(0, centre+half+1)] = 89
    generator = np.random.default_rng(seed * 150 + 3 * int(node) + index)
    noise = generator.normal(0, 3, (height, width, 1))
    return np.clip(light * cv2.GaussianBlur(background, (3, 3), .5) + noise, 0, 255).astype("uint8")
