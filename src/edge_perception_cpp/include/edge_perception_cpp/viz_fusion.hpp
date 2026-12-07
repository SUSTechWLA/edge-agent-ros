#pragma once

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <numeric>
#include <optional>
#include <span>
#include <sstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

#include "perception_core.hpp"

namespace edge_perception {

struct CameraIntrinsicsCpp {
  bool valid{false};
  int width{0};
  int height{0};
  double fx{0.0};
  double fy{0.0};
  double cx{0.0};
  double cy{0.0};
  std::array<double, 5> d{0.0, 0.0, 0.0, 0.0, 0.0};
  std::size_t d_count{0};
  std::string source{"camera_info"};
};

struct ActiveCalibrationCpp {
  bool valid{false};
  bool verified{false};
  std::string revision;
  std::string published_at_utc;
  double published_at_unix{0.0};
  int history_count{1};
  std::string front_child_frame{"front_mid360"};
  bool has_front_extrinsic{false};
  std::array<double, 12> front_cam_from_lidar{
      1.0, 0.0, 0.0, 0.0,
      0.0, 1.0, 0.0, 0.0,
      0.0, 0.0, 1.0, 0.0};
  CameraIntrinsicsCpp camera_intrinsics{};
};

struct TaggedPoint3f {
  float x{0.0f};
  float y{0.0f};
  float z{0.0f};
  uint8_t src{0u};
};

struct CalibratedRgbCloudCpp {
  bool valid{false};
  uint32_t count{0u};
  bool depth_gated{false};
  std::string intrinsics_source;
  std::string xyz_mm_b64;
  std::string rgb8_b64;
  std::string lidar_id_b64;
  std::string pixel_uv_b64;
};

struct RgbPreviewBmpCpp {
  bool valid{false};
  int width{0};
  int height{0};
  int source_width{0};
  int source_height{0};
  std::string bmp_base64;
};

inline std::string base64_encode(const uint8_t* data, std::size_t len) {
  static constexpr char kTable[] =
      "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  if (data == nullptr || len == 0u) {
    return {};
  }
  std::string out;
  out.reserve(((len + 2u) / 3u) * 4u);
  std::size_t i = 0u;
  while (i + 3u <= len) {
    const uint32_t n = (static_cast<uint32_t>(data[i]) << 16u) |
                       (static_cast<uint32_t>(data[i + 1u]) << 8u) |
                       static_cast<uint32_t>(data[i + 2u]);
    out.push_back(kTable[(n >> 18u) & 0x3Fu]);
    out.push_back(kTable[(n >> 12u) & 0x3Fu]);
    out.push_back(kTable[(n >> 6u) & 0x3Fu]);
    out.push_back(kTable[n & 0x3Fu]);
    i += 3u;
  }
  if (i < len) {
    const uint32_t b0 = data[i];
    const uint32_t b1 = (i + 1u < len) ? data[i + 1u] : 0u;
    const uint32_t n = (b0 << 16u) | (b1 << 8u);
    out.push_back(kTable[(n >> 18u) & 0x3Fu]);
    out.push_back(kTable[(n >> 12u) & 0x3Fu]);
    out.push_back((i + 1u < len) ? kTable[(n >> 6u) & 0x3Fu] : '=');
    out.push_back('=');
  }
  return out;
}

inline std::string base64_encode(const std::vector<uint8_t>& buf) {
  return base64_encode(buf.data(), buf.size());
}

namespace detail {

inline void append_le16(std::vector<uint8_t>& buf, int16_t v) {
  const uint16_t u = static_cast<uint16_t>(v);
  buf.push_back(static_cast<uint8_t>(u & 0xFFu));
  buf.push_back(static_cast<uint8_t>((u >> 8u) & 0xFFu));
}

inline void append_le16u(std::vector<uint8_t>& buf, uint16_t u) {
  buf.push_back(static_cast<uint8_t>(u & 0xFFu));
  buf.push_back(static_cast<uint8_t>((u >> 8u) & 0xFFu));
}

inline void append_le32u(std::vector<uint8_t>& buf, uint32_t u) {
  buf.push_back(static_cast<uint8_t>(u & 0xFFu));
  buf.push_back(static_cast<uint8_t>((u >> 8u) & 0xFFu));
  buf.push_back(static_cast<uint8_t>((u >> 16u) & 0xFFu));
  buf.push_back(static_cast<uint8_t>((u >> 24u) & 0xFFu));
}

inline void append_le32i(std::vector<uint8_t>& buf, int32_t v) {
  append_le32u(buf, static_cast<uint32_t>(v));
}

inline int16_t clamp_mm_i16(double meters) noexcept {
  const double mm = std::round(meters * 1000.0);
  if (mm < -32760.0) return -32760;
  if (mm > 32760.0) return 32760;
  return static_cast<int16_t>(mm);
}

inline std::size_t find_json_key(std::string_view text, std::string_view key, std::size_t from = 0u) {
  const std::string needle = "\"" + std::string(key) + "\"";
  std::size_t pos = from;
  while (pos < text.size()) {
    const std::size_t hit = text.find(needle, pos);
    if (hit == std::string_view::npos) return std::string_view::npos;
    std::size_t cur = hit + needle.size();
    while (cur < text.size() && std::isspace(static_cast<unsigned char>(text[cur]))) ++cur;
    if (cur < text.size() && text[cur] == ':') {
      ++cur;
      while (cur < text.size() && std::isspace(static_cast<unsigned char>(text[cur]))) ++cur;
      return cur;
    }
    pos = hit + needle.size();
  }
  return std::string_view::npos;
}

inline std::optional<std::string> parse_json_string_at(std::string_view text, std::size_t pos) {
  if (pos >= text.size() || text[pos] != '"') return std::nullopt;
  ++pos;
  std::string out;
  while (pos < text.size()) {
    const char ch = text[pos++];
    if (ch == '"') return out;
    if (ch == '\\' && pos < text.size()) {
      const char esc = text[pos++];
      if (esc == '"' || esc == '\\' || esc == '/') out.push_back(esc);
      else if (esc == 'n') out.push_back('\n');
      else if (esc == 't') out.push_back('\t');
      else out.push_back(esc);
    } else {
      out.push_back(ch);
    }
  }
  return std::nullopt;
}

inline std::optional<double> parse_json_number_at(std::string_view text, std::size_t pos) {
  if (pos >= text.size()) return std::nullopt;
  const char* start = text.data() + pos;
  char* end = nullptr;
  const double v = std::strtod(start, &end);
  if (end == start || !std::isfinite(v)) return std::nullopt;
  return v;
}

inline std::optional<std::string_view> extract_balanced_block(
    std::string_view text, std::size_t pos, char open_ch, char close_ch) {
  if (pos >= text.size() || text[pos] != open_ch) return std::nullopt;
  int depth = 0;
  bool in_str = false;
  for (std::size_t i = pos; i < text.size(); ++i) {
    const char ch = text[i];
    if (in_str) {
      if (ch == '\\' && i + 1u < text.size()) {
        ++i;
      } else if (ch == '"') {
        in_str = false;
      }
      continue;
    }
    if (ch == '"') {
      in_str = true;
    } else if (ch == open_ch) {
      ++depth;
    } else if (ch == close_ch) {
      --depth;
      if (depth == 0) {
        return text.substr(pos, i - pos + 1u);
      }
    }
  }
  return std::nullopt;
}

inline std::vector<double> parse_all_numbers(std::string_view block) {
  std::vector<double> vals;
  std::size_t i = 0u;
  while (i < block.size()) {
    const char ch = block[i];
    if (std::isdigit(static_cast<unsigned char>(ch)) || ch == '-' || ch == '+') {
      const char* start = block.data() + i;
      char* end = nullptr;
      const double v = std::strtod(start, &end);
      if (end > start && std::isfinite(v)) {
        vals.push_back(v);
        i = static_cast<std::size_t>(end - block.data());
        continue;
      }
    }
    ++i;
  }
  return vals;
}

inline uint64_t pack_voxel_key(int32_t kx, int32_t ky, int32_t kz) noexcept {
  constexpr int32_t kBias = 1 << 20;
  const uint64_t ux = static_cast<uint64_t>(static_cast<uint32_t>(kx + kBias) & 0x1FFFFFu);
  const uint64_t uy = static_cast<uint64_t>(static_cast<uint32_t>(ky + kBias) & 0x1FFFFFu);
  const uint64_t uz = static_cast<uint64_t>(static_cast<uint32_t>(kz + kBias) & 0x1FFFFFu);
  return (ux << 42u) | (uy << 21u) | uz;
}

inline bool in_forward_target_corridor(double bx, double by, double bz) noexcept {
  return bx >= 0.40 && bx <= 4.0 && std::abs(by) <= 1.05 && bz >= 0.04 && bz <= 1.45;
}

}  // namespace detail

inline ActiveCalibrationCpp parse_active_calibration_json(std::string_view text) {
  ActiveCalibrationCpp out;
  if (text.empty()) return out;

  if (const auto pos = detail::find_json_key(text, "verified"); pos != std::string_view::npos) {
    out.verified = text.substr(pos, 4u) == "true";
  }
  if (!out.verified) return out;

  if (const auto pos = detail::find_json_key(text, "calibration_revision"); pos != std::string_view::npos) {
    if (const auto rev = detail::parse_json_string_at(text, pos)) {
      out.revision = *rev;
    }
  }
  if (out.revision.empty()) return out;

  if (const auto pos = detail::find_json_key(text, "published_at_utc"); pos != std::string_view::npos) {
    if (const auto s = detail::parse_json_string_at(text, pos)) out.published_at_utc = *s;
  }
  if (const auto pos = detail::find_json_key(text, "published_at_unix"); pos != std::string_view::npos) {
    if (const auto v = detail::parse_json_number_at(text, pos)) out.published_at_unix = *v;
  }
  if (const auto pos = detail::find_json_key(text, "calibration_history_count"); pos != std::string_view::npos) {
    if (const auto v = detail::parse_json_number_at(text, pos)) out.history_count = std::max(1, static_cast<int>(*v));
  }

  if (const auto ext_pos = detail::find_json_key(text, "extrinsics"); ext_pos != std::string_view::npos) {
    if (const auto ext_blk = detail::extract_balanced_block(text, ext_pos, '{', '}')) {
      if (const auto front_pos = detail::find_json_key(*ext_blk, "front"); front_pos != std::string_view::npos) {
        if (const auto front_blk = detail::extract_balanced_block(*ext_blk, front_pos, '{', '}')) {
          if (const auto cf_pos = detail::find_json_key(*front_blk, "child_frame"); cf_pos != std::string_view::npos) {
            if (const auto cf = detail::parse_json_string_at(*front_blk, cf_pos)) {
              if (!cf->empty()) out.front_child_frame = *cf;
            }
          }
          if (const auto mat_pos = detail::find_json_key(*front_blk, "matrix_3x4"); mat_pos != std::string_view::npos) {
            if (const auto mat_blk = detail::extract_balanced_block(*front_blk, mat_pos, '[', ']')) {
              const auto nums = detail::parse_all_numbers(*mat_blk);
              if (nums.size() == 12u) {
                for (std::size_t i = 0u; i < 12u; ++i) out.front_cam_from_lidar[i] = nums[i];
                out.has_front_extrinsic = true;
              }
            }
          }
        }
      }
    }
  }

  if (const auto cam_pos = detail::find_json_key(text, "camera_intrinsics"); cam_pos != std::string_view::npos) {
    if (const auto cam_blk = detail::extract_balanced_block(text, cam_pos, '{', '}')) {
      CameraIntrinsicsCpp ci;
      if (const auto p = detail::find_json_key(*cam_blk, "fx"); p != std::string_view::npos)
        if (const auto v = detail::parse_json_number_at(*cam_blk, p)) ci.fx = *v;
      if (const auto p = detail::find_json_key(*cam_blk, "fy"); p != std::string_view::npos)
        if (const auto v = detail::parse_json_number_at(*cam_blk, p)) ci.fy = *v;
      if (const auto p = detail::find_json_key(*cam_blk, "cx"); p != std::string_view::npos)
        if (const auto v = detail::parse_json_number_at(*cam_blk, p)) ci.cx = *v;
      if (const auto p = detail::find_json_key(*cam_blk, "cy"); p != std::string_view::npos)
        if (const auto v = detail::parse_json_number_at(*cam_blk, p)) ci.cy = *v;
      if (const auto p = detail::find_json_key(*cam_blk, "width"); p != std::string_view::npos)
        if (const auto v = detail::parse_json_number_at(*cam_blk, p)) ci.width = static_cast<int>(*v);
      if (const auto p = detail::find_json_key(*cam_blk, "height"); p != std::string_view::npos)
        if (const auto v = detail::parse_json_number_at(*cam_blk, p)) ci.height = static_cast<int>(*v);
      if (const auto p = detail::find_json_key(*cam_blk, "d"); p != std::string_view::npos) {
        if (const auto d_blk = detail::extract_balanced_block(*cam_blk, p, '[', ']')) {
          const auto ds = detail::parse_all_numbers(*d_blk);
          ci.d_count = std::min<std::size_t>(5u, ds.size());
          for (std::size_t i = 0u; i < ci.d_count; ++i) ci.d[i] = ds[i];
        }
      }
      if (ci.fx > 1.0 && ci.fy > 1.0 && ci.width > 0 && ci.height > 0) {
        ci.valid = true;
        ci.source = "calibration";
        out.camera_intrinsics = ci;
      }
    }
  }

  out.valid = out.has_front_extrinsic;
  return out;
}

inline ActiveCalibrationCpp load_active_calibration_file(const std::string& path) {
  if (path.empty()) return {};
  std::ifstream ifs(path);
  if (!ifs.is_open()) return {};
  std::ostringstream ss;
  ss << ifs.rdbuf();
  return parse_active_calibration_json(ss.str());
}

class StationaryVoxelStabilizer {
 public:
  StationaryVoxelStabilizer(double voxel_m = 0.04, double ttl_s = 8.0, std::size_t max_voxels = 16000u,
                            double z_min = -0.12, double z_max = 2.10, double max_range_m = 9.0)
      : voxel_m_(std::max(0.01, voxel_m)),
        ttl_s_(std::max(0.5, ttl_s)),
        max_voxels_(max_voxels),
        z_min_(z_min),
        z_max_(z_max),
        max_r2_(max_range_m * max_range_m) {
    voxels_.reserve(std::min<std::size_t>(max_voxels, 4096u));
  }

  void reset() {
    voxels_.clear();
    pinned_keys_.clear();
    frames_ = 0u;
  }

  void merge(std::span<const Vec3f> pts, double now_s) {
    const double inv = 1.0 / voxel_m_;
    for (const auto& pt : pts) {
      const double x = static_cast<double>(pt.x);
      const double y = static_cast<double>(pt.y);
      const double z = static_cast<double>(pt.z);
      if (!std::isfinite(x) || !std::isfinite(y) || !std::isfinite(z)) continue;
      if (z < z_min_ || z > z_max_ || (x * x + y * y) > max_r2_) continue;
      const int32_t kx = static_cast<int32_t>(std::floor(x * inv));
      const int32_t ky = static_cast<int32_t>(std::floor(y * inv));
      const int32_t kz = static_cast<int32_t>(std::floor(z * inv));
      const uint64_t key = detail::pack_voxel_key(kx, ky, kz);
      auto it = voxels_.find(key);
      if (it != voxels_.end()) {
        auto& e = it->second;
        e.hits += 1.0;
        const double alpha = 1.0 / std::min(16.0, e.hits);
        e.x += alpha * (x - e.x);
        e.y += alpha * (y - e.y);
        e.z += alpha * (z - e.z);
        e.last_s = now_s;
      } else if (voxels_.size() < max_voxels_) {
        voxels_.emplace(key, VoxelEntry{kx, ky, kz, x, y, z, 1.0, now_s});
      }
    }
    ++frames_;
    if ((frames_ % 4u) == 0u && !voxels_.empty()) {
      const double cutoff = now_s - ttl_s_;
      for (auto it = voxels_.begin(); it != voxels_.end();) {
        if (it->second.last_s < cutoff) {
          pinned_keys_.erase(it->first);
          it = voxels_.erase(it);
        } else {
          ++it;
        }
      }
    }
  }

  void select(std::size_t limit, std::vector<Vec3f>& out) const {
    out.clear();
    if (voxels_.empty() || limit == 0u) return;
    const double min_hits = frames_ >= 5u ? 2.0 : 1.0;

    // Step 1: Retain already-pinned stationary voxels (sticky hysteresis eliminates
    // frame-to-frame point popping when new transient voxels cross min_hits).
    out.reserve(std::min(limit, voxels_.size()));
    for (auto it = pinned_keys_.begin(); it != pinned_keys_.end();) {
      const auto vit = voxels_.find(*it);
      if (vit == voxels_.end() || vit->second.hits < min_hits) {
        it = pinned_keys_.erase(it);
        continue;
      }
      if (out.size() < limit) {
        out.push_back(Vec3f{
            static_cast<float>(vit->second.x),
            static_cast<float>(vit->second.y),
            static_cast<float>(vit->second.z),
        });
      }
      ++it;
    }
    if (out.size() >= limit) {
      return;
    }

    // Step 2: Fill only remaining open slots with highest-tier, most-persistent voxels.
    const std::size_t need = limit - out.size();
    struct Ranked {
      uint8_t tier;
      uint8_t persist;
      uint16_t hash;
      uint64_t key;
      float x, y, z;
    };
    std::vector<Ranked> ranked;
    ranked.reserve(voxels_.size());
    for (const auto& [key, e] : voxels_) {
      if (e.hits < min_hits) continue;
      if (pinned_keys_.find(key) != pinned_keys_.end()) continue;
      const double r2 = e.x * e.x + e.y * e.y;
      uint8_t tier = 3u;
      if (detail::in_forward_target_corridor(e.x, e.y, e.z)) tier = 0u;
      else if (r2 <= 23.04 && e.z <= 1.85) tier = 1u;
      else if (e.z <= 1.95) tier = 2u;
      const uint8_t persist = (e.hits >= 6.0) ? 0u : ((e.hits >= 3.0) ? 1u : 2u);
      const uint32_t h = (static_cast<uint32_t>(e.kx) * 73856093u) ^
                         (static_cast<uint32_t>(e.ky) * 19349663u) ^
                         (static_cast<uint32_t>(e.kz) * 83492791u);
      ranked.push_back(Ranked{
          tier,
          persist,
          static_cast<uint16_t>(h & 0xFFFFu),
          key,
          static_cast<float>(e.x),
          static_cast<float>(e.y),
          static_cast<float>(e.z),
      });
    }
    auto cmp = [](const Ranked& a, const Ranked& b) {
      if (a.tier != b.tier) return a.tier < b.tier;
      if (a.persist != b.persist) return a.persist < b.persist;
      return a.hash < b.hash;
    };
    if (ranked.size() > need) {
      std::nth_element(ranked.begin(), ranked.begin() + static_cast<std::ptrdiff_t>(need), ranked.end(), cmp);
      ranked.resize(need);
    }
    std::sort(ranked.begin(), ranked.end(), cmp);
    for (const auto& r : ranked) {
      pinned_keys_.insert(r.key);
      out.push_back(Vec3f{r.x, r.y, r.z});
    }
  }

  std::size_t size() const noexcept { return voxels_.size(); }
  uint64_t frames() const noexcept { return frames_; }

 private:
  struct VoxelEntry {
    int32_t kx{0}, ky{0}, kz{0};
    double x{0.0}, y{0.0}, z{0.0};
    double hits{0.0};
    double last_s{0.0};
  };

  double voxel_m_;
  double ttl_s_;
  std::size_t max_voxels_;
  double z_min_;
  double z_max_;
  double max_r2_;
  uint64_t frames_{0u};
  std::unordered_map<uint64_t, VoxelEntry> voxels_;
  mutable std::unordered_set<uint64_t> pinned_keys_;
};

inline RgbPreviewBmpCpp encode_rgb_preview_bmp_cpp(
    std::span<const uint8_t> rgb_data,
    int width,
    int height,
    int step,
    std::string_view encoding,
    int out_w = 160,
    int out_h = 120) {
  RgbPreviewBmpCpp out;
  if (width <= 0 || height <= 0 || step <= 0 || out_w <= 0 || out_h <= 0) return out;
  if (rgb_data.size() < static_cast<std::size_t>(height) * static_cast<std::size_t>(step)) return out;

  const bool is_rgb8 = encoding == "rgb8" || encoding == "RGB8";
  const bool is_bgr8 = encoding == "bgr8" || encoding == "BGR8";
  const bool is_rgba8 = encoding == "rgba8" || encoding == "RGBA8";
  const bool is_bgra8 = encoding == "bgra8" || encoding == "BGRA8";
  if (!is_rgb8 && !is_bgr8 && !is_rgba8 && !is_bgra8) return out;
  const int bpp = (is_rgb8 || is_bgr8) ? 3 : 4;
  const bool swap_rb = is_rgb8 || is_rgba8;  // BMP stores B, G, R

  const uint32_t row_stride = static_cast<uint32_t>((out_w * 3 + 3) & ~3);
  const uint32_t pixel_size = row_stride * static_cast<uint32_t>(out_h);
  const uint32_t file_size = 54u + pixel_size;

  std::vector<uint8_t> bmp;
  bmp.reserve(file_size);
  bmp.push_back('B');
  bmp.push_back('M');
  detail::append_le32u(bmp, file_size);
  detail::append_le16u(bmp, 0u);
  detail::append_le16u(bmp, 0u);
  detail::append_le32u(bmp, 54u);
  detail::append_le32u(bmp, 40u);
  detail::append_le32i(bmp, out_w);
  detail::append_le32i(bmp, -out_h);  // top-down DIB
  detail::append_le16u(bmp, 1u);
  detail::append_le16u(bmp, 24u);
  detail::append_le32u(bmp, 0u);
  detail::append_le32u(bmp, pixel_size);
  detail::append_le32i(bmp, 2835);
  detail::append_le32i(bmp, 2835);
  detail::append_le32u(bmp, 0u);
  detail::append_le32u(bmp, 0u);

  const uint32_t pad_bytes = row_stride - static_cast<uint32_t>(out_w * 3);
  for (int gy = 0; gy < out_h; ++gy) {
    const int sy = std::min(height - 1, static_cast<int>((gy + 0.5) * height / out_h));
    const std::size_t row_off = static_cast<std::size_t>(sy) * static_cast<std::size_t>(step);
    for (int gx = 0; gx < out_w; ++gx) {
      const int sx = std::min(width - 1, static_cast<int>((gx + 0.5) * width / out_w));
      const std::size_t p = row_off + static_cast<std::size_t>(sx * bpp);
      if (swap_rb) {
        bmp.push_back(rgb_data[p + 2u]);  // B
        bmp.push_back(rgb_data[p + 1u]);  // G
        bmp.push_back(rgb_data[p]);       // R
      } else {
        bmp.push_back(rgb_data[p]);       // B
        bmp.push_back(rgb_data[p + 1u]);  // G
        bmp.push_back(rgb_data[p + 2u]);  // R
      }
    }
    for (uint32_t p = 0u; p < pad_bytes; ++p) bmp.push_back(0u);
  }

  out.valid = true;
  out.width = out_w;
  out.height = out_h;
  out.source_width = width;
  out.source_height = height;
  out.bmp_base64 = base64_encode(bmp);
  return out;
}

inline void backproject_depth_image_3d_cpp(
    std::span<const uint8_t> depth_data,
    int width,
    int height,
    int step,
    std::string_view encoding,
    const Extrinsic6D& cam_mount,
    std::size_t max_points,
    std::vector<Vec3f>& out) {
  out.clear();
  if (width <= 0 || height <= 0 || step <= 0 || max_points == 0u) return;
  if (depth_data.size() < static_cast<std::size_t>(height) * static_cast<std::size_t>(step)) return;
  const bool is_u16 = (encoding == "16UC1" || encoding == "16uc1" || encoding == "mono16");
  const bool is_f32 = (encoding == "32FC1" || encoding == "32fc1");
  if (!is_u16 && !is_f32) return;

  auto read_m = [&](int x, int y) noexcept -> double {
    const std::size_t off = static_cast<std::size_t>(y) * static_cast<std::size_t>(step) +
                            static_cast<std::size_t>(x) * (is_u16 ? 2u : 4u);
    if (is_u16) {
      if (off + 2u > depth_data.size()) return 0.0;
      uint16_t mm = 0u;
      std::memcpy(&mm, depth_data.data() + off, 2u);
      return (mm >= 150u && mm <= 6500u) ? static_cast<double>(mm) * 0.001 : 0.0;
    }
    if (off + 4u > depth_data.size()) return 0.0;
    float z = 0.0f;
    std::memcpy(&z, depth_data.data() + off, 4u);
    return (std::isfinite(z) && z >= 0.15f && z <= 6.5f) ? static_cast<double>(z) : 0.0;
  };

  constexpr int kGridW = 40;
  constexpr int kGridH = 26;
  const double half_hfov = std::tan(0.5 * 69.0 * kPi / 180.0);
  const double half_vfov = std::tan(0.5 * 42.0 * kPi / 180.0);
  std::vector<Vec3f> raw;
  raw.reserve(kGridW * kGridH);
  double patch[9];

  for (int gy = 0; gy < kGridH; ++gy) {
    const int sy = std::clamp(static_cast<int>((gy + 0.5) * height / kGridH), 1, std::max(1, height - 2));
    const double ny = (2.0 * (gy + 0.5) / kGridH) - 1.0;
    for (int gx = 0; gx < kGridW; ++gx) {
      const int sx = std::clamp(static_cast<int>((gx + 0.5) * width / kGridW), 1, std::max(1, width - 2));
      int cnt = 0;
      for (int dy = -1; dy <= 1; ++dy) {
        for (int dx = -1; dx <= 1; ++dx) {
          const double z = read_m(sx + dx, sy + dy);
          if (z > 0.0) patch[cnt++] = z;
        }
      }
      if (cnt < 5) continue;
      std::sort(patch, patch + cnt);
      const double med = patch[cnt / 2];
      const double jump = patch[cnt - 1] - patch[0];
      if (jump > std::max(0.18, 0.14 * med)) continue;
      const double nx = (2.0 * (gx + 0.5) / kGridW) - 1.0;
      const double bx = cam_mount.x + med;
      const double by = cam_mount.y - nx * med * half_hfov;
      const double bz = cam_mount.z - ny * med * half_vfov;
      if (bz < -0.05 || bz > 2.0) continue;
      raw.push_back(Vec3f{static_cast<float>(bx), static_cast<float>(by), static_cast<float>(bz)});
    }
  }

  if (raw.size() <= max_points) {
    out = std::move(raw);
    return;
  }
  const std::size_t n = raw.size();
  std::size_t stride = std::max<std::size_t>(1u, static_cast<std::size_t>(std::llround(n * 0.6180339887498949)));
  while (std::gcd(stride, n) != 1u) ++stride;
  out.reserve(max_points);
  for (std::size_t i = 0u; i < max_points; ++i) {
    out.push_back(raw[(i * stride) % n]);
  }
}

inline CalibratedRgbCloudCpp project_calibrated_lidar_to_rgb_cpp(
    std::span<const Vec3f> points_sensor_xyz,
    std::span<const uint8_t> rgb_data,
    int img_width,
    int img_height,
    int img_step,
    std::string_view img_encoding,
    const CameraIntrinsicsCpp& intrinsics,
    const std::array<double, 12>& cam_from_lidar,
    const RigidTransform& body_from_lidar,
    std::span<const uint8_t> depth_data = {},
    int depth_width = 0,
    int depth_height = 0,
    int depth_step = 0,
    std::string_view depth_encoding = {},
    uint8_t lidar_id = 0u,
    std::size_t max_points = 2400u) {
  CalibratedRgbCloudCpp out;
  if (!intrinsics.valid || img_width <= 0 || img_height <= 0 || img_step <= 0) return out;
  if (rgb_data.size() < static_cast<std::size_t>(img_height) * static_cast<std::size_t>(img_step)) return out;

  const bool is_rgb8 = img_encoding == "rgb8" || img_encoding == "RGB8";
  const bool is_bgr8 = img_encoding == "bgr8" || img_encoding == "BGR8";
  const bool is_rgba8 = img_encoding == "rgba8" || img_encoding == "RGBA8";
  const bool is_bgra8 = img_encoding == "bgra8" || img_encoding == "BGRA8";
  if (!is_rgb8 && !is_bgr8 && !is_rgba8 && !is_bgra8) return out;
  const int bpp = (is_rgb8 || is_bgr8) ? 3 : 4;
  const bool is_bgr = is_bgr8 || is_bgra8;

  const double sx = (intrinsics.width > 0) ? (static_cast<double>(img_width) / intrinsics.width) : 1.0;
  const double sy = (intrinsics.height > 0) ? (static_cast<double>(img_height) / intrinsics.height) : 1.0;
  const double fx = intrinsics.fx * sx;
  const double fy = intrinsics.fy * sy;
  const double cx = intrinsics.cx * sx;
  const double cy = intrinsics.cy * sy;

  const bool depth_u16 = (depth_encoding == "16UC1" || depth_encoding == "16uc1" || depth_encoding == "mono16");
  const bool depth_f32 = (depth_encoding == "32FC1" || depth_encoding == "32fc1");
  const bool use_depth = !depth_data.empty() && depth_width == img_width && depth_height == img_height &&
                         depth_step > 0 && (depth_u16 || depth_f32) &&
                         depth_data.size() >= static_cast<std::size_t>(depth_height) * static_cast<std::size_t>(depth_step);

  struct MatchedPt {
    double bx, by, bz;
    uint8_t r, g, b;
    uint16_t u, v;
  };
  std::vector<MatchedPt> matched;
  matched.reserve(std::min<std::size_t>(points_sensor_xyz.size(), 4800u));

  const double k1 = intrinsics.d_count >= 1u ? intrinsics.d[0] : 0.0;
  const double k2 = intrinsics.d_count >= 2u ? intrinsics.d[1] : 0.0;
  const double p1 = intrinsics.d_count >= 3u ? intrinsics.d[2] : 0.0;
  const double p2 = intrinsics.d_count >= 4u ? intrinsics.d[3] : 0.0;
  const double k3 = intrinsics.d_count >= 5u ? intrinsics.d[4] : 0.0;
  const bool has_dist = intrinsics.d_count > 0u &&
                        (std::abs(k1) > 1e-12 || std::abs(k2) > 1e-12 || std::abs(p1) > 1e-12 ||
                         std::abs(p2) > 1e-12 || std::abs(k3) > 1e-12);

  for (const auto& pt : points_sensor_xyz) {
    const double px = static_cast<double>(pt.x);
    const double py = static_cast<double>(pt.y);
    const double pz = static_cast<double>(pt.z);
    if (!std::isfinite(px) || !std::isfinite(py) || !std::isfinite(pz)) continue;

    const double xc = cam_from_lidar[0] * px + cam_from_lidar[1] * py + cam_from_lidar[2] * pz + cam_from_lidar[3];
    const double yc = cam_from_lidar[4] * px + cam_from_lidar[5] * py + cam_from_lidar[6] * pz + cam_from_lidar[7];
    const double zc = cam_from_lidar[8] * px + cam_from_lidar[9] * py + cam_from_lidar[10] * pz + cam_from_lidar[11];
    if (zc < 0.15 || zc > 12.0) continue;

    double xn = xc / zc;
    double yn = yc / zc;
    if (has_dist) {
      const double r2 = xn * xn + yn * yn;
      const double radial = 1.0 + k1 * r2 + k2 * r2 * r2 + k3 * r2 * r2 * r2;
      const double xd = xn * radial + 2.0 * p1 * xn * yn + p2 * (r2 + 2.0 * xn * xn);
      const double yd = yn * radial + p1 * (r2 + 2.0 * yn * yn) + 2.0 * p2 * xn * yn;
      xn = xd;
      yn = yd;
    }

    const int u = static_cast<int>(std::llround(fx * xn + cx));
    const int v = static_cast<int>(std::llround(fy * yn + cy));
    if (u < 0 || u >= img_width || v < 0 || v >= img_height) continue;

    if (use_depth) {
      if (depth_u16) {
        const std::size_t off = static_cast<std::size_t>(v) * static_cast<std::size_t>(depth_step) +
                                static_cast<std::size_t>(u) * 2u;
        if (off + 2u <= depth_data.size()) {
          uint16_t mm = 0u;
          std::memcpy(&mm, depth_data.data() + off, 2u);
          if (mm > 0u) {
            const double img_z = static_cast<double>(mm) * 0.001;
            if (std::abs(zc - img_z) > 0.15 + 0.05 * img_z) continue;
          }
        }
      } else {
        const std::size_t off = static_cast<std::size_t>(v) * static_cast<std::size_t>(depth_step) +
                                static_cast<std::size_t>(u) * 4u;
        if (off + 4u <= depth_data.size()) {
          float img_z = 0.0f;
          std::memcpy(&img_z, depth_data.data() + off, 4u);
          if (std::isfinite(img_z) && img_z > 0.05f && std::abs(zc - img_z) > 0.15 + 0.05 * img_z) continue;
        }
      }
    }

    const std::size_t p_off = static_cast<std::size_t>(v) * static_cast<std::size_t>(img_step) +
                              static_cast<std::size_t>(u * bpp);
    const uint8_t r_c = is_bgr ? rgb_data[p_off + 2u] : rgb_data[p_off];
    const uint8_t g_c = rgb_data[p_off + 1u];
    const uint8_t b_c = is_bgr ? rgb_data[p_off] : rgb_data[p_off + 2u];

    double bx = 0.0, by = 0.0, bz = 0.0;
    body_from_lidar.transform(pt.x, pt.y, pt.z, bx, by, bz);
    if (std::abs(bx) > 32.76 || std::abs(by) > 32.76 || std::abs(bz) > 32.76) continue;
    matched.push_back(MatchedPt{bx, by, bz, r_c, g_c, b_c, static_cast<uint16_t>(u), static_cast<uint16_t>(v)});
  }

  if (matched.empty()) return out;

  const std::size_t n_total = matched.size();
  const std::size_t n = std::min(n_total, max_points);
  std::size_t stride = 1u;
  if (n_total > n) {
    stride = std::max<std::size_t>(1u, static_cast<std::size_t>(std::llround(n_total * 0.6180339887498949)));
    while (std::gcd(stride, n_total) != 1u) ++stride;
  }

  std::vector<uint8_t> xyz_buf;
  std::vector<uint8_t> rgb_buf;
  std::vector<uint8_t> id_buf(n, lidar_id);
  std::vector<uint8_t> uv_buf;
  xyz_buf.reserve(n * 6u);
  rgb_buf.reserve(n * 3u);
  uv_buf.reserve(n * 4u);

  for (std::size_t i = 0u; i < n; ++i) {
    const auto& m = matched[(n_total > n) ? ((i * stride) % n_total) : i];
    detail::append_le16(xyz_buf, detail::clamp_mm_i16(m.bx));
    detail::append_le16(xyz_buf, detail::clamp_mm_i16(m.by));
    detail::append_le16(xyz_buf, detail::clamp_mm_i16(m.bz));
    rgb_buf.push_back(m.r);
    rgb_buf.push_back(m.g);
    rgb_buf.push_back(m.b);
    detail::append_le16u(uv_buf, m.u);
    detail::append_le16u(uv_buf, m.v);
  }

  out.valid = true;
  out.count = static_cast<uint32_t>(n);
  out.depth_gated = use_depth;
  out.intrinsics_source = intrinsics.source;
  out.xyz_mm_b64 = base64_encode(xyz_buf);
  out.rgb8_b64 = base64_encode(rgb_buf);
  out.lidar_id_b64 = base64_encode(id_buf);
  out.pixel_uv_b64 = base64_encode(uv_buf);
  return out;
}

inline std::string encode_tagged_points_3d_i16_b64_cpp(std::span<const TaggedPoint3f> pts) {
  if (pts.empty()) return {};
  std::vector<uint8_t> buf;
  buf.reserve(pts.size() * 8u);
  for (const auto& pt : pts) {
    detail::append_le16(buf, detail::clamp_mm_i16(pt.x));
    detail::append_le16(buf, detail::clamp_mm_i16(pt.y));
    detail::append_le16(buf, detail::clamp_mm_i16(pt.z));
    detail::append_le16(buf, static_cast<int16_t>(pt.src));
  }
  return base64_encode(buf);
}

}  // namespace edge_perception
