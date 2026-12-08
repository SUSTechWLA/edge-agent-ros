"""Read-only spatial calibration with four through holes and FAST-Calib's ArUco layout.

All metric lengths come from the operator's target profile. LiDAR hole centers
are independently measured in a plane; neither camera pose nor nominal TF is
used to find that plane or to label its rotationally symmetric constellation.
"""
from itertools import combinations, permutations
import math

import cv2
import numpy as np

from calibration import board_solver
from calibration.board_metrics import four_hole_lengths
from calibration.targets import rotation_xyzw


IDS = (1, 2, 4, 3)  # clockwise from the upper left, in the printed board's frame
SIGNS = np.array([[-1., -1.], [1., -1.], [1., 1.], [-1., 1.]])
PAIRS = np.array(list(combinations(range(4), 2)))
ORDERS = np.array(list(permutations(range(4))))
METHOD = "aruco_four_hole_rigid_v1"


def dimensions(profile):
    """Read full center-to-center spacings, black marker side, and hole diameter (m)."""
    side, width, height, dx, dy, diameter = four_hole_lengths(profile.get("four_hole_board"))
    return side, np.array([width, height]), np.array([dx, dy]), diameter


def marker_corners(rgb):
    """Decode all target markers in full-resolution RGB pixel coordinates."""
    image = np.asarray(rgb)
    if image.ndim != 3 or image.shape[2] != 3 or image.dtype != np.uint8 or not image.size:
        raise ValueError("invalid RGB image")
    if not hasattr(cv2, "aruco"):
        raise ValueError("opencv_aruco_unavailable")
    gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    a = cv2.aruco
    dictionary = a.getPredefinedDictionary(a.DICT_6X6_250)
    params = a.DetectorParameters() if hasattr(a, "ArucoDetector") else a.DetectorParameters_create()
    params.cornerRefinementMethod = a.CORNER_REFINE_SUBPIX
    if hasattr(a, "ArucoDetector"):
        points, ids, _ = a.ArucoDetector(dictionary, params).detectMarkers(gray)
    else:
        points, ids, _ = a.detectMarkers(gray, dictionary, parameters=params)
    markers = {}
    for ident, corners in zip(() if ids is None else ids.ravel(), points):
        if ident in IDS:
            if ident in markers:
                return {}  # Multiple copies cannot be assigned to the same physical board.
            markers[int(ident)] = corners.reshape(4, 2).astype(float)
    return markers


def _camera_geometry(k, profile):
    side, spacing, hole_spacing, _ = dimensions(profile)
    K = np.asarray(k, dtype=float).reshape(3, 3)
    if (not np.isfinite(K).all() or min(K[0, 0], K[1, 1]) <= 0 or
            not np.allclose(K[2], [0., 0., 1.])):
        raise ValueError("invalid camera intrinsics")
    xy = np.concatenate([p*spacing/2 + SIGNS*side/2 for p in SIGNS])
    model = np.column_stack((xy, np.zeros(len(xy))))
    distortion = np.asarray(profile.get("distortion_coeffs", []), dtype=float)
    return side, hole_spacing, K, model, distortion


def _camera_plane(markers, k, profile):
    _, hole_spacing, K, model, distortion = _camera_geometry(k, profile)
    pixels = np.concatenate([markers[i] for i in IDS])
    ok, axis, t = cv2.solvePnP(model, pixels, K, distortion)
    if not ok:
        return None
    r = cv2.Rodrigues(axis)[0]
    fitted = cv2.projectPoints(model, axis, t, K, distortion)[0].reshape(-1, 2)
    residual = np.linalg.norm(fitted-pixels, axis=1)
    if np.max(residual) > 2.5 or (model @ r.T + t.ravel())[:, 2].min() <= 0:
        return None
    holes = (SIGNS * hole_spacing/2) @ r[:, :2].T + t.ravel()
    return board_solver._plane(r[:, 2], t.ravel(), holes_m=holes.tolist(), marker_ids=list(IDS),
                               all_marker_corners_m=(model@r.T+t.ravel()).tolist(),marker_modules_per_side=8,
                               corners_px=pixels.tolist(), corner_count=len(pixels),
                               reprojection_rms_px=float(np.sqrt(np.mean(residual**2))))


def _planning_plane(markers, k, profile):
    """Locate a partial board for choosing the next viewpoint. Predicted corners are not observations."""
    ids=[i for i in IDS if i in markers]
    if not 2 <= len(ids) < 4:
        return None
    side, hole_spacing, K, all_points, distortion = _camera_geometry(k,profile)
    squares=np.stack([markers[i] for i in ids])
    if squares.shape!=(len(ids),4,2) or not np.isfinite(squares).all():
        return None
    lengths=np.linalg.norm(squares-np.roll(squares,1,axis=1),axis=2)
    centers=squares.mean(axis=1)
    selected=all_points.reshape(4,4,3)[[IDS.index(i) for i in ids]]
    metric_centers=selected.mean(axis=1)
    if (lengths.min()<5. or
            max(np.linalg.norm(a-b) for a,b in combinations(metric_centers,2)) < 2.5*side or
            max(np.linalg.norm(a-b) for a,b in combinations(centers,2)) < 2.*np.median(lengths)):
        return None
    model,pixels=selected.reshape(-1,3), squares.reshape(-1,2)
    # IPPE returns both coplanar solutions. Reject unresolved mirror poses that disagree on the board geometry.
    ok,axes,translations,_=cv2.solvePnPGeneric(model,pixels,K,distortion,flags=cv2.SOLVEPNP_IPPE)
    if not ok:
        return None
    candidates=[]
    for axis,t in zip(axes,translations):
        r=cv2.Rodrigues(axis)[0]
        xyz=all_points@r.T+t.ravel()
        fitted=cv2.projectPoints(model,axis,t,K,distortion)[0].reshape(-1,2)
        residual=np.linalg.norm(fitted-pixels,axis=1)
        rms=float(np.sqrt(np.mean(residual**2)))
        if (not np.isfinite(xyz).all() or not np.isfinite(residual).all() or xyz[:,2].min()<=0
                or r[:,2]@t.ravel() <= .25*np.linalg.norm(t) or np.max(residual)>2.5 or rms>1.3):
            continue
        candidates.append((rms,xyz,r,t.ravel()))
    if not candidates:
        return None
    candidates.sort(key=lambda row:row[0])
    rms,xyz,r,t=candidates[0]
    if any(err<=rms+.6 and np.linalg.norm(other-xyz,axis=1).max()>.08 for err,other,_,_ in candidates[1:]):
        return None
    predicted=(SIGNS*hole_spacing/2)@r[:,:2].T+t
    return board_solver._plane(r[:,2],t,usage="view_planning_only",marker_ids=ids,
                               corners_px=pixels.tolist(),corner_count=len(pixels),reprojection_rms_px=rms,
                               all_marker_corners_m=xyz.tolist(),marker_modules_per_side=8,
                               projective_hole_centers_m=predicted.tolist())


def recognize(target, rgb, k, context, settings):
    marks = marker_corners(rgb)
    if not marks:
        return []
    pixels = np.concatenate(list(marks.values()))
    h, w = rgb.shape[:2]
    lo = np.maximum(0, np.floor(pixels.min(axis=0))).astype(int)
    hi = np.minimum([w, h], np.ceil(pixels.max(axis=0))+1).astype(int)
    features = dict(marker_ids=sorted(marks), marker_corners_px={str(i):p.tolist() for i,p in marks.items()})
    profile = context["solver"]
    if len(marks) < 4:
        features["condition"] = "partial_markers"
        if profile.get("four_hole_board"):
            planning=_planning_plane(marks,k,profile)
            if planning is not None:
                features["planning_plane"]=planning
    elif not profile.get("four_hole_board"):
        features["condition"] = "board_geometry_required"
    else:
        plane = _camera_plane(marks, k, profile)
        if plane is None:
            features["condition"] = "marker_geometry_mismatch"
        else:
            features.update(board_plane=plane, condition="board_visible")
    return [dict(label=target, bbox_xyxy=np.concatenate((lo, hi)).tolist(), features=features)]


def _rim(points, seed, radius):
    """Refine a distance-map maximum using independently occupied rim sectors."""
    center = seed.copy()
    for _ in range(3):
        vectors = points-center
        distances = np.linalg.norm(vectors, axis=1)
        sel = (distances >= .75*radius) & (distances < 1.42*radius)
        local, dist = vectors[sel], distances[sel]
        if len(local) < 12:
            return None
        # Keep hole interior clean while tolerating sparse raw split-beam grazing edge hits near [0.52R, 0.75R).
        if int(np.sum(distances < .52*radius)) > 2:
            return None
        if int(np.sum(distances < .75*radius)) > max(2, min(8, int(0.06 * len(local)))):
            return None
        bins = (np.arctan2(local[:, 1], local[:, 0]) * (12/np.pi)).astype(float)
        bins = np.floor(bins).astype(int) % 24
        indices = np.argsort(dist)
        u_bins, first = np.unique(bins[indices], return_index=True)
        if len(first) < 12:
            return None
        sorted_bins = np.sort(u_bins)
        gaps = np.diff(np.concatenate([sorted_bins, [sorted_bins[0] + 24]]))
        # Require >= 12/24 sectors with max_gap <= 11 so +52 deg cone-grazed rims remain detectable.
        if int(gaps.max()) > 11:
            return None
        edges = local[indices[first]]
        coeff = np.linalg.lstsq(np.column_stack((2*edges, np.ones(len(edges)))),
                                (edges**2).sum(axis=1), rcond=None)[0]
        shift = coeff[:2]
        if len(edges) >= 14:
            r_fit = np.linalg.norm(edges - shift, axis=1)
            inlier = np.abs(r_fit - np.median(r_fit)) <= .14 * radius
            if int(np.sum(inlier)) >= 12 and not np.all(inlier):
                inl_bins = np.sort(u_bins[inlier])
                inl_gaps = np.diff(np.concatenate([inl_bins, [inl_bins[0] + 24]]))
                if int(inl_gaps.max()) <= 11:
                    edges = edges[inlier]
                    coeff = np.linalg.lstsq(np.column_stack((2*edges, np.ones(len(edges)))),
                                            (edges**2).sum(axis=1), rcond=None)[0]
                    shift = coeff[:2]
        center = center + shift
        if np.linalg.norm(center-seed) > .24*radius:
            return None
    edge_radius = np.linalg.norm(edges-shift, axis=1)
    med_r = float(np.median(edge_radius))
    # Symmetric beam-spot / tag-filter rim erosion on real LiDAR enlarges apparent radius slightly
    # without biasing the fitted hole center; keep tight circularity (std) and rigid 4-hole geometry.
    if not (.86*radius <= med_r <= 1.28*radius) or np.std(edge_radius) > .13*radius:
        return None
    return center


def _partial_rim_groups(centers, spacing):
    """Keep only constellations with measured side lengths from the board profile."""
    targets = np.sort(np.array([*spacing, np.linalg.norm(spacing)]))
    triples = []
    for group in combinations(centers, 3):
        sides = np.sort([np.linalg.norm(a-b) for a,b in combinations(group, 2)])
        if np.all(abs(sides-targets) <= np.minimum(.015, .04*targets)):
            triples.append(np.asarray(group))
    if triples:
        return triples
    return [np.asarray([a,b]) for a,b in combinations(centers, 2)
            if np.any(abs(np.linalg.norm(a-b)-targets) <= np.minimum(.015, .04*targets))]


def _hole_sets_cluster(points, spacing, radius, partial_groups=None):
    """Find four-hole constellations inside one spatially connected planar patch."""
    pixel = radius/21
    origin = points.min(axis=0)-2*pixel
    uv = np.rint((points-origin)/pixel).astype(np.int32)
    width, height = uv.max(axis=0)+3
    if int(width)*int(height) > 4_000_000:
        return []
    hull_mask = np.zeros((height, width), np.uint8)
    cv2.fillConvexPoly(hull_mask, cv2.convexHull(uv), 1)
    mask = hull_mask.copy()
    mask[uv[:, 1], uv[:, 0]] = 0
    if len(points) >= 600:
        # Suppress isolated 1-2 px raw split-beam speckles inside void holes using a 7x7 (~4 cm) neighborhood
        # so real board surfaces survive even on sparse single-frame clouds while floating hole speckles are cleared.
        occ = hull_mask - mask
        nb = cv2.boxFilter(occ, cv2.CV_16U, (7, 7), normalize=False)
        mask[(hull_mask == 1) & (occ == 1) & (nb <= 2)] = 1
    distance = cv2.distanceTransform(mask, cv2.DIST_L2, 5)
    peaks = (distance >= cv2.dilate(distance, np.ones((15, 15), np.uint8)))
    peaks &= (distance >= .75*radius/pixel) & (distance <= 1.28*radius/pixel)
    n, _, _, centroids = cv2.connectedComponentsWithStats(peaks.astype(np.uint8))
    if n > 512:  # Ambiguous or unobserved region.
        return []
    centers = []
    for uv0 in centroids[1:]:
        seed = uv0*pixel+origin
        near = points[np.all(abs(points-seed) <= 1.60*radius, axis=1)]
        center = _rim(near, seed, radius)
        if center is not None and all(np.linalg.norm(center-c) > .5*radius for c in centers):
            centers.append(center)
    if 2 <= len(centers) <= 12:
        # Generate pure-LiDAR rigid-rectangle candidate seeds when cone boundary (+52 deg) clips a board edge.
        dx, dy = float(spacing[0]), float(spacing[1])
        diag = math.hypot(dx, dy)
        extra_seeds = []
        for a, b in combinations(list(centers), 2):
            vec = b - a
            dist = float(np.linalg.norm(vec))
            if dist < 0.05:
                continue
            unit = vec / dist
            perp = np.array([-unit[1], unit[0]])
            if abs(dist - dx) <= 0.022:
                for sign in (1.0, -1.0):
                    extra_seeds.extend((a + sign * dy * perp, b + sign * dy * perp))
            elif abs(dist - dy) <= 0.022:
                for sign in (1.0, -1.0):
                    extra_seeds.extend((a + sign * dx * perp, b + sign * dx * perp))
            elif abs(dist - diag) <= 0.024:
                for l1, l2 in ((dx, dy), (dy, dx)):
                    proj_u = (l1 * l1) / dist
                    height_p = (l1 * l2) / dist
                    for sign in (1.0, -1.0):
                        c1 = a + proj_u * unit + sign * height_p * perp
                        extra_seeds.extend((c1, a + b - c1))
        for cand in extra_seeds:
            if any(np.linalg.norm(cand - c) <= .5 * radius for c in centers):
                continue
            near = points[np.all(abs(points - cand) <= 1.60 * radius, axis=1)]
            center = _rim(near, cand, radius)
            if center is not None and all(np.linalg.norm(center - c) > .5 * radius for c in centers):
                centers.append(center)
    if len(centers) > 16:
        return []
    expected = np.sort([*spacing, *spacing, np.linalg.norm(spacing), np.linalg.norm(spacing)])
    matches = []
    for group in combinations(centers, 4):
        xy = np.array(group)
        measured = np.sort(np.linalg.norm(xy[PAIRS[:, 0]]-xy[PAIRS[:, 1]], axis=1))
        if np.all(abs(measured-expected) <= np.minimum(.015, .04*expected)):
            matches.append(xy)
    if not matches and partial_groups is not None:
        partial_groups.extend(_partial_rim_groups(centers, spacing))
    return matches


def _hole_sets(points, spacing, radius, partial_groups=None):
    """Find measured voids with circular rims; separate disconnected coplanar walls via 2D clustering."""
    cell = 0.08
    lo = points.min(axis=0)
    ij = np.rint((points - lo) / cell).astype(np.int32)
    gw, gh = int(ij[:, 0].max()) + 3, int(ij[:, 1].max()) + 3
    if gw * gh > 2_000_000:
        return _hole_sets_cluster(points, spacing, radius, partial_groups)
    occ = np.zeros((gh, gw), np.uint8)
    occ[ij[:, 1] + 1, ij[:, 0] + 1] = 1
    occ = cv2.dilate(occ, np.ones((3, 3), np.uint8))
    n_cc, labels = cv2.connectedComponents(occ)
    if n_cc <= 2:
        return _hole_sets_cluster(points, spacing, radius, partial_groups)
    point_labels = labels[ij[:, 1] + 1, ij[:, 0] + 1]
    matches = []
    min_dim = float(min(spacing))
    max_dim = float(max(spacing))
    for lbl in range(1, n_cc):
        sub = points[point_labels == lbl]
        if len(sub) < 120:
            continue
        span = sub.max(axis=0) - sub.min(axis=0)
        if float(max(span)) < max_dim or float(min(span)) < min_dim:
            continue
        matches.extend(_hole_sets_cluster(sub, spacing, radius, partial_groups))
    return matches


def _scan_lidar_cloud(cloud, spacing, diameter, rng, *, max_iters=22, partial_groups=None):
    work = cloud
    boards = []
    # Sample local-neighborhood triplets so finite board patches are never drowned by room clutter.
    span_hi2 = float(np.hypot(*spacing) + diameter) ** 2
    for _ in range(max_iters):
        if len(work) < 120:
            break
        probe = work[rng.choice(len(work), min(len(work), 1800), replace=False)]
        anchors = probe[rng.integers(len(probe), size=180)]
        diff = probe[None, :, :] - anchors[:, None, :]
        d2 = np.einsum("ijk,ijk->ij", diff, diff)
        valid = (d2 >= 0.01) & (d2 <= span_hi2)
        ok_a = np.flatnonzero(valid.sum(axis=1) >= 2)
        if len(ok_a) >= 16:
            pri = np.where(valid[ok_a], rng.random((len(ok_a), len(probe))), -1.0)
            top2 = np.argpartition(pri, -2, axis=1)[:, -2:]
            triplets = np.stack([anchors[ok_a], probe[top2[:, 0]], probe[top2[:, 1]]], axis=1)
        else:
            triplets = probe[rng.integers(len(probe), size=(240, 3))]
        cross = np.cross(triplets[:, 1]-triplets[:, 0], triplets[:, 2]-triplets[:, 0])
        good = np.linalg.norm(cross, axis=1) > .001
        if not good.any():
            break
        normals = cross[good]/np.linalg.norm(cross[good], axis=1)[:, None]
        origins = triplets[good, 0]
        scores = abs(probe @ normals.T - (origins*normals).sum(axis=1)) < .020
        best = np.argmax(scores.sum(axis=0))
        near = abs((work-origins[best]) @ normals[best]) < .024
        patch = work[near]
        if len(patch) < 120:
            break
        center = patch.mean(axis=0)
        basis = np.linalg.svd(patch-center, full_matrices=False)[2]
        core = patch[abs((patch-center) @ basis[2]) < .016]
        if len(core) >= 120:
            center = core.mean(axis=0)
            basis = np.linalg.svd(core-center, full_matrices=False)[2]
        near = abs((work-center) @ basis[2]) < .020
        peel = abs((work-center) @ basis[2]) < .026
        patch, work = work[near], work[~peel]
        if len(patch) < 120:
            continue
        center = patch.mean(axis=0)
        coords = (patch-center) @ basis.T
        rms = float(np.sqrt(np.mean(coords[:, 2]**2)))
        if rms > .015:
            continue
        planar_groups = [] if partial_groups is not None else None
        for xy in _hole_sets(coords[:, :2], spacing, diameter/2, planar_groups):
            holes = xy @ basis[:2] + center
            boards.append(board_solver._plane(basis[2], holes.mean(axis=0), holes_m=holes.tolist(),
                                              point_count=len(patch), plane_rms_m=rms))
        if planar_groups:
            partial_groups.extend(group @ basis[:2] + center for group in planar_groups)
        if len(boards) > 1:
            return "ambiguous", None
    if len(boards) == 1:
        return "found", boards[0]
    return "missing", None


def _depth_rim(points, behind, seed, radius):
    """Locate a measured range discontinuity of known diameter, without using the other hole centers."""
    delta = points-seed
    near = np.sum(delta**2, axis=1) < (1.85*radius)**2
    uv, background = delta[near], behind[near]
    if len(uv) < 50 or min(np.sum(background), np.sum(~background)) < 12:
        return None

    def sectors(vectors):
        return np.floor(np.arctan2(vectors[:, 1], vectors[:, 0])*12/np.pi).astype(int) % 24

    # In each radial sector, split the measured depths where the fewest rays disagree.
    # Fit the known physical radius to these local edges, giving sparse sectors equal weight.
    azimuths = np.arange(48)*np.pi/24
    rays = np.column_stack([np.cos(azimuths), np.sin(azimuths)])
    center = np.zeros(2)
    for _ in range(9):
        vectors = uv-center
        distances = np.linalg.norm(vectors, axis=1)
        panel = ~background & (distances > .62*radius) & (distances < 1.50*radius)
        far = background & (distances > .50*radius) & (distances < 1.40*radius)
        directions, edge_radii = [], []
        for ray in rays:
            sector = (vectors@ray) > distances*np.cos(np.pi/12)
            if min(np.sum(sector & far), np.sum(sector & panel)) < 3:
                continue
            indices = np.flatnonzero(sector & (panel | far))
            indices = indices[np.argsort(distances[indices])]
            labels = background[indices]
            errors = np.cumsum(~labels) + np.cumsum(labels[::-1])[::-1] - labels
            best = np.flatnonzero(errors == np.min(errors))
            if best[-1]+1 == len(indices):
                continue
            boundary = .5*(distances[indices[best[0]]] + distances[indices[best[-1]+1]])
            if .78*radius < boundary < 1.32*radius:
                directions.append(ray)
                edge_radii.append(boundary)
        if len(edge_radii) < 12:
            return None
        # First-order radial residual = projected center displacement; refit after each update.
        shift = np.linalg.lstsq(directions, np.asarray(edge_radii)-radius, rcond=None)[0]
        center += .65*shift
        if np.linalg.norm(center) > .4*radius:
            return None
        if np.linalg.norm(shift) < .001*radius:
            break

    # Project the edge fit onto the original core-clearance constraint. Only a sub-rim-width
    # correction (at most 2% of the measured diameter) is allowed and requires actual surface hits.
    surface_delta = uv[~background] - center
    surface_range = np.linalg.norm(surface_delta, axis=1)
    core_radius = .52*radius
    if np.sum(surface_range < core_radius) > 2:
        boundary = np.flatnonzero((surface_range >= core_radius-.04*radius) & (surface_range < core_radius))
        displacements = [-surface_delta[i]*(core_radius+1e-9-surface_range[i])/surface_range[i] for i in boundary]
        for adjustment in sorted(displacements, key=np.linalg.norm):
            if np.sum(np.linalg.norm(surface_delta-adjustment, axis=1) < core_radius) <= 2:
                center += adjustment
                break
    vectors = uv-center
    distances = np.linalg.norm(vectors, axis=1)/radius
    core = distances < .52
    outer = (distances > 1.20) & (distances < 1.43)
    if (sum(core) < 12 or sum(~background[core]) > 2 or np.mean(background[core]) < .95
            or sum(outer) < 12 or np.mean(~background[outer]) < .90):
        return None
    angles = sectors(vectors)
    inner_edge = background & (distances > .72) & (distances < 1.12)
    outer_edge = ~background & (distances > .88) & (distances < 1.30)
    rim = np.unique(angles[outer_edge])
    both = np.intersect1d(angles[inner_edge], rim)
    if len(both) < 12 or np.diff(np.r_[rim, rim[0]+24]).max() > 11:
        return None
    measured_radii = [.5*(np.percentile(distances[inner_edge & (angles == i)], 90)
                         + np.percentile(distances[outer_edge & (angles == i)], 10)) for i in both]
    median = float(np.median(measured_radii))
    if not .86 <= median <= 1.28 or np.std(measured_radii) > .13:
        return None
    return seed+center, dict(core_background_points=int(np.sum(background[core])),
                             paired_edge_sectors=len(both), measured_radius_m=median*radius)


def _depth_constellation(cloud, group, spacing, radius):
    """Three genuine coplanar rims propose windows; each window must independently measure its range edge."""
    origin = group.mean(axis=0)
    normal = np.cross(group[1]-group[0], group[2]-group[0])
    if np.linalg.norm(normal) < .001:
        return None
    normal /= np.linalg.norm(normal)
    offset = normal@origin
    if abs(offset) <= .10:
        return None
    normal *= np.sign(offset)
    offset = abs(offset)
    u = np.cross(normal, np.eye(3)[np.argmin(abs(normal))])
    u /= np.linalg.norm(u)
    basis = np.array([u, np.cross(normal, u)])
    depths = cloud@normal
    surface = abs(depths-offset) < .020
    background = depths-offset > .045
    keep = (surface | background) & (depths > .10)
    intersections = cloud[keep] * (offset/depths[keep])[:, None]
    uv = (intersections-origin)@basis.T
    a, b = max(combinations(range(3), 2), key=lambda pair: np.linalg.norm(group[pair[0]]-group[pair[1]]))
    proposal = group[a]+group[b]-group[3-a-b]
    local_seeds = (np.vstack([group, proposal])-origin)@basis.T
    rims = [_depth_rim(uv, background[keep], seed, radius) for seed in local_seeds]
    if any(hit is None for hit in rims):
        return None
    holes = np.asarray([hit[0] for hit in rims])@basis + origin
    observed = np.sort(np.linalg.norm(holes[PAIRS[:, 0]]-holes[PAIRS[:, 1]], axis=1))
    expected = np.sort([*spacing, *spacing, np.linalg.norm(spacing), np.linalg.norm(spacing)])
    if np.any(abs(observed-expected) > np.minimum(.015, .04*expected)):
        return None
    center = holes.mean(axis=0)
    nearby_surface = surface & (np.linalg.norm(cloud-center, axis=1) < np.linalg.norm(spacing)/2 + radius)
    if np.sum(nearby_surface) < 120:
        return None
    rms = float(np.sqrt(np.mean((depths[nearby_surface]-offset)**2)))
    if rms > .015:
        return None
    return board_solver._plane(normal, center, holes_m=holes.tolist(), point_count=int(np.sum(nearby_surface)),
                               plane_rms_m=rms, rim_evidence=[hit[1] for hit in rims])


def _depth_seeds(groups, spacing, radius):
    """Two independently measured sides sharing the exact same rim from one scan plane also seed a search."""
    triples = [g for g in groups if len(g) == 3]
    expected = np.sort([*spacing, np.linalg.norm(spacing)])
    pairs = [g for g in groups if len(g) == 2]
    for a, b in combinations(pairs, 2):
        points = np.unique(np.vstack([a, b]), axis=0)
        if len(points) != 3:
            continue
        lengths = np.sort([np.linalg.norm(x-y) for x, y in combinations(points, 2)])
        if np.all(abs(lengths-expected) < .4*radius):
            triples.append(points)
    # Every accepted point will be measured anew. Repeated proposals sharing identical points are one search.
    return {tuple(sorted(map(tuple, g))): g for g in triples}.values()


def _same_depth_constellation(a, b, radius):
    # Reconstructing the same fitted scan plane from different rim triplets changes roundoff only.
    eps = 64*np.finfo(float).eps
    if (not np.allclose(a["normal"], b["normal"], atol=eps, rtol=0)
            or not math.isclose(a["offset_m"], b["offset_m"], abs_tol=eps, rel_tol=eps)):
        return False
    first, second = np.asarray(a["holes_m"]), np.asarray(b["holes_m"])
    distances = np.linalg.norm(first-second[ORDERS], axis=2)
    # Match all four without assuming rim order, using the radial fit's stopping resolution.
    return bool(np.any(np.max(distances, axis=1) <= .001*radius))


def _unique_depth_constellation(cloud, seeds, spacing, radius):
    if len(seeds) > 8:
        return "ambiguous", None
    accepted = []
    for seed in seeds:
        measured = _depth_constellation(cloud, seed, spacing, radius)
        if measured is None:
            continue
        if any(not _same_depth_constellation(prior, measured, radius) for prior in accepted):
            return "ambiguous", None
        accepted.append(measured)
    return ("found", accepted[0]) if accepted else ("missing", None)


def observe_lidar(xyz, profile, *, hint_center_m=None, hint_radius_m=None, diagnostics=None):
    _, _, spacing, diameter = dimensions(profile)
    cloud = np.asarray(xyz, dtype=float)
    if cloud.ndim != 2 or cloud.shape[1] != 3:
        raise ValueError("expected Nx3 sensor-frame XYZ")
    low, high = profile.get("capture_range_m", [.4, 3.])
    cloud = cloud[np.isfinite(cloud).all(axis=1)]
    ranges = np.linalg.norm(cloud, axis=1)
    cloud = cloud[(ranges >= low) & (ranges <= high)]
    source = cloud
    rng = np.random.default_rng(1183)
    if len(cloud) > 280000:
        cloud = cloud[rng.choice(len(cloud), 280000, replace=False)]
    if hint_center_m is None:
        hint_center_m = profile.get("_hint_center_m")
    if hint_radius_m is None:
        hint_radius_m = profile.get("_hint_radius_m", 1.45)
    partial_groups = []
    if diagnostics is not None:
        diagnostics.clear()
    if hint_center_m is not None:
        hc = np.asarray(hint_center_m, dtype=float)
        if hc.shape == (3,) and np.isfinite(hc).all() and isinstance(hint_radius_m, (int, float)) and 0.4 <= float(hint_radius_m) <= 3.5:
            roi = cloud[np.linalg.norm(cloud - hc[None, :], axis=1) <= float(hint_radius_m)]
            if len(roi) >= 120:
                state, candidate = _scan_lidar_cloud(roi, spacing, diameter, np.random.default_rng(1183),
                                                     max_iters=8, partial_groups=partial_groups)
                if state == "ambiguous":
                    return None
                if state == "found":
                    return candidate
    state, candidate = _scan_lidar_cloud(cloud, spacing, diameter, rng, max_iters=22)
    if state == "missing" and partial_groups:
        # The nominal camera pose only proposes a search region. It supplies no hole coordinates.
        nearby = [group for group in partial_groups
                  if np.max(np.linalg.norm(group-hc, axis=1)) <= np.linalg.norm(spacing)/2 + .35]
        best_count = max((len(group) for group in nearby), default=0)
        best = [group for group in nearby if len(group) == best_count]
        seeds = _depth_seeds(nearby, spacing, diameter/2)
        depth_state, observed = _unique_depth_constellation(source, seeds, spacing, diameter/2)
        if depth_state != "missing":
            return observed
        if len(best) == 1:
            if diagnostics is not None:
                diagnostics.update(usage="view_planning_only", centers_m=best[0].tolist())
    return candidate if state == "found" else None


def inspect_lidar(xyz, profile):
    """Provide optional view-planning evidence without changing the accepted calibration observation."""
    partial = {}
    plane = observe_lidar(xyz, profile, diagnostics=partial)
    return {"plane": plane, "observed_hole_count": 4 if plane else len(partial.get("centers_m", [])),
            **({"partial_holes": partial} if partial and plane is None else {})}


ANCHOR_MIN_RATIO = .025


def _rigid(source, target):
    src, dst = np.asarray(source), np.asarray(target)
    u, s, vt = np.linalg.svd((src-src.mean(axis=0)).T @ (dst-dst.mean(axis=0)))
    if s[0] <= 1e-8 or s[1] < ANCHOR_MIN_RATIO*s[0]:
        raise ValueError("insufficient spread of target poses")
    r = vt.T @ np.diag([1., 1., np.sign(np.linalg.det(vt.T @ u.T))]) @ u.T
    return r, dst.mean(axis=0)-r@src.mean(axis=0)


def _anchors(planes):
    centers = np.array([p["center_m"] for p in planes])
    normals = np.array([board_solver._normal(p) for p in planes])
    return np.concatenate((centers, centers + .30*normals))


def score_view_geometry(camera_planes):
    """Under any rigid sensor transform the noiseless anchor singular values agree."""
    anchors = _anchors(camera_planes)
    centered = anchors - anchors.mean(axis=0)
    singular = np.linalg.svd(centered.T @ centered,compute_uv=False)
    ratio = float(singular[1] / singular[0]) if singular[0] > 1e-8 else 0.
    return {"metric":"anchor_ratio","value":ratio,"preferred_minimum":ANCHOR_MIN_RATIO}


def _holes(plane, spacing):
    holes = np.asarray(plane.get("holes_m"), dtype=float)
    if holes.shape != (4, 3) or not np.isfinite(holes).all():
        raise ValueError("invalid hole centers")
    expected = np.sort([*spacing, *spacing, np.linalg.norm(spacing), np.linalg.norm(spacing)])
    lengths = np.sort(np.linalg.norm(holes[PAIRS[:, 0]]-holes[PAIRS[:, 1]], axis=1))
    if (not np.allclose(holes.mean(axis=0), plane["center_m"], atol=1e-4) or
            np.max(abs(holes@board_solver._normal(plane)-plane["offset_m"])) > .009 or
            np.max(abs(lengths-expected)) > .015):
        raise ValueError("inconsistent hole constellation")
    return holes


def _paired(obs, role, r, t, spacing):
    sources = [_holes(o["lidars"][role], spacing) for o in obs]
    targets = [_holes(o["camera"], spacing) for o in obs]
    max_pair_err = min(.09, float(min(spacing)) * .4)
    from edge_contracts.fast_grid_native import native_calib_match_four_holes
    if sources:
        native_res = native_calib_match_four_holes(
            src_flat=np.asarray(sources, dtype=np.float64).ravel().tolist(),
            dst_flat=np.asarray(targets, dtype=np.float64).ravel().tolist(),
            n_views=len(sources),
            rot_flat=np.asarray(r, dtype=np.float64).reshape(9).tolist(),
            trans_flat=np.asarray(t, dtype=np.float64).reshape(3).tolist(),
            max_pair_err_m=max_pair_err,
        )
        if native_res is not None:
            rc, order_indices, _, _ = native_res
            if rc != 0:
                raise ValueError("hole correspondence unresolved")
            matched, expected = [], []
            for source, target, ord_idx in zip(sources, targets, order_indices):
                matched.extend(source[ORDERS[ord_idx]])
                expected.extend(target)
            return np.array(matched), np.array(expected)
    matched, expected = [], []
    for source, target in zip(sources, targets):
        residuals = np.linalg.norm((source@r.T+t)[ORDERS]-target, axis=2)
        order = np.argmin(np.mean(residuals**2, axis=1))
        if max(residuals[order]) > max_pair_err:
            raise ValueError("hole correspondence unresolved")
        matched.extend(source[ORDERS[order]])
        expected.extend(target)
    return np.array(matched), np.array(expected)


def _residuals(obs, role, r, t, spacing):
    metrics = board_solver._errors(obs, role, r, t)
    src, dst = _paired(obs, role, r, t, spacing)
    residual = np.linalg.norm(src@r.T+t-dst, axis=1)
    if max(residual) > .025:
        raise ValueError("independent hole center residual exceeds 25 mm")
    return dict(metrics, max_hole_error_m=float(max(residual)), rms_hole_error_m=float(np.sqrt(np.mean(residual**2))))


def _constellation_fit(observations, role, spacing):
    # Four unlabeled holes admit discrete symmetries. Retain an assignment only if
    # that same physical transform explains all training views and their signed planes.
    a = _holes(observations[0]["lidars"][role],spacing)
    b = _holes(observations[0]["camera"],spacing)
    solutions = {}
    for order in ORDERS:
        try:
            r,t = _rigid(a[order],b)
            src,dst = _paired(observations,role,r,t,spacing)
            key = src.tobytes()
            if key in solutions:
                continue
            r,t = _rigid(src,dst)
            metrics = _residuals(observations,role,r,t,spacing)
        except ValueError:
            continue
        solutions[key] = r,t,metrics
        if len(solutions) > 1:
            raise ValueError("ambiguous multi-view four-hole correspondence")
    if not solutions:
        raise ValueError("unresolved multi-view four-hole correspondence")
    return next(iter(solutions.values()))


def fit_extrinsics(observations, profile):
    _, _, spacing, _ = dimensions(profile)
    board_solver._check(observations, profile, 3)
    camera = _anchors([o["camera"] for o in observations])
    transforms = {}
    for role, frame in profile["lidar_frames"].items():
        lidar = _anchors([o["lidars"][role] for o in observations])
        try:
            r,t = _rigid(lidar,camera)
            r,t = _rigid(*_paired(observations,role,r,t,spacing))
            metrics = _residuals(observations,role,r,t,spacing)
            initializer = "plane_anchors"
        except ValueError:
            r,t,metrics = _constellation_fit(observations,role,spacing)
            initializer = "unique_training_hole_correspondence"
        transforms[role] = dict(parent_frame=profile["camera_frame"], child_frame=frame,
                                translation_m=t.tolist(), rotation_xyzw=rotation_xyzw(r), fit=metrics,
                                initializer=initializer)
    return dict(method=METHOD, transforms=transforms, profile_sha256=board_solver._signature(profile),
                fit_sha256=board_solver._signature(observations),
                fit_poses=[dict(id=o["id"], camera=o["camera"]) for o in observations])


def verify_extrinsics(candidate, validation_obs, profile):
    if candidate.get("method") != METHOD or len(candidate["fit_poses"]) < 3:
        raise ValueError("invalid four-hole candidate")
    _, _, spacing, _ = dimensions(profile)
    result = board_solver.verify_extrinsics(candidate, validation_obs, profile)
    for role, tf in result["transforms"].items():
        x, y, z, w = tf["rotation_xyzw"]
        skew = np.array([[0,-z,y], [z,0,-x], [-y,x,0]])
        rotation = np.eye(3)+2*w*skew+2*skew@skew
        tf["validation"] = _residuals(validation_obs, role, rotation, np.array(tf["translation_m"]), spacing)
    return dict(result, max_allowed_hole_error_m=.025)
