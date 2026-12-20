"""Epoch-scoped route experience. Only the motion owner can mark a route verified."""
import hashlib
import json
import math


def length(path):
    return math.fsum(map(math.dist, path, path[1:]))


def remember(book, epoch, path, operation_id):
    if not epoch or not operation_id or not 2 <= len(path) <= 256 or not math.isfinite(length(path)):
        raise ValueError("invalid route observation")
    if any(r["operation_id"] == operation_id for r in book):
        return False
    points = [list(p) for p in path]
    book.append(dict(epoch=epoch, path=points, operation_id=operation_id,
                     digest=hashlib.sha256(json.dumps(points).encode()).hexdigest()))
    del book[:-32]
    return True


def recall(book, epoch, start, goal, admitted):
    """Reanchor the candidate before evaluating every chord, including both endpoints."""
    for record in reversed(book[:]):
        path = record["path"]
        if (record["epoch"] != epoch or not epoch or
                hashlib.sha256(json.dumps(path).encode()).hexdigest() != record["digest"]):
            book.remove(record)
            continue
        for candidate in (path, path[::-1]):
            if math.dist(start, candidate[0]) > .18 or math.dist(goal, candidate[-1]) > .12:
                continue
            points = [list(start), *candidate[1:-1], list(goal)]
            if not admitted(points):
                book.remove(record)
                break
            return dict(path=points, length=length(points), goal=list(goal),
                        source="roam_verified_reuse", learned_from=record["operation_id"])
    return None


def raster(grid, pose, goal, size=21, step=.4):
    """Metric local crop, fixed odometry axes. Each tile conservatively pools map cells."""
    n = size // 2
    zoom = grid["resolution"]
    a, b = grid["origin"][:2]
    w, h = grid["width"], grid["height"]
    rows = []
    for j in range(n, -n-1, -1):
        row = ""
        for i in range(-n, n+1):
            x, y = pose["x"] + i*step, pose["y"] + j*step
            xs = range(math.floor((x-step/2-a)/zoom), math.ceil((x+step/2-a)/zoom))
            ys = range(math.floor((y-step/2-b)/zoom), math.ceil((y+step/2-b)/zoom))
            cells = [grid["cells"][u+w*v] if 0 <= u < w and 0 <= v < h else -1 for u in xs for v in ys]
            row += ("R" if i == j == 0 else "#" if max(cells)>0 else "?" if min(cells)<0 else ".")
        rows.append(row)
    return dict(rows=rows, meters_per_cell=step, goal_delta_m=[round(goal[k]-pose[v], 2)
                for k,v in enumerate(("x","y"))], epoch=pose["epoch"], scan_ns=pose["scan_ns"])


def diagnose(crop, propose):
    """Caller runs this outside the controller and passes only the local diagnostic crop."""
    choices = ["wait", "replan", "stop"]
    schema = dict(type="object", required=["advice"], additionalProperties=False,
                  properties=dict(advice=dict(type="string", enum=choices)))
    profile = dict(version="1.0.0", protocol="ollama", model="qwen2.5:1.5b",
                   url="http://127.0.0.1:11434", timeout_s=12,
                   options=dict(temperature=0, num_ctx=2048, num_thread=2, num_predict=32))
    _, answer = propose(dict(rows=crop["rows"], goal_delta_m=crop["goal_delta_m"],
            meters_per_cell=crop["meters_per_cell"]), schema, "planner.system", {},
            lambda *_: None, profile, None,
            prompt_text="机器人已停车，原路线受阻。局部二维图右为+x，上为+y。R是车，#是障碍，?未知不可通行，.可见。"
            "有明显绕行空间建议replan，暂时封路建议wait，无法判断建议stop。只输出advice。")
    if not isinstance(answer, dict) or set(answer) != {"advice"} or answer["advice"] not in choices:
        raise ValueError("unrecognized advice")
    return answer["advice"]
