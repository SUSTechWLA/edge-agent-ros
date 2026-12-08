#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <deque>
#include <limits>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace edge_perception {

inline constexpr double kPi = 3.14159265358979323846;
inline constexpr uint8_t kLivoxNoiseTagMask = 0x3Fu;
inline constexpr std::size_t kPointXYZRTLTStep = 26u;

struct Vec3f {
  float x{0.0f};
  float y{0.0f};
  float z{0.0f};
};

struct LivoxPoint {
  float x{0.0f};
  float y{0.0f};
  float z{0.0f};
  float intensity{0.0f};
  uint8_t tag{0};
  uint8_t line{0};
  double timestamp{0.0};
};

struct FieldDesc {
  std::string name;
  uint32_t offset{0};
  uint8_t datatype{0};
};

// ROS 2 sensor_msgs/PointField datatype constants.
inline constexpr uint8_t kPfInt8 = 1;
inline constexpr uint8_t kPfUint8 = 2;
inline constexpr uint8_t kPfUint32 = 6;
inline constexpr uint8_t kPfFloat32 = 7;
inline constexpr uint8_t kPfFloat64 = 8;

struct SelfBox {
  bool enabled{false};
  float xmin{0.0f};
  float xmax{0.0f};
  float ymin{0.0f};
  float ymax{0.0f};
  float zmin{0.0f};
  float zmax{0.0f};
};

struct Mid360FilterConfig {
  float min_range_m{0.18f};
  float max_range_m{40.0f};
  bool filter_tag{true};
  bool remove_isolated_outliers{true};
  float outlier_voxel_m{0.12f};
  uint32_t outlier_min_neighbors{2u};
  SelfBox self_box{};
};

struct Mid360FilterStats {
  uint32_t raw{0};
  uint32_t nonfinite_or_zero{0};
  uint32_t tag_rejected{0};
  uint32_t range_rejected{0};
  uint32_t self_box_rejected{0};
  uint32_t outlier_rejected{0};
  uint32_t clean{0};
};

struct Extrinsic6D {
  double x{0.0};
  double y{0.0};
  double z{0.0};
  double roll{0.0};
  double pitch{0.0};
  double yaw{0.0};
};

struct RigidTransform {
  double r00{1.0}, r01{0.0}, r02{0.0}, tx{0.0};
  double r10{0.0}, r11{1.0}, r12{0.0}, ty{0.0};
  double r20{0.0}, r21{0.0}, r22{1.0}, tz{0.0};

  static RigidTransform from_extrinsic(const Extrinsic6D& ext) noexcept {
    const double cr = std::cos(ext.roll), sr = std::sin(ext.roll);
    const double cp = std::cos(ext.pitch), sp = std::sin(ext.pitch);
    const double cy = std::cos(ext.yaw), sy = std::sin(ext.yaw);
    RigidTransform tf;
    tf.r00 = cy * cp;
    tf.r01 = cy * sp * sr - sy * cr;
    tf.r02 = cy * sp * cr + sy * sr;
    tf.tx = ext.x;
    tf.r10 = sy * cp;
    tf.r11 = sy * sp * sr + cy * cr;
    tf.r12 = sy * sp * cr - cy * sr;
    tf.ty = ext.y;
    tf.r20 = -sp;
    tf.r21 = cp * sr;
    tf.r22 = cp * cr;
    tf.tz = ext.z;
    return tf;
  }

  inline void transform(float px, float py, float pz, double& bx, double& by, double& bz) const noexcept {
    const double dx = static_cast<double>(px);
    const double dy = static_cast<double>(py);
    const double dz = static_cast<double>(pz);
    bx = r00 * dx + r01 * dy + r02 * dz + tx;
    by = r10 * dx + r11 * dy + r12 * dz + ty;
    bz = r20 * dx + r21 * dy + r22 * dz + tz;
  }
};

inline double wrap_angle(double angle) noexcept {
  return std::atan2(std::sin(angle), std::cos(angle));
}

inline std::optional<double> quaternion_yaw(double qx, double qy, double qz, double qw) noexcept {
  const double n2 = qx * qx + qy * qy + qz * qz + qw * qw;
  if (!std::isfinite(n2) || std::abs(n2 - 1.0) > 0.05) {
    return std::nullopt;
  }
  return std::atan2(2.0 * (qw * qz + qx * qy), 1.0 - 2.0 * (qy * qy + qz * qz));
}

template <typename T>
inline T read_le(const uint8_t* ptr) noexcept {
  T val{};
  std::memcpy(&val, ptr, sizeof(T));
  return val;
}

template <typename T>
inline void write_le(uint8_t* ptr, T val) noexcept {
  std::memcpy(ptr, &val, sizeof(T));
}

inline uint64_t pack_voxel_key(int64_t vx, int64_t vy, int64_t vz) noexcept {
  constexpr int64_t kBias = 1LL << 20;
  constexpr uint64_t kMask = (1ULL << 21) - 1ULL;
  const uint64_t ux = static_cast<uint64_t>(vx + kBias) & kMask;
  const uint64_t uy = static_cast<uint64_t>(vy + kBias) & kMask;
  const uint64_t uz = static_cast<uint64_t>(vz + kBias) & kMask;
  // Offset by 1 so 0 strictly denotes an empty slot in the open-addressing hash table.
  return ((ux << 42) | (uy << 21) | uz) + 1ULL;
}

inline uint64_t mix64(uint64_t k) noexcept {
  k ^= k >> 33;
  k *= 0xff51afd7ed558ccdULL;
  k ^= k >> 33;
  k *= 0xc4ceb9fe1a85ec53ULL;
  k ^= k >> 33;
  return k;
}

// Reusable scratch buffers so 10 Hz dual-LiDAR callbacks perform near-zero heap allocations.
struct Mid360FilterScratch {
  std::vector<LivoxPoint> stage1;
  std::vector<int32_t> vx;
  std::vector<int32_t> vy;
  std::vector<int32_t> vz;
  std::vector<uint64_t> ht_keys;
  std::vector<uint32_t> ht_counts;
  std::vector<uint32_t> pt_slots;
};

// Filter raw official livox_ros_driver2 PointCloud2 bytes -> FAST-LIVO2-ready 26-byte PointXYZRTLT.
// Simultaneously emits sensor-frame Vec3f survivors for zero-copy downstream /scan fusion.
inline Mid360FilterStats filter_mid360_pointcloud2(
    std::span<const uint8_t> raw_data,
    uint32_t point_step,
    std::span<const FieldDesc> fields,
    bool is_bigendian,
    const Mid360FilterConfig& cfg,
    Mid360FilterScratch& scratch,
    std::vector<uint8_t>& out_pointcloud_bytes,
    std::vector<Vec3f>& out_sensor_xyz) {
  Mid360FilterStats stats{};
  out_pointcloud_bytes.clear();
  out_sensor_xyz.clear();

  if (is_bigendian || point_step < 12u || raw_data.size() < point_step) {
    return stats;
  }

  int32_t off_x = -1, off_y = -1, off_z = -1;
  int32_t off_i = -1, off_tag = -1, off_line = -1, off_ts = -1;
  uint8_t dt_i = 0, dt_ts = 0;

  for (const auto& f : fields) {
    if (f.name == "x" && f.datatype == kPfFloat32 && f.offset + 4u <= point_step) {
      off_x = static_cast<int32_t>(f.offset);
    } else if (f.name == "y" && f.datatype == kPfFloat32 && f.offset + 4u <= point_step) {
      off_y = static_cast<int32_t>(f.offset);
    } else if (f.name == "z" && f.datatype == kPfFloat32 && f.offset + 4u <= point_step) {
      off_z = static_cast<int32_t>(f.offset);
    } else if (f.name == "intensity" &&
               ((f.datatype == kPfFloat32 && f.offset + 4u <= point_step) ||
                (f.datatype == kPfUint8 && f.offset + 1u <= point_step))) {
      off_i = static_cast<int32_t>(f.offset);
      dt_i = f.datatype;
    } else if (f.name == "tag" && (f.datatype == kPfUint8 || f.datatype == kPfInt8) &&
               f.offset + 1u <= point_step) {
      off_tag = static_cast<int32_t>(f.offset);
    } else if (f.name == "line" && (f.datatype == kPfUint8 || f.datatype == kPfInt8) &&
               f.offset + 1u <= point_step) {
      off_line = static_cast<int32_t>(f.offset);
    } else if ((f.name == "timestamp" || (f.name == "offset_time" && off_ts < 0)) &&
               ((f.datatype == kPfFloat64 && f.offset + 8u <= point_step) ||
                ((f.datatype == kPfFloat32 || f.datatype == kPfUint32) && f.offset + 4u <= point_step))) {
      off_ts = static_cast<int32_t>(f.offset);
      dt_ts = f.datatype;
    }
  }

  if (off_x < 0 || off_y < 0 || off_z < 0) {
    return stats;
  }

  const uint32_t total = static_cast<uint32_t>(raw_data.size() / point_step);
  stats.raw = total;
  if (total == 0u) {
    return stats;
  }

  const float min_r2 = cfg.min_range_m * cfg.min_range_m;
  const float max_r2 = cfg.max_range_m * cfg.max_range_m;
  const bool check_tag = cfg.filter_tag && off_tag >= 0;

  scratch.stage1.clear();
  scratch.stage1.reserve(total);

  const uint8_t* base = raw_data.data();
  for (uint32_t i = 0; i < total; ++i) {
    const uint8_t* p = base + static_cast<std::size_t>(i) * point_step;
    const float x = read_le<float>(p + off_x);
    const float y = read_le<float>(p + off_y);
    const float z = read_le<float>(p + off_z);
    if (!std::isfinite(x) || !std::isfinite(y) || !std::isfinite(z) ||
        (x == 0.0f && y == 0.0f && z == 0.0f)) {
      ++stats.nonfinite_or_zero;
      continue;
    }

    const uint8_t tag = (off_tag >= 0) ? p[off_tag] : 0u;
    if (check_tag && (tag & kLivoxNoiseTagMask) != 0u) {
      ++stats.tag_rejected;
      continue;
    }

    const float r2 = x * x + y * y + z * z;
    if (r2 < min_r2 || r2 > max_r2) {
      ++stats.range_rejected;
      continue;
    }

    if (cfg.self_box.enabled &&
        x >= cfg.self_box.xmin && x <= cfg.self_box.xmax &&
        y >= cfg.self_box.ymin && y <= cfg.self_box.ymax &&
        z >= cfg.self_box.zmin && z <= cfg.self_box.zmax) {
      ++stats.self_box_rejected;
      continue;
    }

    float intensity = 0.0f;
    if (off_i >= 0) {
      intensity = (dt_i == kPfFloat32) ? read_le<float>(p + off_i) : static_cast<float>(p[off_i]);
      if (!std::isfinite(intensity)) {
        intensity = 0.0f;
      }
    }
    const uint8_t line = (off_line >= 0) ? p[off_line] : 0u;
    double ts = 0.0;
    if (off_ts >= 0) {
      if (dt_ts == kPfFloat64) {
        ts = read_le<double>(p + off_ts);
      } else if (dt_ts == kPfFloat32) {
        ts = static_cast<double>(read_le<float>(p + off_ts));
      } else {
        ts = static_cast<double>(read_le<uint32_t>(p + off_ts));
      }
      if (!std::isfinite(ts)) {
        ts = 0.0;
      }
    }

    scratch.stage1.push_back(LivoxPoint{x, y, z, intensity, tag, line, ts});
  }

  const std::size_t n1 = scratch.stage1.size();
  if (n1 == 0u) {
    return stats;
  }

  out_pointcloud_bytes.resize(n1 * kPointXYZRTLTStep);
  out_sensor_xyz.reserve(n1);
  uint8_t* dst_cursor = out_pointcloud_bytes.data();
  std::size_t written = 0u;

  auto emit_point = [&](const LivoxPoint& pt) noexcept {
    uint8_t* dst = dst_cursor + written * kPointXYZRTLTStep;
    write_le<float>(dst + 0, pt.x);
    write_le<float>(dst + 4, pt.y);
    write_le<float>(dst + 8, pt.z);
    write_le<float>(dst + 12, pt.intensity);
    dst[16] = pt.tag;
    dst[17] = pt.line;
    write_le<double>(dst + 18, pt.timestamp);
    out_sensor_xyz.push_back(Vec3f{pt.x, pt.y, pt.z});
    ++written;
  };

  if (!cfg.remove_isolated_outliers || n1 < 32u || cfg.outlier_voxel_m <= 0.0f ||
      cfg.outlier_min_neighbors <= 1u) {
    for (const auto& pt : scratch.stage1) {
      emit_point(pt);
    }
    stats.clean = static_cast<uint32_t>(written);
    return stats;
  }

  // O(N) open-addressing 3D voxel hash grid (zero per-node allocations).
  std::size_t cap = 64u;
  while (cap < n1 * 2u) {
    cap <<= 1u;
  }
  const std::size_t mask = cap - 1u;
  scratch.ht_keys.assign(cap, 0ULL);
  scratch.ht_counts.assign(cap, 0u);
  scratch.vx.resize(n1);
  scratch.vy.resize(n1);
  scratch.vz.resize(n1);
  scratch.pt_slots.resize(n1);

  const float inv_v = 1.0f / cfg.outlier_voxel_m;
  for (std::size_t i = 0; i < n1; ++i) {
    const auto& pt = scratch.stage1[i];
    const int32_t gx = static_cast<int32_t>(std::floor(pt.x * inv_v));
    const int32_t gy = static_cast<int32_t>(std::floor(pt.y * inv_v));
    const int32_t gz = static_cast<int32_t>(std::floor(pt.z * inv_v));
    scratch.vx[i] = gx;
    scratch.vy[i] = gy;
    scratch.vz[i] = gz;
    const uint64_t key = pack_voxel_key(gx, gy, gz);
    std::size_t slot = static_cast<std::size_t>(mix64(key)) & mask;
    while (true) {
      const uint64_t cur = scratch.ht_keys[slot];
      if (cur == 0ULL) {
        scratch.ht_keys[slot] = key;
        scratch.ht_counts[slot] = 1u;
        scratch.pt_slots[i] = static_cast<uint32_t>(slot);
        break;
      }
      if (cur == key) {
        ++scratch.ht_counts[slot];
        scratch.pt_slots[i] = static_cast<uint32_t>(slot);
        break;
      }
      slot = (slot + 1u) & mask;
    }
  }

  auto lookup_count = [&](int64_t gx, int64_t gy, int64_t gz) noexcept -> uint32_t {
    const uint64_t key = pack_voxel_key(gx, gy, gz);
    std::size_t slot = static_cast<std::size_t>(mix64(key)) & mask;
    while (true) {
      const uint64_t cur = scratch.ht_keys[slot];
      if (cur == 0ULL) {
        return 0u;
      }
      if (cur == key) {
        return scratch.ht_counts[slot];
      }
      slot = (slot + 1u) & mask;
    }
  };

  const uint32_t min_nb = cfg.outlier_min_neighbors;
  for (std::size_t i = 0; i < n1; ++i) {
    uint32_t total_nb = scratch.ht_counts[scratch.pt_slots[i]];
    if (total_nb < min_nb) {
      const int64_t gx = scratch.vx[i];
      const int64_t gy = scratch.vy[i];
      const int64_t gz = scratch.vz[i];
      for (int64_t dx = -1; dx <= 1 && total_nb < min_nb; ++dx) {
        for (int64_t dy = -1; dy <= 1 && total_nb < min_nb; ++dy) {
          for (int64_t dz = -1; dz <= 1 && total_nb < min_nb; ++dz) {
            if (dx == 0 && dy == 0 && dz == 0) {
              continue;
            }
            total_nb += lookup_count(gx + dx, gy + dy, gz + dz);
          }
        }
      }
    }
    if (total_nb >= min_nb) {
      emit_point(scratch.stage1[i]);
    } else {
      ++stats.outlier_rejected;
    }
  }

  out_pointcloud_bytes.resize(written * kPointXYZRTLTStep);
  stats.clean = static_cast<uint32_t>(written);
  return stats;
}

struct ScanFusionConfig {
  uint32_t num_bins{360u};
  float range_min{0.12f};
  float range_max{16.0f};
  double scan_origin_x_m{0.08};
  double min_obstacle_z_m{0.08};
  double max_obstacle_z_m{0.55};
  double rear_extrinsic_margin_m{0.05};
  double depth_extrinsic_margin_m{0.04};
  double depth_hfov_rad{86.0 * kPi / 180.0};
  double depth_cam_x_m{0.225};
  double depth_cam_y_m{0.0};
  double depth_min_m{0.20};
  double depth_max_m{2.50};
  double depth_lidar_supplement_max_m{1.80};
  bool depth_reject_flying_pixels{true};
  double depth_edge_jump_min_m{0.16};
  double depth_edge_jump_ratio{0.12};
  Extrinsic6D front_ext{0.215, 0.0, 0.200, 0.0, 0.6977, 0.0};
  Extrinsic6D rear_ext{-0.170, 0.110, 0.250, 0.0, 0.0, kPi};
};

struct DepthSectors {
  std::optional<float> left;
  std::optional<float> center;
  std::optional<float> right;
};

// Project a 16UC1/mono16 (mm) or 32FC1 (m) aligned depth frame into 360 LaserScan bins
// with 3x3 spatial median + depth-discontinuity flying-pixel rejection (SDD-071 AC-16).
// Unobserved bins remain NaN so safety gates never confuse missing RGB-D with 16 m free space.
inline DepthSectors project_depth_image_to_scan(
    std::span<const uint8_t> data,
    uint32_t width,
    uint32_t height,
    uint32_t step,
    std::string_view encoding,
    const ScanFusionConfig& cfg,
    std::vector<float>& out_ranges) {
  const float qnan = std::numeric_limits<float>::quiet_NaN();
  out_ranges.assign(cfg.num_bins, qnan);
  DepthSectors sectors{};

  if (width < 3u || height < 3u || step == 0u ||
      data.size() < static_cast<std::size_t>(height) * step) {
    return sectors;
  }

  const bool is_u16 = (encoding == "16UC1" || encoding == "16uc1" ||
                       encoding == "mono16" || encoding == "MONO16");
  const bool is_f32 = (encoding == "32FC1" || encoding == "32fc1");
  if (!is_u16 && !is_f32) {
    return sectors;
  }

  const uint32_t y0 = std::max<uint32_t>(1u, static_cast<uint32_t>(static_cast<double>(height) * 0.30));
  const uint32_t y1 = std::min(height - 1u, static_cast<uint32_t>(static_cast<double>(height) * 0.56));
  if (y1 <= y0) {
    return sectors;
  }
  const uint32_t step_y = std::max<uint32_t>(1u, (y1 - y0) / 16u);
  const uint32_t step_x = std::max<uint32_t>(1u, width / 72u);
  const double fx = (0.5 * static_cast<double>(width)) / std::tan(0.5 * cfg.depth_hfov_rad);
  const double cx = 0.5 * static_cast<double>(width - 1u);
  const double angle_min = -kPi;
  const double ang_step = (2.0 * kPi) / static_cast<double>(cfg.num_bins);

  const uint8_t* base = data.data();
  auto read_depth_m = [&](uint32_t px, uint32_t py) noexcept -> double {
    if (is_u16) {
      const std::size_t off = static_cast<std::size_t>(py) * step + static_cast<std::size_t>(px) * 2u;
      if (off + 2u <= data.size()) {
        const uint16_t mm = read_le<uint16_t>(base + off);
        if (mm > 0u) {
          const double d_m = static_cast<double>(mm) * 0.001;
          if (d_m >= cfg.depth_min_m && d_m <= cfg.depth_max_m) {
            return d_m;
          }
        }
      }
    } else {
      const std::size_t off = static_cast<std::size_t>(py) * step + static_cast<std::size_t>(px) * 4u;
      if (off + 4u <= data.size()) {
        const float d_m = read_le<float>(base + off);
        if (std::isfinite(d_m) && d_m >= cfg.depth_min_m && d_m <= cfg.depth_max_m) {
          return static_cast<double>(d_m);
        }
      }
    }
    return 0.0;
  };

  std::vector<double> col_depths;
  col_depths.reserve(24u);
  std::vector<float> left_vals, center_vals, right_vals;
  left_vals.reserve(32u);
  center_vals.reserve(32u);
  right_vals.reserve(32u);
  std::array<double, 9> patch{};

  for (uint32_t x = 1u; x + 1u < width; x += step_x) {
    col_depths.clear();
    for (uint32_t y = y0; y < y1; y += step_y) {
      const double cval = read_depth_m(x, y);
      if (cval <= 0.0) {
        continue;
      }
      if (cfg.depth_reject_flying_pixels) {
        std::size_t cnt = 0u;
        for (int dy = -1; dy <= 1; ++dy) {
          for (int dx = -1; dx <= 1; ++dx) {
            const double v = read_depth_m(
                static_cast<uint32_t>(static_cast<int>(x) + dx),
                static_cast<uint32_t>(static_cast<int>(y) + dy));
            if (v > 0.0) {
              patch[cnt++] = v;
            }
          }
        }
        // Reject sparse speckles and foreground/background stereo edge flying pixels.
        if (cnt < 5u) {
          continue;
        }
        std::sort(patch.begin(), patch.begin() + static_cast<std::ptrdiff_t>(cnt));
        const double med = patch[cnt / 2u];
        const double spread = patch[cnt - 1u] - patch[0];
        const double max_jump = std::max(cfg.depth_edge_jump_min_m, cfg.depth_edge_jump_ratio * med);
        if (spread > max_jump) {
          continue;
        }
        col_depths.push_back(med);
      } else {
        col_depths.push_back(cval);
      }
    }
    if (col_depths.size() < 3u) {
      continue;
    }
    // Robust 25th-percentile vertical consensus resists isolated edge artifacts.
    const std::size_t k = std::min(col_depths.size() - 1u, col_depths.size() / 4u);
    std::nth_element(col_depths.begin(), col_depths.begin() + static_cast<std::ptrdiff_t>(k), col_depths.end());
    const double d = col_depths[k];
    const double rel_x = static_cast<double>(x) / static_cast<double>(width);
    if (rel_x < 1.0 / 3.0) {
      left_vals.push_back(static_cast<float>(d));
    } else if (rel_x < 2.0 / 3.0) {
      center_vals.push_back(static_cast<float>(d));
    } else {
      right_vals.push_back(static_cast<float>(d));
    }

    const double cam_left = ((cx - static_cast<double>(x)) / fx) * d;
    const double bx = cfg.depth_cam_x_m + d;
    const double by = cfg.depth_cam_y_m + cam_left;
    const double lx = bx - cfg.scan_origin_x_m;
    const double ly = by;
    const float dist = static_cast<float>(std::max<double>(cfg.range_min, std::hypot(lx, ly) - cfg.depth_extrinsic_margin_m));
    if (dist >= cfg.range_max) {
      continue;
    }
    const double ang = std::atan2(ly, lx);
    const int raw_idx = static_cast<int>(std::floor((ang - angle_min) / ang_step));
    const uint32_t idx = static_cast<uint32_t>(((raw_idx % static_cast<int>(cfg.num_bins)) + static_cast<int>(cfg.num_bins)) %
                                               static_cast<int>(cfg.num_bins));
    if (std::isnan(out_ranges[idx]) || dist < out_ranges[idx]) {
      out_ranges[idx] = dist;
    }
  }

  auto p20 = [](std::vector<float>& vals) -> std::optional<float> {
    if (vals.empty()) {
      return std::nullopt;
    }
    const std::size_t k = std::min(vals.size() - 1u, static_cast<std::size_t>(vals.size() * 0.20));
    std::nth_element(vals.begin(), vals.begin() + static_cast<std::ptrdiff_t>(k), vals.end());
    return vals[k];
  };
  sectors.left = p20(left_vals);
  sectors.center = p20(center_vals);
  sectors.right = p20(right_vals);
  return sectors;
}

// Disparity-domain (1/Z) temporal EMA & persistence stabilizer for RGB-D depth scan bins.
// Resets instantaneously on robot motion or large obstacle depth changes (zero ghosting).
class DepthScanStabilizer {
 public:
  explicit DepthScanStabilizer(uint32_t num_bins = 360u)
      : ema_disp_(num_bins, 0.0f), hits_(num_bins, 0u), last_seen_(num_bins, -1e9) {}

  void reset() {
    std::fill(ema_disp_.begin(), ema_disp_.end(), 0.0f);
    std::fill(hits_.begin(), hits_.end(), static_cast<uint8_t>(0u));
    std::fill(last_seen_.begin(), last_seen_.end(), -1e9);
    frames_ = 0u;
  }

  void stabilize(std::span<const float> raw_ranges, double stamp_s, bool stationary,
                 std::vector<float>& out_ranges) {
    const std::size_t n = raw_ranges.size();
    if (n != ema_disp_.size()) {
      ema_disp_.assign(n, 0.0f);
      hits_.assign(n, 0u);
      last_seen_.assign(n, -1e9);
      frames_ = 0u;
    }
    if (!stationary) {
      reset();
      out_ranges.assign(raw_ranges.begin(), raw_ranges.end());
      return;
    }
    const float qnan = std::numeric_limits<float>::quiet_NaN();
    out_ranges.assign(n, qnan);
    ++frames_;
    const bool warmed_up = frames_ >= 3u;
    for (std::size_t i = 0; i < n; ++i) {
      const float r = raw_ranges[i];
      if (std::isfinite(r) && r > 0.12f) {
        const float disp = 1.0f / r;
        if (hits_[i] > 0u && ema_disp_[i] > 0.0f) {
          const float prev_r = 1.0f / ema_disp_[i];
          const float jump_gate = std::max(0.10f, 0.08f * prev_r);
          if (std::abs(r - prev_r) > jump_gate) {
            ema_disp_[i] = disp;
            hits_[i] = 1u;
          } else {
            ema_disp_[i] += 0.30f * (disp - ema_disp_[i]);
            if (hits_[i] < 32u) {
              ++hits_[i];
            }
          }
        } else {
          ema_disp_[i] = disp;
          hits_[i] = 1u;
        }
        last_seen_[i] = stamp_s;
        if (!warmed_up || hits_[i] >= 2u) {
          out_ranges[i] = 1.0f / ema_disp_[i];
        }
      } else if (hits_[i] >= 2u && ema_disp_[i] > 0.0f && (stamp_s - last_seen_[i]) <= 0.45) {
        // Brief persistence prevents stereo frame dropout flicker while stationary.
        out_ranges[i] = 1.0f / ema_disp_[i];
      } else {
        hits_[i] = 0u;
        ema_disp_[i] = 0.0f;
      }
    }
  }

 private:
  std::vector<float> ema_disp_;
  std::vector<uint8_t> hits_;
  std::vector<double> last_seen_;
  uint64_t frames_{0u};
};

// Multi-frame non-repetitive rosette consensus & temporal EMA stabilizer for 360-bin /scan.
// Eliminates stationary Livox Mid-360 rosette miss flipping (e.g. chair leg 0.30 m <-> wall 2.25 m)
// and single-frame stray beams, while instantly bypassing when the robot moves (zero lag/ghosting).
class RosetteScanStabilizer {
 public:
  explicit RosetteScanStabilizer(uint32_t num_bins = 360u, std::size_t max_frames = 6u)
      : num_bins_(num_bins), max_frames_(std::max<std::size_t>(2u, max_frames)),
        ema_range_(num_bins, std::numeric_limits<float>::quiet_NaN()) {}

  void reset() {
    ring_.clear();
    std::fill(ema_range_.begin(), ema_range_.end(), std::numeric_limits<float>::quiet_NaN());
  }

  void stabilize(std::span<const float> raw_ranges, double stamp_s, bool stationary,
                 float range_min, float range_max, std::vector<float>& out_ranges) {
    const std::size_t n = raw_ranges.size();
    if (n != num_bins_) {
      num_bins_ = static_cast<uint32_t>(n);
      ema_range_.assign(n, std::numeric_limits<float>::quiet_NaN());
      ring_.clear();
    }
    if (!stationary || n == 0u) {
      reset();
      out_ranges.assign(raw_ranges.begin(), raw_ranges.end());
      return;
    }

    // Prune stale frames (> 0.75 s) and push newest raw fused scan.
    while (!ring_.empty() && (stamp_s - ring_.front().stamp_s) > 0.75) {
      ring_.pop_front();
    }
    if (ring_.size() >= max_frames_) {
      ring_.pop_front();
    }
    ring_.push_back(Frame{stamp_s, std::vector<float>(raw_ranges.begin(), raw_ranges.end())});

    if (ring_.size() < 2u) {
      out_ranges.assign(raw_ranges.begin(), raw_ranges.end());
      for (std::size_t i = 0; i < n; ++i) {
        const float r = out_ranges[i];
        ema_range_[i] = (std::isfinite(r) && r >= range_min && r < range_max - 1e-3f)
                            ? r
                            : std::numeric_limits<float>::quiet_NaN();
      }
      return;
    }

    const float qnan = std::numeric_limits<float>::quiet_NaN();
    const float hit_ceil = range_max - 1e-3f;
    out_ranges.assign(n, qnan);
    std::array<float, 16> hits{};
    const std::size_t nf = ring_.size();

    for (std::size_t i = 0; i < n; ++i) {
      std::size_t hc = 0u;
      bool saw_free = false;
      for (std::size_t f = 0; f < nf; ++f) {
        const float v = ring_[f].ranges[i];
        if (!std::isfinite(v)) {
          continue;
        }
        if (v >= range_min && v < hit_ceil) {
          if (hc < hits.size()) {
            hits[hc++] = v;
          }
        } else if (v >= hit_ceil) {
          saw_free = true;
        }
      }

      if (hc == 0u) {
        ema_range_[i] = qnan;
        out_ranges[i] = saw_free ? range_max : qnan;
        continue;
      }

      std::sort(hits.begin(), hits.begin() + static_cast<std::ptrdiff_t>(hc));

      // Find the nearest spatial cluster supported by >= 2 frames.
      // Preserves slender real obstacles hit intermittently by Mid-360 rosette while rejecting 1-frame ghosts.
      float chosen = qnan;
      for (std::size_t a = 0; a < hc; ++a) {
        const float tol = std::max(0.14f, 0.04f * hits[a]);
        std::size_t b = a + 1u;
        while (b < hc && (hits[b] - hits[a]) <= tol) {
          ++b;
        }
        if (b - a >= 2u) {
          chosen = hits[a + (b - a) / 2u];
          break;
        }
      }

      if (std::isnan(chosen)) {
        if (nf >= 3u) {
          if (saw_free) {
            // Single-frame stray speck in otherwise free space -> clear to range_max.
            ema_range_[i] = qnan;
            out_ranges[i] = range_max;
            continue;
          }
          // Multiple finite returns spread across silhouette depths -> keep median finite return
          // rather than emitting NaN for an actively observed ray.
          chosen = hits[hc / 2u];
        } else {
          chosen = hits[0];
        }
      }

      if (std::isfinite(ema_range_[i])) {
        const float ema_gate = std::max(0.10f, 0.05f * ema_range_[i]);
        if (std::abs(chosen - ema_range_[i]) > ema_gate) {
          ema_range_[i] = chosen;
        } else {
          ema_range_[i] += 0.30f * (chosen - ema_range_[i]);
        }
      } else {
        ema_range_[i] = chosen;
      }
      out_ranges[i] = std::clamp(ema_range_[i], range_min, hit_ceil);
    }
  }

 private:
  struct Frame {
    double stamp_s{0.0};
    std::vector<float> ranges;
  };
  uint32_t num_bins_{360u};
  std::size_t max_frames_{6u};
  std::deque<Frame> ring_;
  std::vector<float> ema_range_;
};

// Fuse asymmetric dual Mid-360 (front +40 deg, rear 180 deg obstacle-only) + optional D435 depth
// into a 360-bin LaserScan. Strictly preserves NaN on any hemisphere without a fresh sensor!
inline bool fuse_dual_mid360_and_depth_to_scan(
    std::span<const Vec3f> front_sensor_xyz,
    bool front_fresh,
    std::span<const Vec3f> rear_sensor_xyz,
    bool rear_fresh,
    std::span<const float> depth_scan_ranges,
    bool depth_fresh,
    const ScanFusionConfig& cfg,
    std::vector<float>& out_ranges) {
  const bool has_front = front_fresh && !front_sensor_xyz.empty();
  const bool has_rear = rear_fresh && !rear_sensor_xyz.empty();
  const bool has_depth = depth_fresh && depth_scan_ranges.size() == cfg.num_bins;
  if (!has_front && !has_rear && !has_depth) {
    out_ranges.clear();
    return false;
  }

  const float qnan = std::numeric_limits<float>::quiet_NaN();
  const double angle_min = -kPi;
  const double step = (2.0 * kPi) / static_cast<double>(cfg.num_bins);
  out_ranges.resize(cfg.num_bins);

  for (uint32_t idx = 0; idx < cfg.num_bins; ++idx) {
    const double ang = angle_min + (static_cast<double>(idx) + 0.5) * step;
    const bool in_front_hemi = std::cos(ang) >= 0.0;
    const bool observed = in_front_hemi ? has_front : has_rear;
    out_ranges[idx] = observed ? cfg.range_max : qnan;
  }

  auto integrate_cloud = [&](std::span<const Vec3f> pts, const RigidTransform& tf, double margin) {
    for (const auto& pt : pts) {
      double bx = 0.0, by = 0.0, bz = 0.0;
      tf.transform(pt.x, pt.y, pt.z, bx, by, bz);
      if (bz < cfg.min_obstacle_z_m || bz > cfg.max_obstacle_z_m) {
        continue;
      }
      if (bx >= -0.26 && bx <= 0.26 && by >= -0.20 && by <= 0.20) {
        continue;
      }
      const double lx = bx - cfg.scan_origin_x_m;
      const double ly = by;
      const float dist = static_cast<float>(std::max<double>(cfg.range_min, std::hypot(lx, ly) - margin));
      if (dist >= cfg.range_max) {
        continue;
      }
      const double ang = std::atan2(ly, lx);
      const int raw_idx = static_cast<int>(std::floor((ang - angle_min) / step));
      const uint32_t idx = static_cast<uint32_t>(
          ((raw_idx % static_cast<int>(cfg.num_bins)) + static_cast<int>(cfg.num_bins)) %
          static_cast<int>(cfg.num_bins));
      if (std::isnan(out_ranges[idx]) || dist < out_ranges[idx]) {
        out_ranges[idx] = dist;
      }
    }
  };

  if (has_front) {
    integrate_cloud(front_sensor_xyz, RigidTransform::from_extrinsic(cfg.front_ext), 0.0);
  }
  if (has_rear) {
    integrate_cloud(rear_sensor_xyz, RigidTransform::from_extrinsic(cfg.rear_ext), cfg.rear_extrinsic_margin_m);
  }
  if (has_depth) {
    // When front Mid-360 is online, restrict RGB-D fusion strictly to near-field blind spots
    // (<= depth_lidar_supplement_max_m) so far stereo noise never overrides crisp LiDAR geometry.
    const float depth_cap = has_front
                                ? static_cast<float>(cfg.depth_lidar_supplement_max_m)
                                : static_cast<float>(cfg.depth_max_m);
    for (uint32_t idx = 0; idx < cfg.num_bins; ++idx) {
      const float dv = depth_scan_ranges[idx];
      if (std::isfinite(dv) && dv >= cfg.range_min && dv < cfg.range_max) {
        if (std::isnan(out_ranges[idx]) || (dv <= depth_cap && dv < out_ranges[idx])) {
          out_ranges[idx] = dv;
        }
      }
    }
  }
  return true;
}

struct Pose2D {
  double t{0.0};
  double x{0.0};
  double y{0.0};
  double yaw{0.0};
};

struct Mount2D {
  double x{0.08};
  double y{0.0};
  double yaw{0.0};
};

struct ScanInput {
  double stamp_s{0.0};
  double angle_min{-kPi};
  double angle_increment{2.0 * kPi / 360.0};
  float range_min{0.12f};
  float range_max{16.0f};
  std::span<const float> ranges;
};

// Generation-stamped Bresenham rolling occupancy grid (O(rays) with zero per-scan hash sets).
class RollingOccupancyGrid {
 public:
  RollingOccupancyGrid(int size, double resolution_m, double origin_x, double origin_y)
      : size_(size),
        res_(resolution_m),
        ox_(origin_x),
        oy_(origin_y),
        score_(static_cast<std::size_t>(size) * static_cast<std::size_t>(size), 0),
        data_(static_cast<std::size_t>(size) * static_cast<std::size_t>(size), -1),
        clear_mark_(static_cast<std::size_t>(size) * static_cast<std::size_t>(size), 0u),
        occ_mark_(static_cast<std::size_t>(size) * static_cast<std::size_t>(size), 0u) {
    touched_clear_.reserve(4096u);
    touched_occ_.reserve(512u);
  }

  int size() const noexcept { return size_; }
  double resolution() const noexcept { return res_; }
  double origin_x() const noexcept { return ox_; }
  double origin_y() const noexcept { return oy_; }
  const std::vector<int8_t>& data() const noexcept { return data_; }
  uint32_t occupied_cells() const noexcept { return occupied_cells_; }
  uint32_t free_cells() const noexcept { return free_cells_; }

  void reset(double origin_x, double origin_y) {
    ox_ = origin_x;
    oy_ = origin_y;
    std::fill(score_.begin(), score_.end(), static_cast<int8_t>(0));
    std::fill(data_.begin(), data_.end(), static_cast<int8_t>(-1));
    occupied_cells_ = 0u;
    free_cells_ = 0u;
  }

  std::pair<int, int> cell(double x, double y) const noexcept {
    return {static_cast<int>(std::floor((x - ox_) / res_)),
            static_cast<int>(std::floor((y - oy_) / res_))};
  }

  bool recenter_if_needed(double px, double py, double margin_ratio = 0.30) {
    const double span = static_cast<double>(size_) * res_;
    const double cx = ox_ + 0.5 * span;
    const double cy = oy_ + 0.5 * span;
    if (std::abs(px - cx) <= margin_ratio * span && std::abs(py - cy) <= margin_ratio * span) {
      return false;
    }
    const int dx = static_cast<int>(std::llround((px - cx) / res_));
    const int dy = static_cast<int>(std::llround((py - cy) / res_));
    if (dx == 0 && dy == 0) {
      return false;
    }
    const std::size_t total = static_cast<std::size_t>(size_) * static_cast<std::size_t>(size_);
    std::vector<int8_t> new_score(total, 0);
    std::vector<int8_t> new_data(total, -1);
    uint32_t occ = 0u;
    uint32_t fre = 0u;
    if (std::abs(dx) < size_ && std::abs(dy) < size_) {
      const int x_start = std::max(0, -dx);
      const int x_end = std::min(size_, size_ - dx);
      const int y_start = std::max(0, -dy);
      const int y_end = std::min(size_, size_ - dy);
      for (int ny = y_start; ny < y_end; ++ny) {
        const int oy = ny + dy;
        const std::size_t src_row = static_cast<std::size_t>(oy) * static_cast<std::size_t>(size_);
        const std::size_t dst_row = static_cast<std::size_t>(ny) * static_cast<std::size_t>(size_);
        for (int nx = x_start; nx < x_end; ++nx) {
          const std::size_t src_i = src_row + static_cast<std::size_t>(nx + dx);
          const std::size_t dst_i = dst_row + static_cast<std::size_t>(nx);
          new_score[dst_i] = score_[src_i];
          const int8_t d = data_[src_i];
          new_data[dst_i] = d;
          if (d == 100) {
            ++occ;
          } else if (d == 0) {
            ++fre;
          }
        }
      }
    }
    score_.swap(new_score);
    data_.swap(new_data);
    occupied_cells_ = occ;
    free_cells_ = fre;
    ox_ = std::round((ox_ + static_cast<double>(dx) * res_) * 1e6) * 1e-6;
    oy_ = std::round((oy_ + static_cast<double>(dy) * res_) * 1e6) * 1e-6;
    return true;
  }

  bool integrate(const ScanInput& scan, const Pose2D& pose, const Mount2D& mount, bool clear_infinite) {
    if (scan.ranges.empty()) {
      return false;
    }
    ++gen_;
    if (gen_ == 0u) {
      std::fill(clear_mark_.begin(), clear_mark_.end(), 0u);
      std::fill(occ_mark_.begin(), occ_mark_.end(), 0u);
      gen_ = 1u;
    }
    touched_clear_.clear();
    touched_occ_.clear();

    const double c = std::cos(pose.yaw);
    const double s = std::sin(pose.yaw);
    const double ox = pose.x + c * mount.x - s * mount.y;
    const double oy = pose.y + s * mount.x + c * mount.y;
    const auto [sx0, sy0] = cell(ox, oy);

    const std::size_t n = scan.ranges.size();
    for (std::size_t i = 0; i < n; ++i) {
      const float val = scan.ranges[i];
      const bool hit = std::isfinite(val) && val >= scan.range_min && val < scan.range_max;
      const bool inf_clear = clear_infinite &&
                             ((std::isinf(val) && val > 0.0f) || val == scan.range_max);
      if (!hit && !inf_clear) {
        continue;
      }
      const double len = hit ? static_cast<double>(val) : static_cast<double>(scan.range_max);
      const double angle = pose.yaw + mount.yaw + scan.angle_min + static_cast<double>(i) * scan.angle_increment;
      const auto [ex, ey] = cell(ox + len * std::cos(angle), oy + len * std::sin(angle));

      trace_ray(sx0, sy0, ex, ey);
      if (hit && ex >= 0 && ex < size_ && ey >= 0 && ey < size_) {
        const uint32_t idx = static_cast<uint32_t>(ey * size_ + ex);
        if (occ_mark_[idx] != gen_) {
          occ_mark_[idx] = gen_;
          touched_occ_.push_back(idx);
        }
      }
    }

    if (touched_clear_.empty() && touched_occ_.empty()) {
      return false;
    }

    auto set_cell_value = [&](uint32_t idx, int8_t new_val) noexcept {
      const int8_t prev = data_[idx];
      if (prev == new_val) {
        return;
      }
      if (prev == 100) {
        --occupied_cells_;
      } else if (prev == 0) {
        --free_cells_;
      }
      if (new_val == 100) {
        ++occupied_cells_;
      } else if (new_val == 0) {
        ++free_cells_;
      }
      data_[idx] = new_val;
    };

    for (const uint32_t idx : touched_clear_) {
      if (occ_mark_[idx] == gen_) {
        continue;
      }
      const int8_t sc = static_cast<int8_t>(std::max<int>(-4, static_cast<int>(score_[idx]) - 1));
      score_[idx] = sc;
      set_cell_value(idx, sc > 0 ? static_cast<int8_t>(100) : static_cast<int8_t>(0));
    }
    for (const uint32_t idx : touched_occ_) {
      const int8_t sc = static_cast<int8_t>(std::min<int>(4, static_cast<int>(score_[idx]) + 3));
      score_[idx] = sc;
      set_cell_value(idx, sc > 0 ? static_cast<int8_t>(100) : static_cast<int8_t>(0));
    }
    return true;
  }

 private:
  void trace_ray(int x, int y, int ex, int ey) {
    const int dx = std::abs(ex - x);
    const int dy = -std::abs(ey - y);
    const int sx = (x < ex) ? 1 : -1;
    const int sy = (y < ey) ? 1 : -1;
    int err = dx + dy;
    while (x >= 0 && x < size_ && y >= 0 && y < size_) {
      const uint32_t idx = static_cast<uint32_t>(y * size_ + x);
      if (clear_mark_[idx] != gen_) {
        clear_mark_[idx] = gen_;
        touched_clear_.push_back(idx);
      }
      if (x == ex && y == ey) {
        return;
      }
      const int doubled = 2 * err;
      if (doubled >= dy) {
        err += dy;
        x += sx;
      }
      if (doubled <= dx) {
        err += dx;
        y += sy;
      }
    }
  }

  int size_;
  double res_;
  double ox_;
  double oy_;
  std::vector<int8_t> score_;
  std::vector<int8_t> data_;
  std::vector<uint32_t> clear_mark_;
  std::vector<uint32_t> occ_mark_;
  std::vector<uint32_t> touched_clear_;
  std::vector<uint32_t> touched_occ_;
  uint32_t gen_{0u};
  uint32_t occupied_cells_{0u};
  uint32_t free_cells_{0u};
};

// Wheel + gyro odometry fuser (matching perception/node.py semantics & gap guards).
class WheelGyroFuser {
 public:
  struct OdomUpdate {
    bool accepted{false};
    bool gap_reset{false};
    bool history_gap{false};
    Pose2D fused{};
    std::string mode;
    std::string reason;
  };

  void reset(std::string reason) {
    gyros_.clear();
    poses_.clear();
    last_odom_.reset();
    mode_ = "waiting";
    reason_ = std::move(reason);
  }

  void push_gyro(double t, double wz) {
    if (!std::isfinite(t) || !std::isfinite(wz)) {
      return;
    }
    if (!gyros_.empty() && t <= gyros_.back().first) {
      return;
    }
    if (gyros_.size() >= 256u) {
      gyros_.pop_front();
    }
    gyros_.emplace_back(t, wz);
  }

  std::optional<double> gyro_turn(double begin, double end) const noexcept {
    std::optional<std::pair<double, double>> prev;
    double cursor = begin;
    double integral = 0.0;
    for (const auto& [t, rate] : gyros_) {
      if (t <= begin) {
        prev = {t, rate};
        continue;
      }
      if (t > end) {
        break;
      }
      if (!prev || (t - prev->first) > 0.1) {
        return std::nullopt;
      }
      integral += prev->second * (t - cursor);
      prev = {t, rate};
      cursor = t;
    }
    if (!prev || (end - prev->first) > 0.1) {
      return std::nullopt;
    }
    return integral + prev->second * (end - cursor);
  }

  OdomUpdate push_odom(double t, double px, double py, double wy, bool external = false,
                       bool preserve_external_frame = false) {
    OdomUpdate res{};
    if (!std::isfinite(t) || !std::isfinite(px) || !std::isfinite(py) || !std::isfinite(wy)) {
      return res;
    }
    if (last_odom_ && t <= last_odom_->t) {
      return res;
    }
    const Pose2D cur{t, px, py, wy};
    const auto old = last_odom_;
    const double dt = old ? (t - old->t) : 0.0;
    Pose2D fused = cur;
    if (external) {
      if (old && dt >= 0.5) {
        reset("external base pose sampling gap");
        res.history_gap = true;
        res.gap_reset = !preserve_external_frame;
      }
      mode_ = "external";
      reason_ = "registered external base pose";
    } else if (old && dt < 0.5 && !poses_.empty()) {
      const auto turn = gyro_turn(old->t, t);
      const Pose2D& last = poses_.back();
      mode_ = turn ? "wheel_imu" : "wheel_only";
      reason_ = turn ? "wheel displacement and gyro yaw with wheel heading correction"
                     : "wheel odometry with no aligned gyro interval";
      const double predicted = turn ? (last.yaw + *turn) : (last.yaw + wrap_angle(wy - old->yaw));
      const double fyaw = wrap_angle(predicted + (1.0 - std::exp(-dt / 1.0)) * wrap_angle(wy - predicted));
      const double wheel_mid = old->yaw + 0.5 * wrap_angle(wy - old->yaw);
      const double fused_mid = last.yaw + 0.5 * wrap_angle(fyaw - last.yaw);
      const double angle = wrap_angle(fused_mid - wheel_mid);
      const double dx = px - old->x;
      const double dy = py - old->y;
      const double ca = std::cos(angle);
      const double sa = std::sin(angle);
      fused = Pose2D{t, last.x + dx * ca - dy * sa, last.y + dx * sa + dy * ca, fyaw};
    } else {
      if (old) {
        reset("odometry sampling gap; reanchored on wheel pose");
        res.gap_reset = true;
      }
      mode_ = "wheel_only";
      reason_ = "wheel odometry with no aligned gyro interval";
      fused = cur;
    }

    last_odom_ = cur;
    if (poses_.size() >= 256u) {
      poses_.pop_front();
    }
    poses_.push_back(fused);

    res.accepted = true;
    res.fused = fused;
    res.mode = mode_;
    res.reason = reason_;
    return res;
  }

  enum class BracketStatus {
    kMatched,
    kWaitForNewerPose,
    kTooOld,
    kPoseGapExceeded,
  };

  struct BracketResult {
    BracketStatus status{BracketStatus::kWaitForNewerPose};
    Pose2D pose{};
  };

  BracketResult interpolate_pose(double t) const noexcept {
    if (poses_.empty()) {
      return {BracketStatus::kWaitForNewerPose, {}};
    }
    if (t < poses_.front().t) {
      return {BracketStatus::kTooOld, {}};
    }
    auto it = std::lower_bound(
        poses_.begin(), poses_.end(), t,
        [](const Pose2D& p, double stamp) { return p.t < stamp; });
    if (it == poses_.end()) {
      return {BracketStatus::kWaitForNewerPose, {}};
    }
    const Pose2D& b = *it;
    const Pose2D& a = (it != poses_.begin() && b.t != t) ? *std::prev(it) : b;
    if ((b.t - a.t) > 0.15) {
      return {BracketStatus::kPoseGapExceeded, {}};
    }
    const double ratio = (a.t != b.t) ? ((t - a.t) / (b.t - a.t)) : 0.0;
    const Pose2D interp{
        t,
        a.x + ratio * (b.x - a.x),
        a.y + ratio * (b.y - a.y),
        wrap_angle(a.yaw + ratio * wrap_angle(b.yaw - a.yaw)),
    };
    return {BracketStatus::kMatched, interp};
  }

  const std::string& mode() const noexcept { return mode_; }
  const std::string& reason() const noexcept { return reason_; }
  const std::optional<Pose2D>& last_odom() const noexcept { return last_odom_; }
  const std::deque<Pose2D>& poses() const noexcept { return poses_; }

 private:
  std::deque<std::pair<double, double>> gyros_;
  std::deque<Pose2D> poses_;
  std::optional<Pose2D> last_odom_;
  std::string mode_{"waiting"};
  std::string reason_{"waiting for fresh wheel odometry"};
};

// Cadence-preserving point-cloud micro-packet coalescer gate (SDD-085 / P1-4).
// Prevents both 10 Hz sparse-sweep period doubling (10 Hz -> 5 Hz) and additive
// processing-time dead-time (window_s + proc_time -> 4.98 Hz) while maintaining
// a minimum micro-packet accumulation window under heavy load.
struct CloudCoalesceGate {
  bool has_rx{false};
  double last_rx_s{0.0};
  bool has_emitted{false};
  double last_emit_s{0.0};
  double window_start_s{0.0};
  double target_wait_s{0.0};

  void reset() noexcept {
    has_rx = false;
    last_rx_s = 0.0;
    has_emitted = false;
    last_emit_s = 0.0;
    window_start_s = 0.0;
    target_wait_s = 0.0;
  }

  // Decide whether adding `msg_pts` onto `buffered_pts` at `now_s` should flush now.
  // Returns true when the current packet (or buffer + packet) should be processed immediately.
  bool should_flush(
      double now_s,
      std::size_t msg_pts,
      std::size_t buffered_pts,
      double coalesce_hz,
      std::size_t min_full_sweep_points,
      std::size_t max_coalesced_points) noexcept {
    const double inter_pkt_s = has_rx ? std::max(0.0, now_s - last_rx_s) : 0.0;
    last_rx_s = now_s;
    has_rx = true;

    if (coalesce_hz <= 0.0 || (buffered_pts == 0u && msg_pts >= min_full_sweep_points)) {
      has_emitted = true;
      last_emit_s = now_s;
      return true;
    }

    const double window_s = 1.0 / coalesce_hz;
    if (buffered_pts == 0u) {
      // Discrete sweeps arriving near target rate (~10 Hz) with fewer than min_full_sweep_points
      // must pass through instead of waiting an extra frame and halving rate to 5 Hz.
      if (has_emitted && inter_pkt_s >= 0.5 * window_s && (now_s - last_emit_s) >= 0.88 * window_s) {
        has_emitted = true;
        last_emit_s = now_s;
        return true;
      }
      window_start_s = now_s;
      if (has_emitted) {
        const double since_emit_s = std::max(0.0, now_s - last_emit_s);
        target_wait_s = std::clamp(window_s - since_emit_s, 0.35 * window_s, 0.88 * window_s);
      } else {
        target_wait_s = 0.88 * window_s;
      }
    }

    const std::size_t total_pts = buffered_pts + msg_pts;
    if ((now_s - window_start_s) >= target_wait_s || total_pts >= max_coalesced_points) {
      has_emitted = true;
      last_emit_s = now_s;
      return true;
    }
    return false;
  }
};

}  // namespace edge_perception
