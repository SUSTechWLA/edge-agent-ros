#include <chrono>
#include <cmath>
#include <iostream>
#include <limits>

#include "edge_gateway/safety_shield.hpp"

namespace {

int failures = 0;

void expect(bool cond, const char* msg) {
  if (!cond) {
    std::cerr << "FAIL: " << msg << "\n";
    ++failures;
  }
}

using namespace edge::safety;

ShieldTickInput base_input() {
  ShieldTickInput in{};
  in.desired_vx = 0.20;
  in.desired_wz = 0.15;
  in.telemetry_valid = true;
  in.telemetry_monotonic_s = 100.0;
  in.now_monotonic_s = 100.05;
  in.dt_s = 0.05;
  in.sector_front_m = 2.0;
  in.sector_rear_m = 2.0;
  in.sector_left_m = 2.0;
  in.sector_right_m = 2.0;
  in.min_perimeter_range_m = 2.0;
  return in;
}

void test_veto_and_slew_contract() {
  SafetyShieldConfig cfg{};
  cfg.radius_m = 0.22;
  cfg.estop_margin_m = 0.16;
  cfg.max_telemetry_age_s = 0.50;
  cfg.reaction_time_s = 0.35;
  cfg.max_linear_x_mps = 0.30;
  cfg.max_reverse_x_mps = 0.15;
  cfg.max_angular_z_radps = 0.60;
  cfg.max_linear_accel_mps2 = 1.20;
  cfg.max_angular_accel_radps2 = 2.00;
  cfg.command_timeout_s = 0.50;

  SafetyShieldCpp shield(cfg);

  // 1. Normal tick + slew rate limiting (0 -> 0.06 m/s on first 50 ms tick)
  auto in = base_input();
  auto d1 = shield.evaluate_tick(in);
  expect(d1.admitted && d1.veto == ShieldVeto::kOk, "normal tick admitted");
  expect(std::abs(d1.vx - 0.06) < 1e-9, "slew rate caps first tick to 1.2 * 0.05 = 0.06 m/s");
  expect(std::abs(d1.wz - 0.10) < 1e-9, "angular slew caps first tick to 2.0 * 0.05 = 0.10 rad/s");

  // 2. E-stop latch overrides all commands and resets slew
  auto estop_in = base_input();
  estop_in.estop_latched = true;
  auto d_es = shield.evaluate_tick(estop_in);
  expect(!d_es.admitted && d_es.veto == ShieldVeto::kEstop && d_es.vx == 0.0, "estop vetoes motion");

  // 3. Stale telemetry veto
  auto stale_in = base_input();
  stale_in.now_monotonic_s = 100.80;
  auto d_st = shield.evaluate_tick(stale_in);
  expect(!d_st.admitted && d_st.veto == ShieldVeto::kStaleTelemetry, "stale telemetry vetoed");

  // 4. Non-finite & sanity envelope veto
  auto nan_in = base_input();
  nan_in.desired_vx = std::numeric_limits<double>::quiet_NaN();
  expect(shield.evaluate_tick(nan_in).veto == ShieldVeto::kUnreasonableCommand, "NaN vetoed");
  auto huge_in = base_input();
  huge_in.desired_vx = 5.0;
  expect(shield.evaluate_tick(huge_in).veto == ShieldVeto::kUnreasonableCommand, "5 m/s vetoed");

  // 5. Directional obstacle veto blocks forward into front wall, allows reverse escape when rear is clear
  auto fwd_wall = base_input();
  fwd_wall.desired_vx = 0.20;
  fwd_wall.sector_front_m = 0.30;
  fwd_wall.sector_rear_m = 2.00;
  expect(shield.evaluate_tick(fwd_wall).veto == ShieldVeto::kObstacle, "front obstacle blocks forward motion");

  auto rev_escape = fwd_wall;
  rev_escape.desired_vx = -0.10;
  rev_escape.desired_wz = 0.0;
  auto d_rev = shield.evaluate_tick(rev_escape);
  expect(d_rev.admitted && d_rev.vx < 0.0, "rear clear permits reverse escape despite front obstacle");

  // 6. Geofence tether blocks outward exit but permits inward return
  shield.reset_slew();
  auto geo_out = base_input();
  geo_out.x_m = 2.99;
  geo_out.y_m = 0.0;
  geo_out.yaw_rad = 0.0;
  geo_out.desired_vx = 0.20;
  geo_out.has_geofence = true;
  geo_out.geofence_anchor_x = 0.0;
  geo_out.geofence_anchor_y = 0.0;
  geo_out.max_spatial_radius_m = 3.0;
  expect(shield.evaluate_tick(geo_out).veto == ShieldVeto::kGeofence, "outward geofence exit vetoed");

  auto geo_in = geo_out;
  geo_in.desired_vx = -0.10;
  expect(shield.evaluate_tick(geo_in).admitted, "inward geofence return admitted");

  // 6b. Low-speed geofence edge (0.05 m/s at 2.99 m vs 3.00 m radius) must veto within reaction_time_s (SDD-095 P1-1)
  shield.reset_slew();
  auto geo_slow = geo_out;
  geo_slow.desired_vx = 0.05;
  auto d_geo_slow = shield.evaluate_tick(geo_slow);
  expect(!d_geo_slow.admitted && d_geo_slow.veto == ShieldVeto::kGeofence && d_geo_slow.vx == 0.0,
         "low-speed outward geofence edge vetoed within reaction horizon");

  // 6c. Missing front sector (NaN) with close perimeter obstacle must veto forward motion (SDD-095 P1-1)
  shield.reset_slew();
  auto nan_front = base_input();
  nan_front.desired_vx = 0.08;
  nan_front.sector_front_m = std::numeric_limits<double>::quiet_NaN();
  nan_front.min_perimeter_range_m = 0.30;
  auto d_nan_front = shield.evaluate_tick(nan_front);
  expect(!d_nan_front.admitted && d_nan_front.veto == ShieldVeto::kObstacle && d_nan_front.vx == 0.0,
         "missing front sector falls back to close perimeter obstacle veto");

  // 7. SafeHold watchdog triggers when command stream times out
  auto wd = shield.evaluate_with_watchdog(base_input(), 99.0);
  expect(!wd.admitted && wd.veto == ShieldVeto::kWatchdogSafeHold && wd.vx == 0.0,
         "expired command triggers SafeHold watchdog");
}

void test_20hz_sub_microsecond_budget() {
  SafetyShieldCpp shield{};
  auto in = base_input();
  constexpr int N = 10000;
  const auto t0 = std::chrono::steady_clock::now();
  double sink = 0.0;
  for (int i = 0; i < N; ++i) {
    auto d = shield.evaluate_tick(in);
    sink += d.vx;
  }
  const auto t1 = std::chrono::steady_clock::now();
  const double us_per_tick = std::chrono::duration<double, std::micro>(t1 - t0).count() / static_cast<double>(N);
  std::cout << "SDD-094 SafetyShieldCpp benchmark: " << us_per_tick << " us/tick (sink=" << sink << ")\n";
  expect(us_per_tick < 20.0, "SafetyShieldCpp evaluate_tick must execute well below 20 us");
}

}  // namespace

int main() {
  test_veto_and_slew_contract();
  test_20hz_sub_microsecond_budget();
  if (failures > 0) {
    std::cerr << failures << " SafetyShield test(s) failed\n";
    return 1;
  }
  std::cout << "ALL edge_gateway SafetyShieldCpp contract tests passed.\n";
  return 0;
}
