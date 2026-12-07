#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <limits>
#include <span>
#include <sstream>
#include <string>
#include <vector>

#include "perception_core.hpp"

namespace edge_perception {

struct LocalObstacleTrackCpp {
  uint32_t track_id{0u};
  std::string category{"static_obstacle"};
  double x_m{0.0};
  double y_m{0.0};
  double radius_m{0.15};
  double vx_mps{0.0};
  double vy_mps{0.0};
  double stamp_s{0.0};
  double ttl_s{1.8};
  double risk{0.88};
  double inflate_m{0.25};
  bool dynamic{false};
  std::string preferred_action{"REPLAN_AROUND"};
  uint32_t hits{1u};

  double speed_mps() const noexcept { return std::hypot(vx_mps, vy_mps); }
};

struct LocalAvoidanceAdviceCpp {
  std::string action{"CLEAR"};
  std::string reason{"no_blocking_local_obstacles"};
  bool has_nearest{false};
  double nearest_obstacle_m{0.0};
  bool has_min_ttc{false};
  double min_ttc_s{0.0};
  uint32_t active_count{0u};
  uint32_t dynamic_count{0u};
  uint32_t static_count{0u};
  bool drop_off_detected{false};
};

class LaserClusterTrackerCpp {
 public:
  explicit LaserClusterTrackerCpp(
      double max_range_m = 5.5,
      double cluster_gap_m = 0.28,
      std::size_t min_cluster_pts = 3u,
      double match_gate_m = 0.65,
      double dynamic_speed_mps = 0.20,
      double track_ttl_s = 1.8)
      : max_range_m_(max_range_m),
        cluster_gap_m_(cluster_gap_m),
        min_cluster_pts_(min_cluster_pts),
        match_gate_m_(match_gate_m),
        dynamic_speed_mps_(dynamic_speed_mps),
        track_ttl_s_(track_ttl_s) {
    tracks_.reserve(64u);
  }

  void reset() {
    tracks_.clear();
    next_id_ = 1u;
  }

  const std::vector<LocalObstacleTrackCpp>& update_from_scan(
      std::span<const float> ranges,
      double angle_min,
      double angle_increment,
      double range_min,
      double range_max,
      double robot_x,
      double robot_y,
      double robot_yaw,
      double stamp_s) {
    const double c_yaw = std::cos(robot_yaw);
    const double s_yaw = std::sin(robot_yaw);
    const double max_r = std::min(max_range_m_, range_max);
    const double min_r = std::max(0.08, range_min);

    struct Pt2 {
      double x;
      double y;
    };
    std::vector<Pt2> pts;
    pts.reserve(ranges.size());
    for (std::size_t i = 0u; i < ranges.size(); ++i) {
      const float rf = ranges[i];
      if (!std::isfinite(rf)) continue;
      const double r = static_cast<double>(rf);
      if (r < min_r || r > max_r) continue;
      const double ang = angle_min + static_cast<double>(i) * angle_increment;
      const double lx = r * std::cos(ang);
      const double ly = r * std::sin(ang);
      pts.push_back(Pt2{robot_x + c_yaw * lx - s_yaw * ly, robot_y + s_yaw * lx + c_yaw * ly});
    }

    // O(N) angular-order Euclidean clustering
    std::vector<std::vector<Pt2>> clusters;
    std::vector<Pt2> cur;
    for (const auto& pt : pts) {
      if (cur.empty()) {
        cur.push_back(pt);
      } else if (std::hypot(pt.x - cur.back().x, pt.y - cur.back().y) <= cluster_gap_m_) {
        cur.push_back(pt);
      } else {
        if (cur.size() >= min_cluster_pts_) clusters.push_back(std::move(cur));
        cur.clear();
        cur.push_back(pt);
      }
    }
    if (cur.size() >= min_cluster_pts_) clusters.push_back(std::move(cur));

    if (clusters.size() >= 2u) {
      const auto& first_pt = clusters.front().front();
      const auto& last_pt = clusters.back().back();
      if (std::hypot(first_pt.x - last_pt.x, first_pt.y - last_pt.y) <= cluster_gap_m_) {
        auto merged = std::move(clusters.back());
        clusters.pop_back();
        merged.insert(merged.end(), clusters.front().begin(), clusters.front().end());
        clusters.front() = std::move(merged);
      }
    }

    // Purge expired tracks
    tracks_.erase(
        std::remove_if(tracks_.begin(), tracks_.end(),
                       [&](const LocalObstacleTrackCpp& t) { return (stamp_s - t.stamp_s) > t.ttl_s; }),
        tracks_.end());

    struct Meas {
      double cx;
      double cy;
      double rad;
    };
    std::vector<Meas> meas;
    meas.reserve(clusters.size());
    for (const auto& cl : clusters) {
      double sx = 0.0, sy = 0.0;
      for (const auto& p : cl) {
        sx += p.x;
        sy += p.y;
      }
      const double inv_n = 1.0 / static_cast<double>(cl.size());
      const double cx = sx * inv_n;
      const double cy = sy * inv_n;
      double max_d = 0.08;
      for (const auto& p : cl) {
        max_d = std::max(max_d, std::hypot(p.x - cx, p.y - cy));
      }
      meas.push_back(Meas{cx, cy, std::min(1.5, max_d)});
    }

    std::vector<bool> matched(tracks_.size(), false);
    for (const auto& m : meas) {
      std::size_t best_idx = tracks_.size();
      double best_d = match_gate_m_;
      for (std::size_t i = 0u; i < tracks_.size(); ++i) {
        if (matched[i] || tracks_[i].category == "drop_off") continue;
        const double dt = std::max(0.0, std::min(0.5, stamp_s - tracks_[i].stamp_s));
        const double px = tracks_[i].x_m + tracks_[i].vx_mps * dt;
        const double py = tracks_[i].y_m + tracks_[i].vy_mps * dt;
        const double d = std::hypot(m.cx - px, m.cy - py);
        if (d < best_d) {
          best_d = d;
          best_idx = i;
        }
      }
      if (best_idx < tracks_.size()) {
        auto& tr = tracks_[best_idx];
        const double dt = stamp_s - tr.stamp_s;
        if (dt >= 0.04) {
          double ivx = (m.cx - tr.x_m) / dt;
          double ivy = (m.cy - tr.y_m) / dt;
          const double spd = std::hypot(ivx, ivy);
          if (spd > 4.0) {
            const double sc = 4.0 / spd;
            ivx *= sc;
            ivy *= sc;
          }
          const double alpha = (tr.hits <= 2u) ? 0.55 : 0.45;
          tr.vx_mps = (1.0 - alpha) * tr.vx_mps + alpha * ivx;
          tr.vy_mps = (1.0 - alpha) * tr.vy_mps + alpha * ivy;
        }
        tr.x_m = m.cx;
        tr.y_m = m.cy;
        tr.radius_m = 0.5 * tr.radius_m + 0.5 * m.rad;
        tr.stamp_s = stamp_s;
        tr.hits += 1u;
        const bool is_dyn = tr.hits >= 2u && tr.speed_mps() >= dynamic_speed_mps_;
        tr.dynamic = is_dyn;
        tr.category = is_dyn ? "dynamic_moving" : "static_obstacle";
        tr.risk = is_dyn ? 0.92 : 0.88;
        tr.inflate_m = is_dyn ? 0.40 : 0.25;
        tr.preferred_action = is_dyn ? "YIELD_WAIT" : "REPLAN_AROUND";
        tr.ttl_s = track_ttl_s_;
        matched[best_idx] = true;
      } else if (tracks_.size() < 64u) {
        LocalObstacleTrackCpp nt;
        nt.track_id = next_id_++;
        nt.category = "static_obstacle";
        nt.x_m = m.cx;
        nt.y_m = m.cy;
        nt.radius_m = m.rad;
        nt.stamp_s = stamp_s;
        nt.ttl_s = track_ttl_s_;
        nt.risk = 0.88;
        nt.inflate_m = 0.25;
        nt.dynamic = false;
        nt.preferred_action = "REPLAN_AROUND";
        nt.hits = 1u;
        tracks_.push_back(std::move(nt));
        matched.push_back(true);
      }
    }
    return tracks_;
  }

  const std::vector<LocalObstacleTrackCpp>& tracks() const noexcept { return tracks_; }

 private:
  double max_range_m_;
  double cluster_gap_m_;
  std::size_t min_cluster_pts_;
  double match_gate_m_;
  double dynamic_speed_mps_;
  double track_ttl_s_;
  uint32_t next_id_{1u};
  std::vector<LocalObstacleTrackCpp> tracks_;
};

// Detect negative obstacles / stairs-down / drop-offs ahead of the robot using
// downward-tilted (+40 deg) front Mid-360 body-frame points.
// Flat floor points sit near z ~ 0.0; coherent returns below z_thresh_m (-0.14 m)
// in a 0.25m x 0.25m forward corridor cell signal a drop-off hazard.
inline bool detect_forward_drop_off_cpp(
    std::span<const Vec3f> body_pts,
    double robot_x,
    double robot_y,
    double robot_yaw,
    double stamp_s,
    LocalObstacleTrackCpp& out_hazard,
    double z_thresh_m = -0.14,
    uint32_t min_cell_pts = 4u) {
  constexpr int kNx = 7;  // x in [0.45, 2.20] step 0.25 m
  constexpr int kNy = 4;  // y in [-0.50, +0.50] step 0.25 m
  std::array<uint32_t, kNx * kNy> counts{};
  std::array<double, kNx * kNy> sum_x{};
  std::array<double, kNx * kNy> sum_y{};

  for (const auto& pt : body_pts) {
    if (pt.x < 0.45f || pt.x >= 2.20f || pt.y < -0.50f || pt.y >= 0.50f) continue;
    if (pt.z > static_cast<float>(z_thresh_m) || pt.z < -2.0f) continue;
    const int ix = static_cast<int>((pt.x - 0.45f) * 4.0f);
    const int iy = static_cast<int>((pt.y + 0.50f) * 4.0f);
    if (ix < 0 || ix >= kNx || iy < 0 || iy >= kNy) continue;
    const int idx = ix * kNy + iy;
    counts[idx] += 1u;
    sum_x[idx] += static_cast<double>(pt.x);
    sum_y[idx] += static_cast<double>(pt.y);
  }

  int best_idx = -1;
  double best_bx = 1e9;
  for (int idx = 0; idx < kNx * kNy; ++idx) {
    if (counts[idx] >= min_cell_pts) {
      const double bx = sum_x[idx] / static_cast<double>(counts[idx]);
      if (bx < best_bx) {
        best_bx = bx;
        best_idx = idx;
      }
    }
  }
  if (best_idx < 0) return false;

  const double bx = sum_x[best_idx] / static_cast<double>(counts[best_idx]);
  const double by = sum_y[best_idx] / static_cast<double>(counts[best_idx]);
  const double c = std::cos(robot_yaw);
  const double s = std::sin(robot_yaw);
  out_hazard = LocalObstacleTrackCpp{};
  out_hazard.track_id = 990001u;
  out_hazard.category = "drop_off";
  out_hazard.x_m = robot_x + c * bx - s * by;
  out_hazard.y_m = robot_y + s * bx + c * by;
  out_hazard.radius_m = 0.25;
  out_hazard.stamp_s = stamp_s;
  out_hazard.ttl_s = 1.5;
  out_hazard.risk = 1.0;
  out_hazard.inflate_m = 0.45;
  out_hazard.dynamic = false;
  out_hazard.preferred_action = "EMERGENCY_STOP";
  out_hazard.hits = counts[best_idx];
  return true;
}

inline LocalAvoidanceAdviceCpp evaluate_local_avoidance_cpp(
    std::span<const LocalObstacleTrackCpp> obstacles,
    double robot_x,
    double robot_y,
    double robot_yaw,
    double robot_vx_mps = 0.0,
    double robot_radius_m = 0.30,
    double stop_dist_m = 0.55,
    double yield_dist_m = 1.85,
    double yield_ttc_s = 3.0,
    double replan_dist_m = 2.20) {
  LocalAvoidanceAdviceCpp out;
  const double hx = std::cos(robot_yaw);
  const double hy = std::sin(robot_yaw);
  const double rvx = robot_vx_mps * hx;
  const double rvy = robot_vx_mps * hy;

  int best_rank = 0;  // 0=CLEAR, 1=REPLAN_AROUND, 2=YIELD_WAIT, 3=EMERGENCY_STOP
  double nearest_m = std::numeric_limits<double>::infinity();
  double min_ttc = std::numeric_limits<double>::infinity();

  for (const auto& obs : obstacles) {
    out.active_count += 1u;
    if (obs.dynamic) out.dynamic_count += 1u;
    else out.static_count += 1u;
    if (obs.category == "drop_off" || obs.category == "stairs_down") out.drop_off_detected = true;

    const double dx = obs.x_m - robot_x;
    const double dy = obs.y_m - robot_y;
    const double cdist = std::hypot(dx, dy);
    const double edist = std::max(0.0, cdist - robot_radius_m - obs.radius_m);
    if (edist < nearest_m) nearest_m = edist;

    const double inv_d = 1.0 / std::max(cdist, 1e-6);
    const double fproj = (dx * hx + dy * hy) * inv_d;
    const bool in_front = (fproj >= 0.25) || (edist <= stop_dist_m);

    const double closing = (rvx - obs.vx_mps) * (dx * inv_d) + (rvy - obs.vy_mps) * (dy * inv_d);
    const double ttc = (closing > 0.08) ? (edist / closing) : std::numeric_limits<double>::infinity();
    if (ttc < min_ttc) min_ttc = ttc;

    int rank = 0;
    std::string act = "CLEAR";
    std::string rsn;
    if (obs.preferred_action == "EMERGENCY_STOP" && in_front && edist <= 1.25) {
      rank = 3;
      act = "EMERGENCY_STOP";
      rsn = "critical_local_hazard:" + obs.category;
    } else if (edist <= stop_dist_m || (obs.dynamic && ttc <= 1.1)) {
      rank = 3;
      act = "EMERGENCY_STOP";
      rsn = "imminent_collision:" + obs.category;
    } else if (obs.dynamic && in_front && (edist <= yield_dist_m || ttc <= yield_ttc_s)) {
      rank = 2;
      act = "YIELD_WAIT";
      rsn = "dynamic_obstacle_yield:" + obs.category;
    } else if (in_front && edist <= replan_dist_m) {
      rank = 1;
      act = "REPLAN_AROUND";
      rsn = "local_obstacle_replan:" + obs.category;
    }
    if (rank > best_rank) {
      best_rank = rank;
      out.action = std::move(act);
      out.reason = std::move(rsn);
    }
  }

  if (std::isfinite(nearest_m)) {
    out.has_nearest = true;
    out.nearest_obstacle_m = nearest_m;
  }
  if (std::isfinite(min_ttc)) {
    out.has_min_ttc = true;
    out.min_ttc_s = min_ttc;
  }
  return out;
}

// Ultra-fast RLE encoding of a 240x240 int8 OccupancyGrid into compact JSON array `[val0, run0, val1, run1, ...]`.
// Compresses 57,600 bytes (~220 KB JSON) down to ~2-6 KB JSON in ~0.06 ms on Orin NX.
inline std::string encode_occupancy_rle_json_cpp(std::span<const int8_t> cells) {
  std::string out;
  out.reserve(4096u);
  out.push_back('[');
  const std::size_t n = cells.size();
  std::size_t i = 0u;
  bool first = true;
  while (i < n) {
    const int8_t v = cells[i];
    std::size_t run = 1u;
    while (i + run < n && cells[i + run] == v) {
      ++run;
    }
    if (!first) out.push_back(',');
    out.append(std::to_string(static_cast<int>(v)));
    out.push_back(',');
    out.append(std::to_string(run));
    first = false;
    i += run;
  }
  out.push_back(']');
  return out;
}

}  // namespace edge_perception
