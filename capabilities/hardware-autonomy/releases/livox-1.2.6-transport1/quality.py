"""Read-only startup witness for the LingAo monitor (SDD-078 AC-7)."""
import argparse
import base64
import binascii
from collections import Counter, deque
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import time
from urllib.request import urlopen


ROLES = ("front", "rear")
SOURCE_NAMES = ("前雷达", "后雷达", "D435 深度")
MIN_LIDAR_HZ = 8.0  # Vehicle profile publishes at 10 Hz.
MAX_GAP = 2.0  # Shorter than the visualizer's 2.5 s source expiry.
MAX_STATE_BYTES = 8 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def decode_field(text, message, size=None):
    require(isinstance(text, str) and text, message)
    if size is not None:
        require(len(text) == 4 * ((size + 2) // 3), message)
    try:
        data = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError(message) from exc
    require(size is None or len(data) == size, message)
    return data


def page_frame(state):
    ck = state["cockpit"]
    sensors = ck["hotspots"]
    for name, sensor in zip(SOURCE_NAMES[:2], ("front_mid360", "rear_mid360")):
        require(sensors.get(sensor, {}).get("fresh") is True, name + "没有新帧")
    d435 = sensors["d435"]
    require(d435.get("depth_fresh") is True, "D435 深度没有新帧")
    require(d435.get("rgb_fresh") is True, "D435 RGB 没有新帧")

    raw = decode_field(ck.get("cloud_3d_b64"), "缺少可解码的三维点云")
    require(len(raw) % 8 == 0, "三维点云编码长度异常")
    counts = Counter(tag for (tag,) in struct.iter_unpack("<6xh", raw))
    for i, name in enumerate(SOURCE_NAMES):
        require(counts[i] > 0, name + "在三维点云中为空")

    cloud = ck.get("colored_lidar_cloud") or {}
    n = cloud.get("count")
    require(type(n) is int and 1 <= n <= 3072, "真彩点云为空或超出页面上限")
    require(cloud.get("registration") == "calibrated_extrinsic" and
            cloud.get("source_id") == "lidar_camera_rgb" and cloud.get("source_frame") and
            cloud.get("frame") and cloud["frame"] == ck.get("body_frame") and cloud.get("topic") and
            cloud["topic"] == sensors["front_mid360"].get("topic"), "真彩点云来源或坐标系不匹配")
    revision = cloud.get("calibration_revision")
    require(revision and revision == ck["calibration"].get("revision"), "真彩点云与活动标定版本不符")
    require(cloud.get("depth_gated") is True, "真彩投影未使用深度门控")
    decode_field(cloud.get("xyz_mm_b64"), "真彩坐标编码与点数不匹配", n * 6)
    decode_field(cloud.get("rgb8_b64"), "真彩 RGB 编码与点数不匹配", n * 3)
    stamp = cloud.get("stamp_ns")
    require(isinstance(stamp, str) and stamp.isascii() and stamp.isdigit() and int(stamp) > 0,
            "真彩点云缺少采集时间戳")
    rgb, paired = ck.get("rgb_preview") or {}, ck.get("lidar_color_image") or {}
    topic = cloud.get("image_topic")
    require(topic and topic == d435.get("rgb_topic") == rgb.get("topic") == paired.get("topic") and
            rgb.get("stamp_ns") == stamp == paired.get("stamp_ns"), "D435 图像与真彩点云的时间戳或话题不匹配")
    require(rgb.get("bmp_base64") == paired.get("bmp_base64"), "真彩配对与 RGB 预览图像不同")
    bmp = decode_field(rgb.get("bmp_base64"), "D435 RGB 图像内容无效")
    require(len(bmp) >= 54 and bmp[:2] == b"BM" and int.from_bytes(bmp[2:6], "little") == len(bmp),
            "D435 RGB 位图缺失或截断")
    return int(stamp), [counts[i] for i in range(3)], n, revision


def lidar_frame(payload):
    streams = payload.get("streams", {})
    frames = []
    for role, label in zip(ROLES, SOURCE_NAMES):
        data = streams.get(role) or {}
        require(data.get("fresh") is True, label + "在感知提供者中已过期")
        require(type(data.get("frames")) is int and data["frames"] >= 0 and
                type(data.get("clean")) is int and data["clean"] > 0, label + "缺少有效点或累计帧数")
        frames.append(data["frames"])
    return frames


def evaluate(pages, reports, window, now):
    # Include the last observation at or before the window boundary.
    def covering(rows, label):
        cutoff = now - window
        while len(rows) > 1 and rows[1][0] <= cutoff:
            rows.popleft()
        require(rows and rows[0][0] <= cutoff, label + "连续观测时长不足")
        times = [t for t, _ in rows]
        require(max(b - a for a, b in zip(times, times[1:] + [now])) <= MAX_GAP, label + "采样间隔超过 2 秒")
        for _, value in rows:
            require(not isinstance(value, str), value)
        return rows

    # Show concrete producer/sensor errors during warm-up, too.
    for samples in (pages, reports):
        if samples and isinstance(samples[-1][1], str):
            raise ValueError(samples[-1][1])
    covering(pages, "监控页")
    covering(reports, "雷达质量话题")
    require(len(reports) >= 2, "雷达质量话题缺少计数增量")
    initial, final = reports[0], reports[-1]
    elapsed = final[0] - initial[0]
    rates = {}
    for idx, role in enumerate(ROLES):
        vals = [r[idx] for _, r in reports]
        require(all(b > a for a, b in zip(vals, vals[1:])), SOURCE_NAMES[idx] + "累计帧数停滞或回退")
        hz = (vals[-1] - vals[0]) / elapsed
        require(hz >= MIN_LIDAR_HZ, f"{SOURCE_NAMES[idx]}实际收帧率 {hz:.2f} Hz，低于 {MIN_LIDAR_HZ:g} Hz")
        rates[role] = {"frames": vals[-1] - vals[0], "hz": round(hz, 2)}

    revisions = {frame[3] for _, frame in pages}
    require(len(revisions) == 1, "验收窗口内标定版本发生变化")
    last_stamp = None
    changed_at = pages[0][0]
    stamps = 0
    for t, frame in pages:
        stamp = frame[0]
        require(last_stamp is None or stamp >= last_stamp, "D435 RGB 采集时间戳回退")
        require(t - changed_at <= MAX_GAP, "D435 RGB 采集时间戳停滞超过 2 秒")
        if stamp != last_stamp:
            stamps += 1
            changed_at = t
        last_stamp = stamp
    return {"window_s": window, "page_samples": len(pages), "quality_samples": len(reports),
            "lidar": rates, "point_minima": {k: min(v[1][i] for _, v in pages)
                                            for i, k in enumerate(("front", "rear", "depth"))},
            "min_colored_points": min(v[2] for _, v in pages), "distinct_paired_rgb_stamps": stamps,
            "calibration_revision": revisions.pop(), "depth_evidence": "持续新鲜、三维深度点和深度门控"}


def inspect_container(args):
    import rclpy
    from rclpy.node import Node
    from std_msgs.msg import String

    pages, reports = deque(), deque()
    def on_report(msg):
        try:
            value = lidar_frame(json.loads(msg.data))
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            value = str(exc)
        reports.append((time.monotonic(), value))

    rclpy.init(args=[])
    node = Node("livox_startup_quality", enable_rosout=False, start_parameter_services=False)
    node.create_subscription(String, "/edge/perception/lidar_quality", on_report, 2)
    end = time.monotonic() + args.timeout
    next_poll = 0
    reason = "等待监控页与雷达质量话题"
    try:
        while time.monotonic() < end:
            rclpy.spin_once(node, timeout_sec=0.1)
            now = time.monotonic()
            if now < next_poll:
                continue
            next_poll = now + 0.5
            try:
                with urlopen(args.state_url, timeout=min(1.5, max(0.1, end - now))) as response:
                    data = response.read(MAX_STATE_BYTES + 1)
                require(len(data) <= MAX_STATE_BYTES, "监控页响应超出大小限制")
                frame = page_frame(json.loads(data))
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                frame = str(exc)
            now = time.monotonic()
            pages.append((now, frame))
            # Prune even when a sensor has never been healthy.
            for rows in (pages, reports):
                while len(rows) > 1 and rows[1][0] <= now - args.window:
                    rows.popleft()
            try:
                return {"ok": True, **evaluate(pages, reports, args.window, now)}
            except ValueError as exc:
                reason = str(exc)
        return {"ok": False, "reason": reason, "page_samples": len(pages), "quality_samples": len(reports)}
    finally:
        node.destroy_node()
        rclpy.shutdown()


def host_check(args):
    # The witness runs in the existing host-network perception container.
    # Only standard-library modules and the Docker CLI are needed on the host.
    command = ["docker", "exec", "-i", args.perception_container, "bash", "-c",
               '. "/opt/ros/${ROS_DISTRO}/setup.bash" && exec python3 - "$@"', "quality",
               "--inside", "--state-url", args.state_url, "--window", str(args.window)]
    source = Path(__file__).read_bytes()
    deadline = time.monotonic() + args.timeout
    reason = "未能打开感知容器"
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        try:
            proc = subprocess.run(command + ["--timeout", str(max(0.1, remaining - 2))],
                                  input=source, capture_output=True, timeout=remaining)
            if proc.returncode in (0, 1) and proc.stdout.strip():
                report = json.loads(proc.stdout.decode().strip().splitlines()[-1])
                if isinstance(report, dict) and isinstance(report.get("ok"), bool):
                    return report
            reason = proc.stderr.decode(errors="replace").strip()[-400:] or "容器内质量检查未启动"
        except subprocess.TimeoutExpired:
            reason = "感知容器质量验收超时"
            break
        except (OSError, ValueError) as exc:
            reason = str(exc)
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    return {"ok": False, "reason": reason}


def main():
    parser = argparse.ArgumentParser(description="只读核验双 Livox、D435 与标定真彩帧")
    parser.add_argument("--state-url", default="http://127.0.0.1:8765/api/state")
    parser.add_argument("--perception-container", default="edge-agent-hardware-perception-1")
    parser.add_argument("--timeout", type=float, default=90)
    parser.add_argument("--window", type=float, default=15)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not (math.isfinite(args.window) and math.isfinite(args.timeout) and args.window >= 5 and args.timeout > 0):
        parser.error("window 必须至少 5 秒，timeout 须为有限正数")
    if not args.inside and args.timeout < args.window + 4:
        parser.error("timeout 至少比 window 长 4 秒，供发现订阅与容器退出")
    report = inspect_container(args) if args.inside else host_check(args)
    if args.inside or args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif report["ok"]:
        print(f"点云质量通过。前雷达 {report['lidar']['front']['hz']} Hz，后雷达 {report['lidar']['rear']['hz']} Hz，"
              f"{report['distinct_paired_rgb_stamps']} 个不同的真彩配对帧，标定 {report['calibration_revision']}。")
    else:
        print("点云质量未通过。" + report["reason"], file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
