#include <cstdint>
#include <new>

#include "edge_gateway/safety_shield.hpp"

extern "C" {

struct EdgeSafetyShieldConfig {
  double radius_m;
  double estop_margin_m;
  double max_telemetry_age_s;
  double reaction_time_s;
  double max_linear_x_mps;
  double max_reverse_x_mps;
  double max_linear_y_mps;
  double max_linear_z_mps;
  double max_angular_z_radps;
  double max_linear_accel_mps2;
  double max_angular_accel_radps2;
  double command_timeout_s;
};

struct EdgeShieldTickInput {
  double desired_vx;
  double desired_vy;
  double desired_vz;
  double desired_wz;
  int32_t telemetry_valid;
  double telemetry_monotonic_s;
  double x_m;
  double y_m;
  double yaw_rad;
  double sector_front_m;
  double sector_rear_m;
  double sector_left_m;
  double sector_right_m;
  double min_perimeter_range_m;
  double now_monotonic_s;
  double dt_s;
  int32_t estop_latched;
  int32_t has_geofence;
  double geofence_anchor_x;
  double geofence_anchor_y;
  double max_spatial_radius_m;
};

struct EdgeShieldTickOutput {
  int32_t admitted;
  int32_t clamped;
  int32_t veto_enum;
  double vx;
  double vy;
  double vz;
  double wz;
  double stop_clearance_m;
};

void* edge_safety_shield_create(const EdgeSafetyShieldConfig* cfg) noexcept {
  edge::safety::SafetyShieldConfig cpp_cfg{};
  if (cfg != nullptr) {
    cpp_cfg.radius_m = cfg->radius_m;
    cpp_cfg.estop_margin_m = cfg->estop_margin_m;
    cpp_cfg.max_telemetry_age_s = cfg->max_telemetry_age_s;
    cpp_cfg.reaction_time_s = cfg->reaction_time_s;
    cpp_cfg.max_linear_x_mps = cfg->max_linear_x_mps;
    cpp_cfg.max_reverse_x_mps = cfg->max_reverse_x_mps;
    cpp_cfg.max_linear_y_mps = cfg->max_linear_y_mps;
    cpp_cfg.max_linear_z_mps = cfg->max_linear_z_mps;
    cpp_cfg.max_angular_z_radps = cfg->max_angular_z_radps;
    cpp_cfg.max_linear_accel_mps2 = cfg->max_linear_accel_mps2;
    cpp_cfg.max_angular_accel_radps2 = cfg->max_angular_accel_radps2;
    cpp_cfg.command_timeout_s = cfg->command_timeout_s;
  }
  return new (std::nothrow) edge::safety::SafetyShieldCpp(cpp_cfg);
}

void edge_safety_shield_destroy(void* handle) noexcept {
  delete static_cast<edge::safety::SafetyShieldCpp*>(handle);
}

void edge_safety_shield_reset(void* handle) noexcept {
  if (handle != nullptr) {
    static_cast<edge::safety::SafetyShieldCpp*>(handle)->reset_slew();
  }
}

int32_t edge_safety_shield_evaluate_tick(
    void* handle,
    const EdgeShieldTickInput* in,
    EdgeShieldTickOutput* out) noexcept {
  if (handle == nullptr || in == nullptr || out == nullptr) {
    return -1;
  }
  edge::safety::ShieldTickInput cpp_in{};
  cpp_in.desired_vx = in->desired_vx;
  cpp_in.desired_vy = in->desired_vy;
  cpp_in.desired_vz = in->desired_vz;
  cpp_in.desired_wz = in->desired_wz;
  cpp_in.telemetry_valid = (in->telemetry_valid != 0);
  cpp_in.telemetry_monotonic_s = in->telemetry_monotonic_s;
  cpp_in.x_m = in->x_m;
  cpp_in.y_m = in->y_m;
  cpp_in.yaw_rad = in->yaw_rad;
  cpp_in.sector_front_m = in->sector_front_m;
  cpp_in.sector_rear_m = in->sector_rear_m;
  cpp_in.sector_left_m = in->sector_left_m;
  cpp_in.sector_right_m = in->sector_right_m;
  cpp_in.min_perimeter_range_m = in->min_perimeter_range_m;
  cpp_in.now_monotonic_s = in->now_monotonic_s;
  cpp_in.dt_s = in->dt_s;
  cpp_in.estop_latched = (in->estop_latched != 0);
  cpp_in.has_geofence = (in->has_geofence != 0);
  cpp_in.geofence_anchor_x = in->geofence_anchor_x;
  cpp_in.geofence_anchor_y = in->geofence_anchor_y;
  cpp_in.max_spatial_radius_m = in->max_spatial_radius_m;

  const auto dec = static_cast<edge::safety::SafetyShieldCpp*>(handle)->evaluate_tick(cpp_in);
  out->admitted = dec.admitted ? 1 : 0;
  out->clamped = dec.clamped ? 1 : 0;
  out->veto_enum = static_cast<int32_t>(dec.veto);
  out->vx = dec.vx;
  out->vy = dec.vy;
  out->vz = dec.vz;
  out->wz = dec.wz;
  out->stop_clearance_m = dec.stop_clearance_m;
  return 0;
}

}  // extern "C"
