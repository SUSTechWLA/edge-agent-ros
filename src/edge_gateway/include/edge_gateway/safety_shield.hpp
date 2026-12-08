#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>

namespace edge::safety {

enum class ShieldVeto : std::int32_t {
  kOk = 0,
  kEstop = 1,
  kStaleTelemetry = 2,
  kUnreasonableCommand = 3,
  kObstacle = 4,
  kGeofence = 5,
  kWatchdogSafeHold = 6,
};

inline const char* veto_code_string(ShieldVeto veto) noexcept {
  switch (veto) {
    case ShieldVeto::kOk:
      return "OK";
    case ShieldVeto::kEstop:
      return "SHIELD_VETO_ESTOP";
    case ShieldVeto::kStaleTelemetry:
      return "SHIELD_VETO_STALE_TELEMETRY";
    case ShieldVeto::kUnreasonableCommand:
      return "SHIELD_VETO_UNREASONABLE_COMMAND";
    case ShieldVeto::kObstacle:
      return "SHIELD_VETO_OBSTACLE";
    case ShieldVeto::kGeofence:
      return "SHIELD_VETO_GEOFENCE";
    case ShieldVeto::kWatchdogSafeHold:
      return "SHIELD_VETO_WATCHDOG_SAFE_HOLD";
  }
  return "SHIELD_VETO_UNKNOWN";
}

struct SafetyShieldConfig {
  double radius_m{0.22};
  double estop_margin_m{0.16};
  double max_telemetry_age_s{0.50};
  double reaction_time_s{0.35};
  double max_linear_x_mps{0.30};
  double max_reverse_x_mps{0.15};
  double max_linear_y_mps{0.0};
  double max_linear_z_mps{0.0};
  double max_angular_z_radps{0.60};
  double max_linear_accel_mps2{1.20};
  double max_angular_accel_radps2{2.00};
  double command_timeout_s{0.50};
};

struct ShieldTickInput {
  double desired_vx{0.0};
  double desired_vy{0.0};
  double desired_vz{0.0};
  double desired_wz{0.0};
  bool telemetry_valid{false};
  double telemetry_monotonic_s{0.0};
  double x_m{0.0};
  double y_m{0.0};
  double yaw_rad{0.0};
  double sector_front_m{std::numeric_limits<double>::quiet_NaN()};
  double sector_rear_m{std::numeric_limits<double>::quiet_NaN()};
  double sector_left_m{std::numeric_limits<double>::quiet_NaN()};
  double sector_right_m{std::numeric_limits<double>::quiet_NaN()};
  double min_perimeter_range_m{std::numeric_limits<double>::quiet_NaN()};
  double now_monotonic_s{0.0};
  double dt_s{0.05};
  bool estop_latched{false};
  bool has_geofence{false};
  double geofence_anchor_x{0.0};
  double geofence_anchor_y{0.0};
  double max_spatial_radius_m{0.0};
};

struct ShieldTickDecision {
  bool admitted{false};
  bool clamped{true};
  ShieldVeto veto{ShieldVeto::kEstop};
  const char* veto_code{"SHIELD_VETO_ESTOP"};
  const char* reason{"estop_latched"};
  double vx{0.0};
  double vy{0.0};
  double vz{0.0};
  double wz{0.0};
  double stop_clearance_m{0.38};
};

/**
 * Deterministic 20 Hz hardware safety shield (SDD-070 / SDD-094).
 *
 * Header-only ISO C++20 with zero ROS dependencies so both the in-process
 * `edge_gateway` 20 Hz loop and the Python `ctypes` bridge (`libedge_safety_shield.so`)
 * share identical safety envelope math without GIL/GC jitter.
 */
class SafetyShieldCpp {
 public:
  explicit SafetyShieldCpp(const SafetyShieldConfig& cfg = {}) noexcept : cfg_(cfg) {}

  void reset_slew() noexcept {
    prev_vx_ = 0.0;
    prev_vy_ = 0.0;
    prev_vz_ = 0.0;
    prev_wz_ = 0.0;
  }

  const SafetyShieldConfig& config() const noexcept { return cfg_; }

  ShieldTickDecision evaluate_tick(const ShieldTickInput& in) noexcept {
    const double base_stop = cfg_.radius_m + cfg_.estop_margin_m;

    auto veto = [&](ShieldVeto code, const char* reason, double stop_m) noexcept {
      reset_slew();
      ShieldTickDecision d{};
      d.admitted = false;
      d.clamped = true;
      d.veto = code;
      d.veto_code = veto_code_string(code);
      d.reason = reason;
      d.stop_clearance_m = stop_m;
      return d;
    };

    if (in.estop_latched) {
      return veto(ShieldVeto::kEstop, "estop_latched", base_stop);
    }

    if (!in.telemetry_valid ||
        !std::isfinite(in.now_monotonic_s) ||
        !std::isfinite(in.telemetry_monotonic_s) ||
        (in.now_monotonic_s - in.telemetry_monotonic_s) > cfg_.max_telemetry_age_s) {
      return veto(ShieldVeto::kStaleTelemetry, "stale_telemetry", base_stop);
    }

    if (!std::isfinite(in.desired_vx) ||
        !std::isfinite(in.desired_vy) ||
        !std::isfinite(in.desired_vz) ||
        !std::isfinite(in.desired_wz)) {
      return veto(ShieldVeto::kUnreasonableCommand, "nonfinite_command", base_stop);
    }

    const double max_fwd = std::max(0.0, cfg_.max_linear_x_mps);
    const double max_rev = std::max(0.0, cfg_.max_reverse_x_mps);
    const double max_vy = std::max(0.0, cfg_.max_linear_y_mps);
    const double max_vz = std::max(0.0, cfg_.max_linear_z_mps);
    const double max_wz = std::max(0.0, cfg_.max_angular_z_radps);

    if (std::abs(in.desired_vx) > std::max(1.5, max_fwd * 5.0) ||
        std::abs(in.desired_vy) > std::max(1.2, std::max(0.25, max_vy) * 5.0) ||
        std::abs(in.desired_wz) > std::max(3.5, max_wz * 5.0)) {
      return veto(ShieldVeto::kUnreasonableCommand, "command_exceeds_sanity_envelope", base_stop);
    }

    double vx = std::clamp(in.desired_vx, -max_rev, max_fwd);
    double vy = std::clamp(in.desired_vy, -max_vy, max_vy);
    double vz = std::clamp(in.desired_vz, -max_vz, max_vz);
    double wz = std::clamp(in.desired_wz, -max_wz, max_wz);
    const bool clamped = (vx != in.desired_vx) || (vy != in.desired_vy) ||
                         (vz != in.desired_vz) || (wz != in.desired_wz);

    const double dt = std::max(0.005, std::isfinite(in.dt_s) ? in.dt_s : 0.05);
    const double lin_acc = std::max(0.0, cfg_.max_linear_accel_mps2) * dt;
    const double ang_acc = std::max(0.0, cfg_.max_angular_accel_radps2) * dt;
    vx = std::clamp(vx, prev_vx_ - lin_acc, prev_vx_ + lin_acc);
    vy = std::clamp(vy, prev_vy_ - lin_acc, prev_vy_ + lin_acc);
    vz = std::clamp(vz, prev_vz_ - lin_acc, prev_vz_ + lin_acc);
    wz = std::clamp(wz, prev_wz_ - ang_acc, prev_wz_ + ang_acc);

    const double planar_speed = std::hypot(vx, vy);
    const double stop_clearance = base_stop + planar_speed * cfg_.reaction_time_s;

    if (planar_speed > 1e-3) {
      double min_rel = std::numeric_limits<double>::infinity();
      bool has_rel = false;
      auto consider = [&](double r) noexcept {
        if (std::isfinite(r)) {
          if (!has_rel || r < min_rel) {
            min_rel = r;
            has_rel = true;
          }
        }
      };
      if (vx > 1e-3) {
        consider(in.sector_front_m);
      } else if (vx < -1e-3) {
        consider(in.sector_rear_m);
      }
      if (vy > 1e-3) {
        consider(in.sector_left_m);
      } else if (vy < -1e-3) {
        consider(in.sector_right_m);
      }
      if (!has_rel) {
        consider(in.min_perimeter_range_m);
      }
      if (has_rel && min_rel < stop_clearance) {
        return veto(ShieldVeto::kObstacle, "obstacle_within_directional_stop_envelope", stop_clearance);
      }
    }

    if (planar_speed > 1e-3 && in.has_geofence && std::isfinite(in.max_spatial_radius_m)) {
      if (std::isfinite(in.x_m) && std::isfinite(in.y_m) && std::isfinite(in.yaw_rad) &&
          std::isfinite(in.geofence_anchor_x) && std::isfinite(in.geofence_anchor_y)) {
        const double cur_dist = std::hypot(in.x_m - in.geofence_anchor_x, in.y_m - in.geofence_anchor_y);
        const double cy = std::cos(in.yaw_rad);
        const double sy = std::sin(in.yaw_rad);
        const double pred_dt = std::max(dt, std::max(0.05, cfg_.reaction_time_s));
        const double pred_x = in.x_m + (cy * vx - sy * vy) * pred_dt;
        const double pred_y = in.y_m + (sy * vx + cy * vy) * pred_dt;
        const double pred_dist = std::hypot(pred_x - in.geofence_anchor_x, pred_y - in.geofence_anchor_y);
        if (pred_dist > in.max_spatial_radius_m && pred_dist > cur_dist) {
          return veto(ShieldVeto::kGeofence, "exceeded_takeover_geofence_radius", stop_clearance);
        }
      }
    }

    prev_vx_ = vx;
    prev_vy_ = vy;
    prev_vz_ = vz;
    prev_wz_ = wz;

    ShieldTickDecision ok{};
    ok.admitted = true;
    ok.clamped = clamped;
    ok.veto = ShieldVeto::kOk;
    ok.veto_code = "OK";
    ok.reason = "ok";
    ok.vx = vx;
    ok.vy = vy;
    ok.vz = vz;
    ok.wz = wz;
    ok.stop_clearance_m = stop_clearance;
    return ok;
  }

  /**
   * 20 Hz SafeHold watchdog wrapper: settles to zero velocity automatically if upstream
   * command stream expires while waiting on slow cloud/VLA reasoning.
   */
  ShieldTickDecision evaluate_with_watchdog(
      const ShieldTickInput& in,
      double last_command_monotonic_s) noexcept {
    if (!std::isfinite(last_command_monotonic_s) ||
        !std::isfinite(in.now_monotonic_s) ||
        (in.now_monotonic_s - last_command_monotonic_s) > cfg_.command_timeout_s) {
      reset_slew();
      ShieldTickDecision hold{};
      hold.admitted = false;
      hold.clamped = true;
      hold.veto = ShieldVeto::kWatchdogSafeHold;
      hold.veto_code = veto_code_string(ShieldVeto::kWatchdogSafeHold);
      hold.reason = "command_watchdog_safe_hold";
      hold.stop_clearance_m = cfg_.radius_m + cfg_.estop_margin_m;
      return hold;
    }
    return evaluate_tick(in);
  }

 private:
  SafetyShieldConfig cfg_{};
  double prev_vx_{0.0};
  double prev_vy_{0.0};
  double prev_vz_{0.0};
  double prev_wz_{0.0};
};

}  // namespace edge::safety
