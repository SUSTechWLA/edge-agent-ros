"""Use the project's LAS twin directly as a MuJoCo collision height field."""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET

from tests.system.sdd106_arm_fixture import model_for as assemble

DEM_HASH = "5f3964b49795e523ea1011ac10930dd82623ea39aa4af534e8fd35531b4fbecf"


def model_for(mj, arm, twin, start, *, configure):
    """No plane or generated elevation. Translate the entire native 1 m grid."""
    import numpy as np

    h, w, r = twin.dem_h, twin.dem_w, twin.dem_res
    heights = np.asarray(twin.dem, dtype=np.float64).reshape((h, w))
    x0, y0 = twin.xmin+r/2-start[0], twin.ymin+r/2-start[1]
    bottom = float(heights.min())
    depth = float(heights.max())-bottom
    if not math.isfinite(depth) or depth <= 0:
        raise ValueError("invalid_ground_grid")

    def floor(x, y):
        # MuJoCo splits cells along the bottom-left to top-right diagonal.
        a, b = (x-x0)/r, (y-y0)/r
        i, j = math.floor(a), math.floor(b)
        if not 0 <= i < w-1 or not 0 <= j < h-1:
            raise ValueError("outside_scan")
        u, v = a-i, b-j
        return float(heights[j,i]*(1-max(u,v)) + heights[j+1,i+1]*min(u,v)
                     + heights[j,i+1]*max(0.,u-v) + heights[j+1,i]*max(0.,v-u))

    zero = floor(0., 0.)
    probes = [(0., 0.)]
    def scene(root):
        configure(root)
        # The full 160 m survey otherwise pushes the default near plane past the arm.
        ET.SubElement(ET.SubElement(root, "visual"), "map", znear=".00002", zfar="2")
        world = root.find("worldbody")
        world.remove(world.find("geom[@type='plane']"))
        sx, sy = (w-1)*r/2, (h-1)*r/2
        ET.SubElement(root.find("asset"), "hfield", name="survey", nrow=str(h), ncol=str(w),
                      size=f"{sx} {sy} {depth} .2")
        ET.SubElement(world, "geom", name="survey", type="hfield", hfield="survey",
                      pos=f"{x0+sx} {y0+sy} {bottom-zero}", friction="1 .003 .001")
        for element in world:
            if element.get("name", "").startswith(("pickup", "drop", "item", "cell", "extension_")):
                x, y, z = map(float, element.get("pos").split())
                element.set("pos", f"{x} {y} {z+floor(x,y)-zero}")
                if element.get("name").startswith(("pickup", "drop")):
                    probes.append((x,y))

    model, count = assemble(mj, arm, twin, start, configure=scene)
    model.hfield_data[:] = ((heights-bottom)/depth).ravel()
    d = mj.MjData(model)
    mj.mj_forward(model, d)
    for x,y in probes:
        dist = mj.mj_rayHfield(model, d, model.geom("survey").id,
                              np.array([x,y,depth+1]), np.array([0.,0.,-1.]))
        if dist < 0 or abs(depth+1-dist - (floor(x,y)-zero)) > 1e-5:
            raise ValueError(f"ground registration error at {x,y}: {depth+1-dist} vs {floor(x,y)-zero}")
    return model, count
