"""SDD-137. Render the post-run, observer-only backdrop from the recorded SDD-136 model.

Run in the offline renderer image with overhead.ps1. Only the RGB WebP is published.
This projection never consumes the navigation plan, telemetry or LiDAR.
"""
import argparse
import ctypes as ct
from hashlib import sha256
import json
from pathlib import Path

W, H = 2580, 1440
PPM = 30
CENTER_X = 15
MODEL = Path("/scene/sdd133-scenarios/xlerobot.xml")
INPUTS = {
    MODEL: "0c0ad8280fa84fab3b58f88f8230a57d1fd3b078119b80de5dbb1747fc807e72",
    Path("/scene/sdd130-mjcf/final/xlerobot.xml"): "ab7d6360f2a15ffec0b4c3ebb3d3ae919b38de2d2bff202a671a2a4915b9fbcf",
    Path("/scene/sdd133-scenarios/thresholds.obj"): "b4aa32ad7e230c040d6a8f1e62a01afe0b4804e3e0ee7005cc552ff62d027ae3",
    Path("/sim/tests/system/sdd136_sim.py"): "becfb3712dff6127d731e94c6ff6832b9d304d1d2be61cf707edfb137f88d634",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def webp(pixels):
    """Encode the EGL buffer directly. OpenGL stores the lower row first."""
    import numpy as np
    lib = ct.CDLL("libwebp.so.7")
    lib.WebPEncodeRGB.restype = ct.c_size_t
    lib.WebPEncodeRGB.argtypes = [ct.c_void_p, ct.c_int, ct.c_int, ct.c_int, ct.c_float, ct.POINTER(ct.c_void_p)]
    lib.WebPFree.argtypes = [ct.c_void_p]
    start = np.ascontiguousarray(pixels[::-1])
    buf = ct.c_void_p()
    size = lib.WebPEncodeRGB(start.ctypes.data, W, H, W*3, 91., ct.byref(buf))
    require(size > 0 and buf, "WebP encoding failed")
    try:
        return ct.string_at(buf, size)
    finally:
        lib.WebPFree(buf)


def read_rgb(scene, context):
    import mujoco as mj
    import numpy as np
    pixels = np.empty((H, W, 3), dtype=np.uint8)
    rect = mj.MjrRect(0, 0, W, H)
    mj.mjr_render(rect, scene, context)
    mj.mjr_readPixels(pixels, None, rect, context)
    return pixels


def check_projection(scene, context, origin):
    """Independently draw markers in a blank scene. Report pixel-centre errors only."""
    import mujoco as mj
    import numpy as np
    points = [(0., 0.), (30., -1.2), (15., 0.), (-25., 21.), (55., -21.)]
    scene.flags[mj.mjtRndFlag.mjRND_SKYBOX] = False
    scene.ngeom = 0
    for x, y in points:
        marker = scene.geoms[scene.ngeom]
        mj.mjv_initGeom(marker, mj.mjtGeom.mjGEOM_SPHERE, np.array([.2, .2, .2]),
                        origin+[x,y,0.], np.eye(3).ravel(), np.array([1,0,0,1], np.float32))
        marker.emission = 1.
        scene.ngeom += 1
    check = read_rgb(scene, context)[::-1]
    mask = (check[:,:,0] > 180) & (check[:,:,1] < 32) & (check[:,:,2] < 32)
    v, u = np.nonzero(mask)
    errors = []
    for x, y in points:
        a = W/2 + PPM*(x-CENTER_X)
        b = H/2 - PPM*y
        sel = ((u+.5-a)**2 + (v+.5-b)**2) < 81
        require(sel.sum()>70, "missing projection marker")
        errors.append(float(np.hypot((u[sel]+.5).mean()-a, (v[sel]+.5).mean()-b)))
    require(max(errors)<.6, "unexpected orthographic offset")
    return errors


def render():
    import mujoco as mj
    import numpy as np
    from tests.system.sdd136_sim import load_scene
    require(mj.__version__ == "3.17.0", "unreviewed MuJoCo version")
    model, data = load_scene(MODEL, "plaza")
    mj.mj_step(model, data, nstep=400)
    mj.mj_forward(model, data)
    base = data.body("mobile")
    origin = base.xpos.copy()
    require(np.allclose(base.xmat.reshape(3,3), np.eye(3), atol=1e-6), "unexpected initial heading")
    # Hide only the robot subtree in this local drawing. Keep the environment untouched.
    bodies = {model.body("mobile").id}
    for i in range(model.nbody):
        if model.body_parentid[i] in bodies:
            bodies.add(i)
    hidden = np.isin(model.geom_bodyid, list(bodies))
    require(hidden.any(), "no robot subtree")
    model.geom_group[hidden] = 5
    model.vis.global_.offwidth, model.vis.global_.offheight = W, H
    model.vis.quality.offsamples = 4
    opt = mj.MjvOption()
    opt.geomgroup[3:] = 0
    opt.sitegroup[:] = 0
    camera = mj.MjvCamera()
    camera.lookat[:] = origin+[CENTER_X, 0., 0.]
    camera.distance = 85.
    camera.azimuth = 90.
    camera.elevation = -90.
    scene = mj.MjvScene(model, maxgeom=3000)
    mj.mjv_updateScene(model, data, opt, None, camera, mj.mjtCatBit.mjCAT_ALL, scene)
    require(0 < scene.ngeom < scene.maxgeom, "unexpected visual geometry")
    for eye in scene.camera:
        eye.pos[:] = origin+[CENTER_X, 0., 85.]
        eye.forward[:] = [0., 0., -1.]
        eye.up[:] = [0., 1., 0.]
        eye.orthographic = 1
        eye.frustum_center = 0.
        eye.frustum_top = H/(2*PPM)
        eye.frustum_bottom = -eye.frustum_top
        eye.frustum_near = .1
        eye.frustum_far = 180.
    scene.flags[mj.mjtRndFlag.mjRND_SHADOW] = False
    scene.flags[mj.mjtRndFlag.mjRND_REFLECTION] = False
    gl = mj.GLContext(W, H)
    try:
        gl.make_current()
        context = mj.MjrContext(model, mj.mjtFontScale.mjFONTSCALE_150.value)
        try:
            mj.mjr_setBuffer(mj.mjtFramebuffer.mjFB_OFFSCREEN, context)
            payload = webp(read_rgb(scene, context))
            metrics = dict(width=W, height=H, pixels_per_meter=PPM, geoms=scene.ngeom,
                           hidden_robot_geoms=int(hidden.sum()), bytes=len(payload), sha256=sha256(payload).hexdigest())
            metrics["projection_errors_px"] = check_projection(scene, context, origin)
            return payload, metrics
        finally:
            context.free()
    finally:
        gl.free()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for path, digest in INPUTS.items():
        require(sha256(path.read_bytes()).hexdigest()==digest, "unexpected offline input: "+path.name)
    payload, metrics = render()
    print(json.dumps(metrics, indent=2))
    require(len(payload)<2_000_000, "WebP exceeds size budget")
    path = Path("/output/harness-overview.webp")
    if args.check:
        require(path.read_bytes()==payload, "published image differs")
    else:
        path.write_bytes(payload)


if __name__ == "__main__":
    main()
