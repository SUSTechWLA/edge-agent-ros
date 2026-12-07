#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <limits>
#include <sstream>
#include <string>

#include <json-c/json.h>

namespace edge::wheeled {

struct WheeledClampConfig {
  std::string embodiment_id{"lingao.orin_nx.wheeled"};
  std::string operating_mode{"campus_autonomy"};
  double max_linear_x_mps{0.85};
  double max_reverse_x_mps{0.25};
  double max_angular_z_radps{1.80};
  double max_linear_accel_mps2{2.50};
  double max_angular_accel_radps2{4.50};
  double emergency_stop_distance_m{0.16};
};

struct SafeTwistResult {
  bool admitted{false};
  bool clamped{false};
  double linear_x_mps{0.0};
  double angular_z_radps{0.0};
  std::string reason{"ok"};
};

inline WheeledClampConfig load_wheeled_manifest(
    const std::string& path,
    const std::string& mode = "campus_autonomy") {
  WheeledClampConfig cfg{};
  cfg.operating_mode = mode;
  if (path.empty()) return cfg;
  std::ifstream ifs(path, std::ios::binary);
  if (!ifs) return cfg;
  std::ostringstream oss;
  oss << ifs.rdbuf();
  const std::string raw = oss.str();
  json_object* root = json_tokener_parse(raw.c_str());
  if (!root) return cfg;

  json_object* eid = nullptr;
  if (json_object_object_get_ex(root, "embodiment_id", &eid) && json_object_is_type(eid, json_type_string)) {
    cfg.embodiment_id = json_object_get_string(eid);
  }
  json_object* fp = nullptr;
  if (json_object_object_get_ex(root, "footprint", &fp) && json_object_is_type(fp, json_type_object)) {
    json_object* estop = nullptr;
    if (json_object_object_get_ex(fp, "emergency_stop_distance_m", &estop)) {
      cfg.emergency_stop_distance_m = json_object_get_double(estop);
    }
  }
  auto apply_limits = [&](json_object* lim) {
    if (!lim || !json_object_is_type(lim, json_type_object)) return;
    json_object* v = nullptr;
    if (json_object_object_get_ex(lim, "max_linear_x_mps", &v)) cfg.max_linear_x_mps = json_object_get_double(v);
    if (json_object_object_get_ex(lim, "max_reverse_x_mps", &v)) cfg.max_reverse_x_mps = json_object_get_double(v);
    if (json_object_object_get_ex(lim, "max_angular_z_radps", &v)) cfg.max_angular_z_radps = json_object_get_double(v);
    if (json_object_object_get_ex(lim, "max_linear_accel_mps2", &v)) cfg.max_linear_accel_mps2 = json_object_get_double(v);
    if (json_object_object_get_ex(lim, "max_angular_accel_radps2", &v)) cfg.max_angular_accel_radps2 = json_object_get_double(v);
  };
  json_object* base_lim = nullptr;
  if (json_object_object_get_ex(root, "kinematic_limits", &base_lim)) apply_limits(base_lim);
  json_object* modes = nullptr;
  if (!mode.empty() && json_object_object_get_ex(root, "operating_modes", &modes) &&
      json_object_is_type(modes, json_type_object)) {
    json_object* mobj = nullptr;
    if (json_object_object_get_ex(modes, mode.c_str(), &mobj) && json_object_is_type(mobj, json_type_object)) {
      json_object* mlim = nullptr;
      if (json_object_object_get_ex(mobj, "kinematic_limits", &mlim)) apply_limits(mlim);
    }
  }
  json_object_put(root);
  return cfg;
}

class WheeledKinematicClamp {
 public:
  explicit WheeledKinematicClamp(WheeledClampConfig cfg = {}) : cfg_(std::move(cfg)) {}

  void latch_estop(const std::string& reason) {
    estop_latched_ = true;
    estop_reason_ = reason;
    prev_vx_ = 0.0;
    prev_wz_ = 0.0;
    ++estop_events_;
  }

  void clear_estop() noexcept {
    estop_latched_ = false;
    estop_reason_.clear();
  }

  bool estop_latched() const noexcept { return estop_latched_; }

  SafeTwistResult step(double req_vx, double req_wz, double min_fwd_range_m, double dt_s) {
    ++commands_total_;
    if (estop_latched_) {
      prev_vx_ = 0.0;
      prev_wz_ = 0.0;
      return {false, false, 0.0, 0.0, "estop_latched:" + estop_reason_};
    }
    if (!std::isfinite(req_vx) || !std::isfinite(req_wz)) {
      ++rejected_total_;
      prev_vx_ = 0.0;
      prev_wz_ = 0.0;
      return {false, false, 0.0, 0.0, "non_finite_twist"};
    }
    if (req_vx > 0.02 && std::isfinite(min_fwd_range_m) && min_fwd_range_m < cfg_.emergency_stop_distance_m) {
      ++perimeter_vetoes_;
      prev_vx_ = 0.0;
      prev_wz_ = 0.0;
      return {false, false, 0.0, 0.0, "perimeter_clearance_violation"};
    }

    bool clamped = false;
    double vx = req_vx;
    if (vx > cfg_.max_linear_x_mps) { vx = cfg_.max_linear_x_mps; clamped = true; }
    else if (vx < -cfg_.max_reverse_x_mps) { vx = -cfg_.max_reverse_x_mps; clamped = true; }

    double wz = req_wz;
    if (std::abs(wz) > cfg_.max_angular_z_radps) {
      wz = std::copysign(cfg_.max_angular_z_radps, wz);
      clamped = true;
    }

    const double dt = std::clamp(dt_s, 0.005, 0.25);
    const double max_dv = cfg_.max_linear_accel_mps2 * dt;
    const double max_dw = cfg_.max_angular_accel_radps2 * dt;
    if (std::abs(vx) > 1e-4 && std::abs(vx - prev_vx_) > max_dv) {
      vx = prev_vx_ + std::copysign(max_dv, vx - prev_vx_);
      clamped = true;
    }
    if (std::abs(wz) > 1e-4 && std::abs(wz - prev_wz_) > max_dw) {
      wz = prev_wz_ + std::copysign(max_dw, wz - prev_wz_);
      clamped = true;
    }
    if (std::abs(req_vx) <= 1e-5 && std::abs(req_wz) <= 1e-5) {
      vx = 0.0;
      wz = 0.0;
    }

    prev_vx_ = vx;
    prev_wz_ = wz;
    if (clamped) ++clamped_total_;
    return {true, clamped, vx, wz, clamped ? "clamped_to_envelope" : "ok"};
  }

  std::string status_json(double min_fwd_range_m) const {
    std::ostringstream oss;
    oss << std::fixed << std::setprecision(4)
        << "{\"schema_version\":1"
        << ",\"engine\":\"cpp20_inprocess_gateway\""
        << ",\"embodiment_id\":\"" << cfg_.embodiment_id << "\""
        << ",\"operating_mode\":\"" << cfg_.operating_mode << "\""
        << ",\"safe_hold_policy\":\"ZERO_TWIST_LATCH\""
        << ",\"state\":\"" << (estop_latched_ ? "ESTOP_LATCHED" : (std::abs(prev_vx_) > 1e-3 || std::abs(prev_wz_) > 1e-3 ? "ACTIVE_CONTROL" : "SAFE_HOLD")) << "\""
        << ",\"estop_latched\":" << (estop_latched_ ? "true" : "false")
        << ",\"cmd_vx_mps\":" << prev_vx_
        << ",\"cmd_wz_radps\":" << prev_wz_
        << ",\"min_perimeter_range_m\":";
    if (std::isfinite(min_fwd_range_m)) oss << min_fwd_range_m;
    else oss << "null";
    oss << ",\"commands_total\":" << commands_total_
        << ",\"clamped_total\":" << clamped_total_
        << ",\"perimeter_vetoes\":" << perimeter_vetoes_
        << ",\"estop_events\":" << estop_events_
        << "}";
    return oss.str();
  }

 private:
  WheeledClampConfig cfg_;
  bool estop_latched_{false};
  std::string estop_reason_;
  double prev_vx_{0.0};
  double prev_wz_{0.0};
  uint64_t commands_total_{0};
  uint64_t clamped_total_{0};
  uint64_t rejected_total_{0};
  uint64_t perimeter_vetoes_{0};
  uint64_t estop_events_{0};
};

}  // namespace edge::wheeled
