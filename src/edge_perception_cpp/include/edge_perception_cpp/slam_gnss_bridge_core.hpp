#pragma once

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <iomanip>
#include <limits>
#include <memory>
#include <optional>
#include <sstream>
#include <string>
#include <string_view>
#include <tuple>
#include <utility>
#include <vector>

namespace edge_perception {

inline constexpr double kBridgePi = 3.14159265358979323846;
inline constexpr double kWgs84A = 6378137.0;
inline constexpr double kWgs84F = 1.0 / 298.257223563;
inline constexpr double kWgs84E2 = kWgs84F * (2.0 - kWgs84F);

inline double bridge_wrap_angle(double rad) noexcept {
  return std::atan2(std::sin(rad), std::cos(rad));
}

struct SE2Transform {
  double tx{0.0};
  double ty{0.0};
  double yaw{0.0};

  void apply_point(double x, double y, double& ox, double& oy) const noexcept {
    const double c = std::cos(yaw);
    const double s = std::sin(yaw);
    ox = c * x - s * y + tx;
    oy = s * x + c * y + ty;
  }

  void apply_pose(double x, double y, double pyaw,
                  double& ox, double& oy, double& oyaw) const noexcept {
    apply_point(x, y, ox, oy);
    oyaw = bridge_wrap_angle(pyaw + yaw);
  }
};

inline SE2Transform blend_se2(const SE2Transform& cur, const SE2Transform& target,
                              double alpha_pos, double alpha_yaw,
                              double max_step_m = 0.08, double max_step_rad = 0.025) noexcept {
  double dx = alpha_pos * (target.tx - cur.tx);
  double dy = alpha_pos * (target.ty - cur.ty);
  const double step_m = std::hypot(dx, dy);
  if (step_m > max_step_m && step_m > 1e-9) {
    const double scale = max_step_m / step_m;
    dx *= scale;
    dy *= scale;
  }
  double dyaw = alpha_yaw * bridge_wrap_angle(target.yaw - cur.yaw);
  dyaw = std::clamp(dyaw, -max_step_rad, max_step_rad);
  return SE2Transform{cur.tx + dx, cur.ty + dy, bridge_wrap_angle(cur.yaw + dyaw)};
}

inline void lla_to_enu(double lat_deg, double lon_deg, double alt_m,
                       const std::array<double, 3>& origin_lla,
                       double& east_m, double& north_m, double& up_m) noexcept {
  auto to_ecef = [](double lat_d, double lon_d, double h, double& x, double& y, double& z) {
    const double lat = lat_d * (kBridgePi / 180.0);
    const double lon = lon_d * (kBridgePi / 180.0);
    const double slat = std::sin(lat), clat = std::cos(lat);
    const double slon = std::sin(lon), clon = std::cos(lon);
    const double n = kWgs84A / std::sqrt(1.0 - kWgs84E2 * slat * slat);
    x = (n + h) * clat * clon;
    y = (n + h) * clat * slon;
    z = (n * (1.0 - kWgs84E2) + h) * slat;
  };
  double x = 0.0, y = 0.0, z = 0.0, x0 = 0.0, y0 = 0.0, z0 = 0.0;
  to_ecef(lat_deg, lon_deg, alt_m, x, y, z);
  to_ecef(origin_lla[0], origin_lla[1], origin_lla[2], x0, y0, z0);
  const double dx = x - x0, dy = y - y0, dz = z - z0;
  const double lat0 = origin_lla[0] * (kBridgePi / 180.0);
  const double lon0 = origin_lla[1] * (kBridgePi / 180.0);
  const double slat = std::sin(lat0), clat = std::cos(lat0);
  const double slon = std::sin(lon0), clon = std::cos(lon0);
  east_m = -slon * dx + clon * dy;
  north_m = -slat * clon * dx - slat * slon * dy + clat * dz;
  up_m = clat * clon * dx + clat * slon * dy + slat * dz;
}

struct GnssObservation {
  bool valid{false};
  int fix_quality{0};
  int satellites{0};
  double hdop{99.9};
  double latitude{0.0};
  double longitude{0.0};
  double altitude{0.0};
  bool admitted_tight{false};
  bool admitted_coarse{false};
  double pos_std_m{99.9};
  std::optional<double> heading_rad{};
  double heading_std_rad{0.025};

  std::string_view quality_label() const noexcept {
    switch (fix_quality) {
      case 4: return "RTK_FIXED";
      case 5: return "RTK_FLOAT";
      case 2: return "DGPS";
      case 1: return "SINGLE";
      default: return "NO_FIX";
    }
  }
};

inline GnssObservation parse_raw_gngga(std::string_view sentence) noexcept {
  GnssObservation obs{};
  while (!sentence.empty() && (sentence.front() == ' ' || sentence.front() == '\r' || sentence.front() == '\n')) {
    sentence.remove_prefix(1);
  }
  while (!sentence.empty() && (sentence.back() == ' ' || sentence.back() == '\r' || sentence.back() == '\n')) {
    sentence.remove_suffix(1);
  }
  if (sentence.size() < 16 || sentence.front() != '$') {
    return obs;
  }
  const auto star = sentence.rfind('*');
  if (star == std::string_view::npos || star + 3 > sentence.size()) {
    return obs;
  }
  uint8_t xsum = 0;
  for (std::size_t i = 1; i < star; ++i) {
    xsum ^= static_cast<uint8_t>(sentence[i]);
  }
  char hex_buf[3] = {sentence[star + 1], sentence[star + 2], '\0'};
  char* endp = nullptr;
  const unsigned long expected = std::strtoul(hex_buf, &endp, 16);
  if (endp != hex_buf + 2 || static_cast<uint8_t>(expected) != xsum) {
    return obs;
  }

  std::vector<std::string_view> fields;
  fields.reserve(16);
  std::size_t pos = 1;
  while (pos <= star) {
    const auto comma = sentence.find(',', pos);
    const std::size_t end = (comma == std::string_view::npos || comma > star) ? star : comma;
    fields.push_back(sentence.substr(pos, end - pos));
    if (end == star) break;
    pos = end + 1;
  }
  if (fields.size() < 10) return obs;
  if (fields[0].size() < 3 || fields[0].substr(fields[0].size() - 3) != "GGA") return obs;

  auto parse_dbl = [](std::string_view sv, double def_val) -> double {
    if (sv.empty()) return def_val;
    std::string tmp(sv);
    char* ep = nullptr;
    const double v = std::strtod(tmp.c_str(), &ep);
    return (ep != tmp.c_str() && std::isfinite(v)) ? v : def_val;
  };
  auto parse_dm = [&](std::string_view dm, std::string_view hemi) -> double {
    if (dm.empty()) return 0.0;
    const double raw = parse_dbl(dm, 0.0);
    const double deg = std::floor(raw / 100.0);
    const double minutes = raw - deg * 100.0;
    double out = deg + minutes / 60.0;
    if (!hemi.empty() && (hemi[0] == 'S' || hemi[0] == 'W')) out = -out;
    return out;
  };

  obs.valid = true;
  obs.fix_quality = static_cast<int>(parse_dbl(fields[6], 0.0));
  obs.satellites = static_cast<int>(parse_dbl(fields[7], 0.0));
  obs.hdop = parse_dbl(fields[8], 99.9);
  if (obs.fix_quality > 0) {
    obs.latitude = parse_dm(fields[2], fields[3]);
    obs.longitude = parse_dm(fields[4], fields[5]);
    obs.altitude = parse_dbl(fields[9], 0.0);
  }
  if (obs.fix_quality == 4 && obs.satellites >= 8 && obs.hdop <= 2.2) {
    obs.admitted_tight = true;
    obs.admitted_coarse = true;
    obs.pos_std_m = std::max(0.02, 0.025 * std::max(0.7, obs.hdop));
  } else if (obs.fix_quality == 5 && obs.satellites >= 6 && obs.hdop <= 3.5) {
    obs.admitted_coarse = true;
    obs.pos_std_m = std::clamp(0.22 * std::max(0.8, obs.hdop), 0.14, 0.85);
  } else if (obs.fix_quality == 2 && obs.satellites >= 6 && obs.hdop <= 3.5) {
    obs.admitted_coarse = true;
    obs.pos_std_m = std::clamp(0.45 * std::max(0.9, obs.hdop), 0.35, 1.50);
  } else if (obs.fix_quality == 1 && obs.satellites >= 5 && obs.hdop <= 4.0) {
    obs.admitted_coarse = true;
    obs.pos_std_m = std::clamp(1.35 * std::max(1.0, obs.hdop), 1.10, 4.50);
  }
  return obs;
}

struct ScanObservability {
  bool observable{false};
  std::string reason{"insufficient_points"};
  std::size_t valid_count{0};
  double angular_span_deg{0.0};
  double anisotropy{0.0};
};

inline ScanObservability evaluate_scan_observability(
    const std::vector<std::pair<double, double>>& pts) {
  ScanObservability out{};
  out.valid_count = pts.size();
  if (pts.size() < 14u) {
    out.reason = "degenerate_open_field";
    return out;
  }
  std::array<bool, 36> sectors{};
  double mx = 0.0, my = 0.0;
  for (const auto& [px, py] : pts) {
    mx += px;
    my += py;
    const double ang = std::atan2(py, px);
    const int idx = static_cast<int>(std::floor((ang + kBridgePi) / (2.0 * kBridgePi) * 36.0)) % 36;
    sectors[static_cast<std::size_t>((idx + 36) % 36)] = true;
  }
  std::size_t active_sec = 0;
  for (bool b : sectors) {
    if (b) ++active_sec;
  }
  out.angular_span_deg = static_cast<double>(active_sec) * 10.0;
  if (active_sec < 4u) {
    out.reason = "degenerate_open_field";
    return out;
  }
  mx /= static_cast<double>(pts.size());
  my /= static_cast<double>(pts.size());
  double cxx = 0.0, cxy = 0.0, cyy = 0.0;
  for (const auto& [px, py] : pts) {
    const double dx = px - mx, dy = py - my;
    cxx += dx * dx;
    cxy += dx * dy;
    cyy += dy * dy;
  }
  const double tr = cxx + cyy;
  const double det = cxx * cyy - cxy * cxy;
  const double disc = std::sqrt(std::max(0.0, 0.25 * tr * tr - det));
  const double l1 = std::max(1e-6, 0.5 * tr + disc);
  const double l2 = std::max(0.0, 0.5 * tr - disc);
  out.anisotropy = l2 / l1;
  if (l1 < 0.25) {
    out.reason = "degenerate_point_cluster";
    return out;
  }
  out.observable = true;
  out.reason = "structured_geometry";
  return out;
}

struct ScanMatchResult {
  bool admitted{false};
  std::string reason{"unmatched"};
  double map_x{0.0};
  double map_y{0.0};
  double map_yaw{0.0};
  double score{0.0};
  double inlier_ratio{0.0};
  double peak_ratio{1.0};
  double pos_std_m{99.9};
  double yaw_std_rad{kBridgePi};
  double elapsed_ms{0.0};
};

class StructuralScanMatcher {
 public:
  StructuralScanMatcher(int width, int height, double res, double ox, double oy,
                        const std::vector<int8_t>& cells,
                        std::vector<std::pair<double, double>> anchors = {},
                        int blur_rad = 4, double sigma_m = 0.26)
      : width_(width), height_(height), res_(res), ox_(ox), oy_(oy),
        indoor_anchors_(std::move(anchors)) {
    const std::size_t n = static_cast<std::size_t>(width_ * height_);
    free_mask_.assign(n, 0);
    likelihood_.assign(n, 0.0f);
    std::vector<std::tuple<int, int, float>> offs;
    const double inv_2s2 = 1.0 / std::max(1e-5, 2.0 * sigma_m * sigma_m);
    for (int dy = -blur_rad; dy <= blur_rad; ++dy) {
      for (int dx = -blur_rad; dx <= blur_rad; ++dx) {
        const double d2 = static_cast<double>(dx * dx + dy * dy) * (res_ * res_);
        const float w = static_cast<float>(std::exp(-d2 * inv_2s2));
        if (w >= 0.05f) offs.emplace_back(dx, dy, w);
      }
    }
    for (int i = 0; i < width_ * height_; ++i) {
      const int8_t c = cells[static_cast<std::size_t>(i)];
      if (c == 0) free_mask_[static_cast<std::size_t>(i)] = 1;
      if (c > 49) {
        ++obstacle_count_;
        const int gx = i % width_;
        const int gy = i / width_;
        for (const auto& [dx, dy, w] : offs) {
          const int nx = gx + dx, ny = gy + dy;
          if (nx >= 0 && nx < width_ && ny >= 0 && ny < height_) {
            const auto nidx = static_cast<std::size_t>(ny * width_ + nx);
            if (w > likelihood_[nidx]) likelihood_[nidx] = w;
          }
        }
      }
    }
    pad_ = std::clamp(static_cast<int>(std::ceil(28.0 / std::max(0.05, res_))), 16, 160);
    stride_ = width_ + 2 * pad_;
    padded_like_.assign(static_cast<std::size_t>((height_ + 2 * pad_) * stride_), 0.0f);
    for (int gy = 0; gy < height_; ++gy) {
      const int dst = (gy + pad_) * stride_ + pad_;
      const int src = gy * width_;
      std::copy_n(likelihood_.data() + src, width_, padded_like_.data() + dst);
    }
  }

  const std::vector<std::pair<double, double>>& indoor_anchors() const noexcept {
    return indoor_anchors_;
  }

  ScanMatchResult match(
      const std::vector<std::pair<double, double>>& points_base,
      const std::vector<std::pair<double, double>>& centers_xy,
      double search_radius_m = 1.8,
      std::optional<double> yaw_center_rad = std::nullopt,
      double yaw_half_window_rad = kBridgePi,
      double min_inlier_ratio = 0.55,
      double min_peak_ratio = 1.25) const {
    const auto t0 = std::chrono::steady_clock::now();
    ScanMatchResult out{};
    const auto obs = evaluate_scan_observability(points_base);
    if (!obs.observable) {
      out.reason = obs.reason;
      return out;
    }
    if (obstacle_count_ < 8 || centers_xy.empty()) {
      out.reason = "empty_prior_structure";
      return out;
    }

    std::vector<std::pair<double, double>> pts;
    const std::size_t step_p = std::max<std::size_t>(1u, points_base.size() / 64u);
    for (std::size_t i = 0; i < points_base.size(); i += step_p) pts.push_back(points_base[i]);
    std::vector<std::pair<double, double>> coarse_pts;
    const std::size_t step_c = std::max<std::size_t>(1u, pts.size() / 24u);
    for (std::size_t i = 0; i < pts.size(); i += step_c) coarse_pts.push_back(pts[i]);

    const double coarse_xy_step = std::max(res_ * 1.2, std::clamp(search_radius_m / 7.0, 0.16, 0.30));
    const double coarse_yaw_step = 6.0 * (kBridgePi / 180.0);
    std::vector<double> yaws;
    if (!yaw_center_rad.has_value() || yaw_half_window_rad >= kBridgePi - 1e-3) {
      const int ny = static_cast<int>(std::round(2.0 * kBridgePi / coarse_yaw_step));
      for (int i = 0; i < ny; ++i) yaws.push_back(-kBridgePi + i * (2.0 * kBridgePi / ny));
    } else {
      const int sy = std::max(1, static_cast<int>(std::ceil(yaw_half_window_rad / coarse_yaw_step)));
      for (int k = -sy; k <= sy; ++k) yaws.push_back(bridge_wrap_angle(*yaw_center_rad + k * coarse_yaw_step));
    }

    const double inv_res = 1.0 / res_;
    struct Cand { int base_idx; double mx; double my; };
    std::vector<Cand> cands;
    const int rad_steps = std::max(0, static_cast<int>(std::ceil(search_radius_m / coarse_xy_step)));
    for (const auto& [cx, cy] : centers_xy) {
      for (int ix = -rad_steps; ix <= rad_steps; ++ix) {
        for (int iy = -rad_steps; iy <= rad_steps; ++iy) {
          if (std::hypot(ix * coarse_xy_step, iy * coarse_xy_step) > search_radius_m + 1e-6) continue;
          const double mx = cx + ix * coarse_xy_step;
          const double my = cy + iy * coarse_xy_step;
          if (!pose_in_free(mx, my)) continue;
          const int cgx = static_cast<int>(std::floor((mx - ox_) * inv_res));
          const int cgy = static_cast<int>(std::floor((my - oy_) * inv_res));
          const double snapped_mx = ox_ + (static_cast<double>(cgx) + 0.5) * res_;
          const double snapped_my = oy_ + (static_cast<double>(cgy) + 0.5) * res_;
          cands.push_back(Cand{(cgy + pad_) * stride_ + (cgx + pad_), snapped_mx, snapped_my});
        }
      }
    }
    if (cands.empty()) {
      out.reason = "no_free_candidate_in_window";
      return out;
    }

    struct YawPeak { double sc; double mx; double my; double yw; };
    std::vector<YawPeak> yaw_best;
    yaw_best.reserve(yaws.size());
    std::vector<int> flat_offs;
    flat_offs.reserve(coarse_pts.size());
    const double inv_nc = 1.0 / std::max<std::size_t>(1u, coarse_pts.size());

    for (double yw : yaws) {
      const double c = std::cos(yw), s = std::sin(yw);
      flat_offs.clear();
      for (const auto& [px, py] : coarse_pts) {
        const int dgx = static_cast<int>(std::lround((c * px - s * py) * inv_res));
        const int dgy = static_cast<int>(std::lround((s * px + c * py) * inv_res));
        if (dgx >= -pad_ && dgx <= pad_ && dgy >= -pad_ && dgy <= pad_) {
          flat_offs.push_back(dgy * stride_ + dgx);
        }
      }
      float best_tot = -1.0f;
      double bmx = 0.0, bmy = 0.0;
      for (const auto& cd : cands) {
        float tot = 0.0f;
        for (int off : flat_offs) {
          tot += padded_like_[static_cast<std::size_t>(cd.base_idx + off)];
        }
        if (tot > best_tot) {
          best_tot = tot;
          bmx = cd.mx;
          bmy = cd.my;
        }
      }
      yaw_best.push_back(YawPeak{static_cast<double>(best_tot) * inv_nc, bmx, bmy, yw});
    }
    std::sort(yaw_best.begin(), yaw_best.end(),
              [](const YawPeak& a, const YawPeak& b) { return a.sc > b.sc; });

    auto refine_peak = [&](double ix, double iy, double iyaw, bool full_stages) {
      double bx = ix, by = iy, byaw = iyaw;
      auto [bsc, _] = score_pose(pts, bx, by, byaw);
      const std::array<std::pair<double, double>, 3> stages = {{
          {0.18, 3.2 * (kBridgePi / 180.0)},
          {0.06, 1.1 * (kBridgePi / 180.0)},
          {0.025, 0.35 * (kBridgePi / 180.0)},
      }};
      const std::size_t n_st = full_stages ? 3u : 2u;
      for (std::size_t si = 0; si < n_st; ++si) {
        const auto [xy_s, y_s] = stages[si];
        for (int iter = 0; iter < 3; ++iter) {
          bool improved = false;
          const std::pair<double, double> kDirs[8] = {
              {-xy_s, 0.0}, {xy_s, 0.0}, {0.0, -xy_s}, {0.0, xy_s},
              {-xy_s, -xy_s}, {xy_s, xy_s}, {-xy_s, xy_s}, {xy_s, -xy_s}};
          for (const auto& [dx, dy] : kDirs) {
            const double nx = bx + dx, ny = by + dy;
            if (!pose_in_free(nx, ny)) continue;
            const auto [sc, inl] = score_pose(pts, nx, ny, byaw);
            (void)inl;
            if (sc > bsc + 1e-5) {
              bsc = sc; bx = nx; by = ny; improved = true;
            }
          }
          for (double dyaw : {-y_s, y_s, -2.0 * y_s, 2.0 * y_s}) {
            const double nyaw = bridge_wrap_angle(byaw + dyaw);
            const auto [sc, inl] = score_pose(pts, bx, by, nyaw);
            (void)inl;
            if (sc > bsc + 1e-5) {
              bsc = sc; byaw = nyaw; improved = true;
            }
          }
          if (!improved) break;
        }
      }
      return std::tuple<double, double, double, double>{bsc, bx, by, byaw};
    };

    const auto [top_sc, best_x, best_y, best_yaw] =
        refine_peak(yaw_best[0].mx, yaw_best[0].my, yaw_best[0].yw, true);
    (void)top_sc;

    double second_score = 0.0;
    for (std::size_t i = 1; i < yaw_best.size(); ++i) {
      if (std::abs(bridge_wrap_angle(yaw_best[i].yw - best_yaw)) >= 24.0 * (kBridgePi / 180.0) ||
          std::hypot(yaw_best[i].mx - best_x, yaw_best[i].my - best_y) >= 0.90) {
        std::tie(second_score, std::ignore, std::ignore, std::ignore) =
            refine_peak(yaw_best[i].mx, yaw_best[i].my, yaw_best[i].yw, false);
        break;
      }
    }

    const auto [final_score, inliers] = score_pose(pts, best_x, best_y, best_yaw);
    const double inlier_ratio = static_cast<double>(inliers) / std::max<std::size_t>(1u, pts.size());
    const double peak_ratio = (second_score > 0.0) ? (final_score / std::max(0.05, second_score)) : 9.99;
    const double elapsed = std::chrono::duration<double, std::milli>(
        std::chrono::steady_clock::now() - t0).count();

    out.map_x = best_x;
    out.map_y = best_y;
    out.map_yaw = best_yaw;
    out.score = final_score;
    out.inlier_ratio = inlier_ratio;
    out.peak_ratio = peak_ratio;
    out.elapsed_ms = elapsed;

    if (inlier_ratio < min_inlier_ratio) {
      out.reason = "low_scan_inlier_ratio";
      return out;
    }
    if (peak_ratio < min_peak_ratio) {
      out.reason = "symmetric_heading_ambiguity";
      return out;
    }
    out.admitted = true;
    out.reason = "scan_map_matched";
    out.pos_std_m = std::max(0.03, 0.14 * (1.0 - 0.5 * std::min(1.0, inlier_ratio)));
    out.yaw_std_rad = std::max(0.6, 3.2 * (1.0 - 0.55 * std::min(1.0, inlier_ratio))) * (kBridgePi / 180.0);
    return out;
  }

 private:
  bool pose_in_free(double mx, double my) const noexcept {
    const int gx = static_cast<int>(std::floor((mx - ox_) / res_));
    const int gy = static_cast<int>(std::floor((my - oy_) / res_));
    if (gx < 0 || gx >= width_ || gy < 0 || gy >= height_) return false;
    return free_mask_[static_cast<std::size_t>(gy * width_ + gx)] != 0;
  }

  std::pair<double, int> score_pose(const std::vector<std::pair<double, double>>& pts,
                                    double mx, double my, double myaw) const noexcept {
    const double c = std::cos(myaw), s = std::sin(myaw);
    const double inv_res = 1.0 / res_;
    double tot = 0.0;
    int inliers = 0;
    for (const auto& [px, py] : pts) {
      // Continuous bilinear interpolation anchored at cell centers `(gx + 0.5, gy + 0.5)`
      const double fx = ((c * px - s * py + mx) - ox_) * inv_res - 0.5;
      const double fy = ((s * px + c * py + my) - oy_) * inv_res - 0.5;
      const int gx = static_cast<int>(std::floor(fx));
      const int gy = static_cast<int>(std::floor(fy));
      if (gx >= -1 && gx < width_ && gy >= -1 && gy < height_) {
        const double ux = fx - static_cast<double>(gx);
        const double uy = fy - static_cast<double>(gy);
        const int base = (gy + pad_) * stride_ + (gx + pad_);
        const double v00 = padded_like_[static_cast<std::size_t>(base)];
        const double v10 = padded_like_[static_cast<std::size_t>(base + 1)];
        const double v01 = padded_like_[static_cast<std::size_t>(base + stride_)];
        const double v11 = padded_like_[static_cast<std::size_t>(base + stride_ + 1)];
        const double val = (1.0 - uy) * ((1.0 - ux) * v00 + ux * v10) +
                           uy * ((1.0 - ux) * v01 + ux * v11);
        tot += val;
        if (val >= 0.42) ++inliers;
      }
    }
    return {tot / std::max<std::size_t>(1u, pts.size()), inliers};
  }

  int width_{0};
  int height_{0};
  double res_{0.20};
  double ox_{0.0};
  double oy_{0.0};
  int obstacle_count_{0};
  int pad_{16};
  int stride_{32};
  std::vector<uint8_t> free_mask_;
  std::vector<float> likelihood_;
  std::vector<float> padded_like_;
  std::vector<std::pair<double, double>> indoor_anchors_;
};

class EpochContinuousOdomFuser {
  struct Sample { double t; SE2Transform pose; };
  static constexpr double kWheelMaxGap = 0.35;
  static constexpr double kLioMaxGap = 0.55;

  static SE2Transform delta(const SE2Transform& a, const SE2Transform& b) noexcept {
    const double dx = b.tx - a.tx, dy = b.ty - a.ty;
    const double c = std::cos(a.yaw), s = std::sin(a.yaw);
    return {c*dx + s*dy, -s*dx + c*dy, bridge_wrap_angle(b.yaw - a.yaw)};
  }

  static SE2Transform compose(const SE2Transform& a, const SE2Transform& b) noexcept {
    SE2Transform result;
    a.apply_pose(b.tx, b.ty, b.yaw, result.tx, result.ty, result.yaw);
    return result;
  }

  std::optional<SE2Transform> wheel_at(double t) const noexcept {
    auto hi = std::lower_bound(wheels_.begin(), wheels_.end(), t,
        [](const Sample& a, double stamp) { return a.t < stamp; });
    if (hi == wheels_.end()) return {};
    if (hi->t == t) return hi->pose;
    if (hi == wheels_.begin()) return {};
    const auto& lo = *std::prev(hi);
    const double dt = hi->t - lo.t;
    if (dt > kWheelMaxGap) return {};
    const double r = (t - lo.t) / dt;
    return SE2Transform{std::lerp(lo.pose.tx, hi->pose.tx, r), std::lerp(lo.pose.ty, hi->pose.ty, r),
                        bridge_wrap_angle(lo.pose.yaw + r*bridge_wrap_angle(hi->pose.yaw - lo.pose.yaw))};
  }

  std::optional<SE2Transform> project(double t) const noexcept {
    if (!anchor_ || t < anchor_->t) return {};
    if (t == anchor_->t) return anchor_->pose;
    auto a = wheel_at(anchor_->t), b = wheel_at(t);
    if (!a || !b) return {};
    return compose(anchor_->pose, delta(*a, *b));
  }

  void block() noexcept {
    blocked_ = true;
    source_ = "continuity_unavailable";
  }

 public:
  void ingest_wheel_imu(double x, double y, double yaw, double t,
                        double& ox, double& oy, double& oyaw) noexcept {
    if (!std::isfinite(x) || !std::isfinite(y) || !std::isfinite(yaw) || !std::isfinite(t) ||
        (!wheels_.empty() && t < wheels_.back().t)) block();
    if (blocked_ || (!wheels_.empty() && t == wheels_.back().t)) return pose(ox, oy, oyaw);
    const SE2Transform wheel{x, y, yaw};
    if (!wheels_.empty() && t - wheels_.back().t > kWheelMaxGap && anchor_ && t-anchor_->t > kWheelMaxGap) {
      block();
      return pose(ox, oy, oyaw);
    }
    wheels_.push_back({t, wheel});
    if (wheels_.size() > 512) wheels_.pop_front();
    if (!lio_) {
      anchor_ = Sample{t, wheel};
      output_ = wheel;
      source_ = "wheel_imu_local";
    } else if (t >= anchor_->t) {
      // Project all wheel motion since the last LIO anchor, including the interval
      // before the missing LIO stream crosses the watchdog threshold.
      const auto current = project(t);
      if (current) output_ = *current;
      if (t - lio_->t > kLioMaxGap || degraded_) {
        if (!current) block();
        else {
          if (!degraded_) ++events_;
          degraded_ = true;
          source_ = "wheel_imu_bridge";
          anchor_ = Sample{t, *current};
        }
      }
    }
    pose(ox, oy, oyaw);
  }

  void ingest_livo(double x, double y, double yaw, double t, double std_m,
                   double& ox, double& oy, double& oyaw) noexcept {
    if (!std::isfinite(x) || !std::isfinite(y) || !std::isfinite(yaw) || !std::isfinite(t) ||
        !std::isfinite(std_m) || std_m < 0 || (lio_ && t < lio_->t)) block();
    if (blocked_ || (lio_ && t == lio_->t)) return pose(ox, oy, oyaw);
    const SE2Transform raw{x,y,yaw};
    const auto prev = lio_;
    auto wheel = wheel_at(t);
    if (!prev && !wheels_.empty() && !wheel) return pose(ox,oy,oyaw);
    lio_ = Sample{t,raw};
    SE2Transform corrected = wheel.value_or(raw);
    if (prev) {
      const auto previous_wheel = wheel_at(prev->t);
      const auto motion = delta(prev->pose,raw);
      const double dt = t - prev->t;
      if (dt > kLioMaxGap && (!previous_wheel || !wheel)) {
        block();
        return pose(ox,oy,oyaw);
      }
      bool jump = std_m > .45;
      if (previous_wheel && wheel) {
        const auto reference = delta(*previous_wheel,*wheel);
        jump = jump || std::hypot(motion.tx-reference.tx,motion.ty-reference.ty) >
                            std::max(.35,.55*std::hypot(reference.tx,reference.ty)) ||
                       std::abs(bridge_wrap_angle(motion.yaw-reference.yaw)) > .38;
      } else {
        jump = jump || std::hypot(motion.tx,motion.ty)>std::max(.35,2.2*dt) ||
                       std::abs(motion.yaw)>std::max(.38,2.8*dt);
      }
      if (jump) {
        if (!degraded_) ++events_;
        degraded_ = true;
        good_frames_ = 0;
        source_ = "wheel_imu_bridge";
        if (!wheel) block();
        return pose(ox,oy,oyaw);
      }
      if (degraded_) {
        if (++good_frames_ < 3) return pose(ox,oy,oyaw);
        const auto overlap = project(t);
        if (!overlap) return pose(ox,oy,oyaw);
        corrected = *overlap;
      } else {
        corrected = compose(anchor_->pose,motion);
      }
    } else if (std_m > .45) {
      lio_.reset();
      return pose(ox,oy,oyaw);
    }
    anchor_ = Sample{t,corrected};
    output_ = corrected;
    if (!wheels_.empty() && wheels_.back().t > t)
      output_ = project(wheels_.back().t).value_or(corrected);
    source_ = "fast_livo2";
    degraded_ = false;
    good_frames_ = 0;
    pose(ox,oy,oyaw);
  }

  bool initialized() const noexcept { return anchor_.has_value() && !blocked_; }
  bool livo_degraded() const noexcept { return degraded_ || blocked_; }
  int degeneration_events() const noexcept { return events_; }
  std::string_view active_source() const noexcept { return source_; }
  void pose(double& x, double& y, double& yaw) const noexcept {
    if (!initialized()) { x = y = yaw = std::numeric_limits<double>::quiet_NaN(); return; }
    x = output_.tx; y = output_.ty; yaw = output_.yaw;
  }
  void reset() noexcept { *this = EpochContinuousOdomFuser{}; }

 private:
  std::deque<Sample> wheels_;
  std::optional<Sample> anchor_, lio_;
  SE2Transform output_;
  bool degraded_{false}, blocked_{false};
  int events_{0}, good_frames_{0};
  std::string_view source_{"uninitialized"};
};

class GnssSlamFusionEngine {
 public:
  explicit GnssSlamFusionEngine(std::array<double, 3> origin_lla,
                                std::pair<double, double> lever_arm_xy,
                                double min_span_m = 0.85,
                                double max_rms_m = 0.35)
      : origin_lla_(origin_lla), lever_arm_xy_(lever_arm_xy),
        min_span_m_(min_span_m), max_rms_m_(max_rms_m) {}

  void set_origin_lla(const std::array<double, 3>& lla) noexcept {
    if (lla != origin_lla_) {
      reset_cold_boot();
      matcher_.reset();
      origin_lla_ = lla;
    }
  }
  const std::array<double, 3>& origin_lla() const noexcept { return origin_lla_; }

  void set_lever_arm(double lx, double ly) noexcept {
    if (std::isfinite(lx) && std::isfinite(ly) && std::hypot(lx, ly) <= 3.0) {
      if (lever_arm_xy_ != std::make_pair(lx, ly)) reset_cold_boot();
      lever_arm_xy_ = {lx, ly};
    }
  }
  std::pair<double, double> lever_arm_xy() const noexcept { return lever_arm_xy_; }

  void set_structural_matcher(std::shared_ptr<StructuralScanMatcher> m) noexcept {
    if (matcher_ != m) reset_cold_boot();
    matcher_ = std::move(m);
  }
  void set_warm_pose(double mx, double my, double myaw) noexcept {
    warm_pose_ = std::array<double, 3>{mx, my, myaw};
  }

  void reset_cold_boot() noexcept {
    warm_pose_.reset();
    t_map_odom_ = SE2Transform{};
    ekf_tf_ = SE2Transform{};
    aligned_ = false;
    slam_degraded_ = false;
    bootstrap_recommended_ = false;
    mode_ = "UNALIGNED";
    reloc_method_ = "pending";
    observability_ = "unknown";
    cov_ = {{{25.0, 0.0, 0.0}, {0.0, 25.0, 0.0}, {0.0, 0.0, 9.8696}}};
    samples_.clear();
    stat_cluster_.clear();
    prev_odom_.reset();
    chord_anchor_.reset();
    last_rms_m_.reset();
    last_fix_.reset();
    last_enu_.reset();
    updates_applied_ = 0;
    outliers_rejected_ = 0;

    indoor_refinements_ = 0;
  }

  bool aligned() const noexcept { return aligned_; }
  const std::string& mode() const noexcept { return mode_; }
  const std::string& reloc_method() const noexcept { return reloc_method_; }
  const std::string& observability() const noexcept { return observability_; }
  bool bootstrap_recommended() const noexcept { return bootstrap_recommended_; }
  const SE2Transform& t_map_odom() const noexcept { return t_map_odom_; }
  int updates_applied() const noexcept { return updates_applied_; }
  int outliers_rejected() const noexcept { return outliers_rejected_; }
  int indoor_refinements() const noexcept { return indoor_refinements_; }
  std::optional<double> last_rms_m() const noexcept { return last_rms_m_; }
  const std::optional<GnssObservation>& last_fix() const noexcept { return last_fix_; }
  const std::optional<std::pair<double, double>>& last_enu() const noexcept { return last_enu_; }

  double pos_std_m() const noexcept {
    return std::sqrt(std::max(1e-6, 0.5 * (cov_[0][0] + cov_[1][1])));
  }
  double yaw_std_deg() const noexcept {
    return std::sqrt(std::max(1e-8, cov_[2][2])) * (180.0 / kBridgePi);
  }

  void mark_rtk_timeout() noexcept {
    if (aligned_) mode_ = "INDOOR_ODOM_HOLD";
  }

  void step_odometry(double ox, double oy, double oyaw, bool slam_degraded = false) noexcept {
    slam_degraded_ = slam_degraded;
    if (!prev_odom_.has_value()) {
      prev_odom_ = {ox, oy, oyaw};
      return;
    }
    const double ds = std::hypot(ox - (*prev_odom_)[0], oy - (*prev_odom_)[1]);
    const double dyaw = std::abs(bridge_wrap_angle(oyaw - (*prev_odom_)[2]));
    prev_odom_ = {ox, oy, oyaw};
    if (!aligned_ || (ds < 1e-4 && dyaw < 1e-5)) return;
    const double mult = slam_degraded ? 4.5 : 1.0;
    const double qp = (0.0028 * ds + 1e-5) * mult;
    const double qy = (0.0006 * ds + 0.0025 * dyaw + 1e-6) * mult;
    cov_[0][0] = std::min(9.0, cov_[0][0] + qp);
    cov_[1][1] = std::min(9.0, cov_[1][1] + qp);
    cov_[2][2] = std::min(1.0, cov_[2][2] + qy);
  }

  std::optional<ScanMatchResult> try_scan_relocalization_or_refine(
      const std::vector<std::pair<double, double>>& scan_pts_base,
      double ox, double oy, double oyaw) {
    const auto obs = evaluate_scan_observability(scan_pts_base);
    observability_ = obs.reason;
    if (!matcher_) {
      if (!aligned_ && last_fix_.has_value() && last_fix_->admitted_coarse) {
        bootstrap_recommended_ = true;
      }
      return std::nullopt;
    }

    if (aligned_) {
      // Require genuine 2D corner/orthogonal geometry (`anisotropy >= 0.025`, `peak_ratio >= 1.25`)
      // so a 1D straight wall cannot slide `t_map_odom_` longitudinally, while scaling `search_r`
      // with EKF `pos_std_m()` so 30m+ NO_FIX odom drift snaps cleanly onto L-corner entrances!
      if (mode_ == "INDOOR_ODOM_HOLD" && obs.observable && obs.anisotropy >= 0.025) {
        double px = 0.0, py = 0.0, pyaw = 0.0;
        t_map_odom_.apply_pose(ox, oy, oyaw, px, py, pyaw);
        const double search_r = std::clamp(2.5 * pos_std_m() + 0.45, 0.55, 1.65);
        const auto res = matcher_->match(
            scan_pts_base, {{px, py}}, search_r, pyaw, 12.0 * (kBridgePi / 180.0), 0.62, 1.25);
        if (res.admitted) {
          const double tf_yaw = bridge_wrap_angle(res.map_yaw - oyaw);
          const double c = std::cos(tf_yaw), s = std::sin(tf_yaw);
          const SE2Transform target{
              res.map_x - (c * ox - s * oy),
              res.map_y - (s * ox + c * oy),
              tf_yaw};
          ekf_tf_ = blend_se2(ekf_tf_, target, 0.60, 0.50, 0.45, 0.06);
          t_map_odom_ = ekf_tf_;
          cov_[0][0] = std::min(cov_[0][0], res.pos_std_m * res.pos_std_m);
          cov_[1][1] = std::min(cov_[1][1], res.pos_std_m * res.pos_std_m);
          cov_[2][2] = std::min(cov_[2][2], res.yaw_std_rad * res.yaw_std_rad);
          ++indoor_refinements_;
        }
        return res;
      }
      return std::nullopt;
    }

    if (warm_pose_.has_value() && obs.observable) {
      const auto& wp = *warm_pose_;
      const auto res = matcher_->match(
          scan_pts_base, {{wp[0], wp[1]}}, 0.65, wp[2], 18.0 * (kBridgePi / 180.0), 0.58, 1.20);
      if (res.admitted) {
        solve_known_pose(res.map_x, res.map_y, res.map_yaw, ox, oy, oyaw,
                         res.pos_std_m, res.yaw_std_rad,
                         (last_fix_ && last_fix_->admitted_tight) ? "RTK_FIXED" : "INDOOR_ODOM_HOLD",
                         "WARM_START_SCAN_VERIFIED");
        return res;
      }
    }

    if (last_enu_.has_value() && last_fix_.has_value() && last_fix_->admitted_coarse) {
      if (!obs.observable) {
        bootstrap_recommended_ = true;
        ScanMatchResult deg{};
        deg.reason = obs.reason;
        return deg;
      }
      const double rad_m = std::clamp(2.5 * last_fix_->pos_std_m + 0.35, 1.0, 3.5);
      const auto res = matcher_->match(
          scan_pts_base, {{last_enu_->first, last_enu_->second}}, rad_m,
          std::nullopt, kBridgePi, 0.55, 1.28);
      if (res.admitted) {
        solve_known_pose(res.map_x, res.map_y, res.map_yaw, ox, oy, oyaw,
                         std::min(res.pos_std_m, last_fix_->pos_std_m), res.yaw_std_rad,
                         last_fix_->admitted_tight ? "RTK_FIXED" : "GNSS_FUSED",
                         "GNSS_SEEDED_LIVO_SCAN_LOCK");
      } else {
        bootstrap_recommended_ = true;
      }
      return res;
    }

    if (!matcher_->indoor_anchors().empty() && obs.observable) {
      const auto res = matcher_->match(
          scan_pts_base, matcher_->indoor_anchors(), 3.2, std::nullopt, kBridgePi, 0.58, 1.30);
      if (res.admitted) {
        solve_known_pose(res.map_x, res.map_y, res.map_yaw, ox, oy, oyaw,
                         res.pos_std_m, res.yaw_std_rad,
                         "INDOOR_ODOM_HOLD", "INDOOR_LIVO_MAP_LOCK");
      }
      return res;
    }
    return std::nullopt;
  }

  SE2Transform observe_gnss(const GnssObservation& obs,
                            double ox, double oy, double oyaw,
                            bool slam_degraded = false) noexcept {
    step_odometry(ox, oy, oyaw, slam_degraded);
    last_fix_ = obs;
    if (!obs.admitted_coarse) {
      if (aligned_) mode_ = (obs.fix_quality == 5) ? "RTK_FLOAT_HOLD" : "INDOOR_ODOM_HOLD";
      return t_map_odom_;
    }

    double east = 0.0, north = 0.0, up = 0.0;
    lla_to_enu(obs.latitude, obs.longitude, obs.altitude, origin_lla_, east, north, up);
    last_enu_ = {east, north};
    const double sigma = std::max(0.02, obs.pos_std_m);
    const auto [ax, ay] = antenna_in_odom(ox, oy, oyaw);

    if (!aligned_ && obs.heading_rad.has_value() &&
        (obs.admitted_tight || obs.fix_quality == 2 || obs.fix_quality == 4 || obs.fix_quality == 5)) {
      const double ch = std::cos(*obs.heading_rad), sh = std::sin(*obs.heading_rad);
      const double be = east - (ch * lever_arm_xy_.first - sh * lever_arm_xy_.second);
      const double bn = north - (sh * lever_arm_xy_.first + ch * lever_arm_xy_.second);
      return solve_known_pose(be, bn, *obs.heading_rad, ox, oy, oyaw, sigma, obs.heading_std_rad,
                              obs.admitted_tight ? "RTK_FIXED" : "GNSS_FUSED",
                              "GNSS_DUAL_HEADING_INSTANT");
    }

    if (!aligned_) {
      if (obs.fix_quality == 2 || obs.fix_quality == 4 || obs.fix_quality == 5) {
        if (samples_.empty()) {
          stat_cluster_.push_back({east, north, sigma});
          auto [ae, an, asig] = avg_cluster();
          samples_.push_back({ax, ay, oyaw, ae, an, asig});
        } else if (samples_.size() == 1u && std::hypot(ax - samples_[0].ax, ay - samples_[0].ay) < 0.08) {
          if (stat_cluster_.size() >= 12u) stat_cluster_.pop_front();
          stat_cluster_.push_back({east, north, sigma});
          auto [ae, an, asig] = avg_cluster();
          samples_[0].east = ae;
          samples_[0].north = an;
          samples_[0].sigma = asig;
        } else if (std::hypot(ax - samples_.back().ax, ay - samples_.back().ay) >= 0.12) {
          samples_.push_back({ax, ay, oyaw, east, north, sigma});
          if (samples_.size() > 64u) samples_.erase(samples_.begin());
        }

        const double req_span = (obs.fix_quality == 4) ? min_span_m_ : std::max(1.25, min_span_m_ * 1.45);
        if (const auto solved = solve_procrustes(req_span)) {
          const auto [tf, rms, ystd] = *solved;
          t_map_odom_ = tf;
          ekf_tf_ = tf;
          last_rms_m_ = rms;
          const double pvar = std::max(0.0009, rms * rms);
          cov_ = {{{pvar, 0.0, 0.0}, {0.0, pvar, 0.0}, {0.0, 0.0, ystd * ystd}}};
          aligned_ = true;
          mode_ = obs.admitted_tight ? "RTK_FIXED" : "GNSS_FUSED";
          reloc_method_ = "GNSS_ACTIVE_SHORT_BASELINE";
          bootstrap_recommended_ = false;
          ++updates_applied_;
          chord_anchor_ = {ax, ay, east, north, sigma};
          return t_map_odom_;
        }
      }
      mode_ = "RTK_ALIGNING_YAW";
      bootstrap_recommended_ = true;
      return t_map_odom_;
    }

    const bool allow_float = (obs.fix_quality == 2 || obs.fix_quality == 5) &&
                             (slam_degraded_ || pos_std_m() >= 0.18);
    if (!obs.admitted_tight && !allow_float) {
      mode_ = (obs.fix_quality == 5) ? "RTK_FLOAT_HOLD" : "INDOOR_ODOM_HOLD";
      return t_map_odom_;
    }
    return ekf_update_gnss(east, north, sigma, ax, ay, obs.admitted_tight);
  }

 private:
  struct Sample { double ax, ay, oyaw, east, north, sigma; };

  std::pair<double, double> antenna_in_odom(double ox, double oy, double oyaw) const noexcept {
    const double c = std::cos(oyaw), s = std::sin(oyaw);
    return {ox + c * lever_arm_xy_.first - s * lever_arm_xy_.second,
            oy + s * lever_arm_xy_.first + c * lever_arm_xy_.second};
  }

  std::tuple<double, double, double> avg_cluster() const noexcept {
    double ws = 0.0, se = 0.0, sn = 0.0;
    for (const auto& [e, n, s] : stat_cluster_) {
      const double w = 1.0 / (s * s);
      ws += w; se += e * w; sn += n * w;
    }
    return {se / ws, sn / ws, std::sqrt(1.0 / ws)};
  }

  SE2Transform solve_known_pose(double mx, double my, double myaw,
                                double ox, double oy, double oyaw,
                                double pos_std, double yaw_std,
                                const char* md, const char* meth) noexcept {
    const double tf_yaw = bridge_wrap_angle(myaw - oyaw);
    const double c = std::cos(tf_yaw), s = std::sin(tf_yaw);
    t_map_odom_ = SE2Transform{mx - (c * ox - s * oy), my - (s * ox + c * oy), tf_yaw};
    ekf_tf_ = t_map_odom_;
    const double pv = std::max(1e-4, pos_std * pos_std);
    const double yv = std::max(1e-6, yaw_std * yaw_std);
    cov_ = {{{pv, 0.0, 0.0}, {0.0, pv, 0.0}, {0.0, 0.0, yv}}};
    aligned_ = true;
    mode_ = md;
    reloc_method_ = meth;
    bootstrap_recommended_ = false;
    last_rms_m_ = pos_std;
    ++updates_applied_;
    return t_map_odom_;
  }

  std::optional<std::tuple<SE2Transform, double, double>> solve_procrustes(double min_span) const noexcept {
    if (samples_.size() < 2u) return std::nullopt;
    double max_span = 0.0;
    for (std::size_t i = 0; i < samples_.size(); ++i) {
      for (std::size_t j = i + 1; j < samples_.size(); ++j) {
        max_span = std::max(max_span, std::hypot(samples_[i].ax - samples_[j].ax, samples_[i].ay - samples_[j].ay));
      }
    }
    if (max_span < min_span) return std::nullopt;

    double wsum = 0.0, mox = 0.0, moy = 0.0, mex = 0.0, mey = 0.0;
    for (const auto& s : samples_) {
      const double w = 1.0 / std::max(4e-4, s.sigma * s.sigma);
      wsum += w;
      mox += w * s.ax; moy += w * s.ay;
      mex += w * s.east; mey += w * s.north;
    }
    mox /= wsum; moy /= wsum; mex /= wsum; mey /= wsum;
    double s_c = 0.0, s_s = 0.0;
    for (const auto& s : samples_) {
      const double w = 1.0 / std::max(4e-4, s.sigma * s.sigma);
      const double ox = s.ax - mox, oy = s.ay - moy;
      const double ex = s.east - mex, ey = s.north - mey;
      s_c += w * (ox * ex + oy * ey);
      s_s += w * (ox * ey - oy * ex);
    }
    if (std::hypot(s_c, s_s) < 1e-6) return std::nullopt;
    const double yaw = std::atan2(s_s, s_c);
    const double c = std::cos(yaw), s = std::sin(yaw);
    const SE2Transform tf{mex - (c * mox - s * moy), mey - (s * mox + c * moy), yaw};

    double sq = 0.0;
    for (const auto& sm : samples_) {
      double px = 0.0, py = 0.0;
      tf.apply_point(sm.ax, sm.ay, px, py);
      sq += (px - sm.east) * (px - sm.east) + (py - sm.north) * (py - sm.north);
    }
    const double rms = std::sqrt(sq / static_cast<double>(samples_.size()));
    if (rms > max_rms_m_) return std::nullopt;
    const double ystd = std::max(0.008, std::atan2(std::max(0.03, rms), max_span));
    return std::tuple<SE2Transform, double, double>{tf, rms, ystd};
  }

  SE2Transform ekf_update_gnss(double east, double north, double sigma,
                               double ax, double ay, bool is_tight) noexcept {
    const double c = std::cos(ekf_tf_.yaw), s = std::sin(ekf_tf_.yaw);
    const double rx = east - (c * ax - s * ay + ekf_tf_.tx);
    const double ry = north - (s * ax + c * ay + ekf_tf_.ty);
    const double h02 = -s * ax - c * ay;
    const double h12 = c * ax - s * ay;
    const double r_var = sigma * sigma;

    const double s00 = cov_[0][0] + 2.0 * h02 * cov_[0][2] + h02 * h02 * cov_[2][2] + r_var;
    const double s01 = cov_[0][1] + h12 * cov_[0][2] + h02 * cov_[1][2] + h02 * h12 * cov_[2][2];
    const double s11 = cov_[1][1] + 2.0 * h12 * cov_[1][2] + h12 * h12 * cov_[2][2] + r_var;
    const double det = std::max(1e-12, s00 * s11 - s01 * s01);
    const double is00 = s11 / det, is01 = -s01 / det, is11 = s00 / det;
    const double maha2 = rx * (is00 * rx + is01 * ry) + ry * (is01 * rx + is11 * ry);

    if (!std::isfinite(maha2) || maha2 > 16.0) {
      ++outliers_rejected_;

      return t_map_odom_;
    }


    const double ph00 = cov_[0][0] + h02 * cov_[0][2], ph01 = cov_[0][1] + h12 * cov_[0][2];
    const double ph10 = cov_[1][0] + h02 * cov_[1][2], ph11 = cov_[1][1] + h12 * cov_[1][2];
    const double ph20 = cov_[2][0] + h02 * cov_[2][2], ph21 = cov_[2][1] + h12 * cov_[2][2];

    const double k00 = ph00 * is00 + ph01 * is01, k01 = ph00 * is01 + ph01 * is11;
    const double k10 = ph10 * is00 + ph11 * is01, k11 = ph10 * is01 + ph11 * is11;
    const double k20 = ph20 * is00 + ph21 * is01, k21 = ph20 * is01 + ph21 * is11;

    ekf_tf_.tx += k00 * rx + k01 * ry;
    ekf_tf_.ty += k10 * rx + k11 * ry;
    ekf_tf_.yaw = bridge_wrap_angle(ekf_tf_.yaw + std::clamp(k20 * rx + k21 * ry, -0.08, 0.08));

    double np[3][3]{};
    const double kh[3][3] = {
        {k00, k01, k00 * h02 + k01 * h12},
        {k10, k11, k10 * h02 + k11 * h12},
        {k20, k21, k20 * h02 + k21 * h12},
    };
    for (int i = 0; i < 3; ++i) {
      for (int j = 0; j < 3; ++j) {
        double sum = 0.0;
        for (int m = 0; m < 3; ++m) {
          sum += ((i == m ? 1.0 : 0.0) - kh[i][m]) * cov_[m][j];
        }
        np[i][j] = sum;
      }
    }
    for (int i = 0; i < 3; ++i) {
      for (int j = 0; j < 3; ++j) cov_[i][j] = 0.5 * (np[i][j] + np[j][i]);
      cov_[i][i] = std::max(1e-6, cov_[i][i]);
    }

    if (chord_anchor_.has_value()) {
      const auto& ca = *chord_anchor_;
      const double dox = ax - ca[0], doy = ay - ca[1];
      const double span = std::hypot(dox, doy);
      if (span >= 1.50) {
        const double cyw = bridge_wrap_angle(std::atan2(north - ca[3], east - ca[2]) - std::atan2(doy, dox));
        ekf_tf_.yaw = bridge_wrap_angle(ekf_tf_.yaw + 0.16 * bridge_wrap_angle(cyw - ekf_tf_.yaw));
        chord_anchor_ = {ax, ay, east, north, sigma};
      }
    } else {
      chord_anchor_ = {ax, ay, east, north, sigma};
    }

    t_map_odom_ = blend_se2(t_map_odom_, ekf_tf_,
                            slam_degraded_ ? 0.55 : (is_tight ? 0.28 : 0.14),
                            slam_degraded_ ? 0.35 : (is_tight ? 0.18 : 0.08),
                            slam_degraded_ ? 0.28 : 0.09,
                            slam_degraded_ ? 0.06 : 0.025);
    mode_ = is_tight ? "RTK_FIXED" : "GNSS_FUSED";
    last_rms_m_ = std::hypot(rx, ry);
    ++updates_applied_;
    return t_map_odom_;
  }

  std::array<double, 3> origin_lla_;
  std::pair<double, double> lever_arm_xy_;
  double min_span_m_{0.85};
  double max_rms_m_{0.35};
  std::shared_ptr<StructuralScanMatcher> matcher_;
  std::optional<std::array<double, 3>> warm_pose_;

  SE2Transform t_map_odom_{};
  SE2Transform ekf_tf_{};
  bool aligned_{false};
  bool slam_degraded_{false};
  bool bootstrap_recommended_{false};
  std::string mode_{"UNALIGNED"};
  std::string reloc_method_{"pending"};
  std::string observability_{"unknown"};
  std::array<std::array<double, 3>, 3> cov_{{{25.0, 0.0, 0.0}, {0.0, 25.0, 0.0}, {0.0, 0.0, 9.8696}}};

  std::vector<Sample> samples_;
  std::deque<std::tuple<double, double, double>> stat_cluster_;
  std::optional<std::array<double, 3>> prev_odom_;
  std::optional<std::array<double, 5>> chord_anchor_;
  std::optional<double> last_rms_m_;
  std::optional<GnssObservation> last_fix_;
  std::optional<std::pair<double, double>> last_enu_;
  int updates_applied_{0};
  int outliers_rejected_{0};

  int indoor_refinements_{0};
};

}  // namespace edge_perception
