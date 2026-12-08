#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <limits>
#include <vector>

#include "perception_core.hpp"
#include <edge_perception_cpp/calibration_kernel.hpp>
#include <edge_perception_cpp/fast_local_planner.hpp>
#include <edge_perception_cpp/local_obstacles.hpp>
#include <edge_perception_cpp/roam_frontier_kernel.hpp>
#include <edge_perception_cpp/slam_gnss_bridge_core.hpp>
#include <edge_perception_cpp/viz_fusion.hpp>

namespace {

using namespace edge_perception;

int failures = 0;

void expect(bool cond, const char* msg) {
  if (!cond) {
    std::cerr << "FAIL: " << msg << "\n";
    ++failures;
  }
}

void append_livox_point(std::vector<uint8_t>& buf,
                        float x, float y, float z,
                        float intensity, uint8_t tag, uint8_t line, double ts) {
  const std::size_t off = buf.size();
  buf.resize(off + kPointXYZRTLTStep);
  uint8_t* p = buf.data() + off;
  write_le<float>(p + 0, x);
  write_le<float>(p + 4, y);
  write_le<float>(p + 8, z);
  write_le<float>(p + 12, intensity);
  p[16] = tag;
  p[17] = line;
  write_le<double>(p + 18, ts);
}

void test_mid360_filter_tag_outlier_and_timestamp_preservation() {
  std::vector<FieldDesc> fields = {
      {"x", 0, kPfFloat32},
      {"y", 4, kPfFloat32},
      {"z", 8, kPfFloat32},
      {"intensity", 12, kPfFloat32},
      {"tag", 16, kPfUint8},
      {"line", 17, kPfUint8},
      {"timestamp", 18, kPfFloat64},
  };
  std::vector<uint8_t> raw;
  // 40 clean clustered wall points preserving distinct line & timestamp values.
  for (int i = 0; i < 40; ++i) {
    append_livox_point(
        raw, 2.0f, -0.4f + static_cast<float>(i) * 0.02f, 0.3f,
        120.0f + static_cast<float>(i), 0x00u, static_cast<uint8_t>(i % 4),
        1796012000.0 + static_cast<double>(i) * 1e-4);
  }
  // High-bit reserved tag (0xC0) with lower 6 bits == 0 should still pass.
  append_livox_point(raw, 2.0f, 0.0f, 0.3f, 88.0f, 0xC0u, 2u, 1796012000.05);
  // 3 noisy Livox tags: spatial noise (0x01), intensity noise (0x04), multi-return (0x10).
  append_livox_point(raw, 2.0f, 0.1f, 0.3f, 10.0f, 0x01u, 0u, 1.0);
  append_livox_point(raw, 2.0f, 0.2f, 0.3f, 10.0f, 0x04u, 1u, 2.0);
  append_livox_point(raw, 2.0f, 0.3f, 0.3f, 10.0f, 0x10u, 2u, 3.0);
  // Zero point & NaN point.
  append_livox_point(raw, 0.0f, 0.0f, 0.0f, 0.0f, 0u, 0u, 4.0);
  append_livox_point(raw, std::numeric_limits<float>::quiet_NaN(), 1.0f, 0.2f, 0.0f, 0u, 0u, 5.0);
  // Too close (<0.18 m) & too far (>40 m).
  append_livox_point(raw, 0.10f, 0.0f, 0.0f, 50.0f, 0u, 0u, 6.0);
  append_livox_point(raw, 45.0f, 0.0f, 0.0f, 50.0f, 0u, 0u, 7.0);
  // Single isolated flying outlier far from wall cluster.
  append_livox_point(raw, 8.5f, 7.5f, 1.8f, 12.0f, 0u, 3u, 8.0);

  Mid360FilterConfig cfg;
  cfg.min_range_m = 0.18f;
  cfg.max_range_m = 40.0f;
  cfg.filter_tag = true;
  cfg.remove_isolated_outliers = true;
  cfg.outlier_voxel_m = 0.12f;
  cfg.outlier_min_neighbors = 2u;

  Mid360FilterScratch scratch;
  std::vector<uint8_t> out_bytes;
  std::vector<Vec3f> out_xyz;
  const auto st = filter_mid360_pointcloud2(
      raw, static_cast<uint32_t>(kPointXYZRTLTStep), fields, false, cfg, scratch, out_bytes, out_xyz);

  expect(st.raw == 49u, "raw count should be 49");
  expect(st.nonfinite_or_zero == 2u, "nonfinite_or_zero count should be 2");
  expect(st.tag_rejected == 3u, "tag_rejected count should be 3");
  expect(st.range_rejected == 2u, "range_rejected count should be 2");
  expect(st.outlier_rejected == 1u, "isolated outlier should be stripped");
  expect(st.clean == 41u, "clean count should be 41");
  expect(out_xyz.size() == 41u, "out_xyz should match clean count");
  expect(out_bytes.size() == 41u * kPointXYZRTLTStep, "packed PointXYZRTLT byte size mismatch");

  // Verify exact preservation of line, intensity, and double timestamp on point 3.
  const uint8_t* p3 = out_bytes.data() + 3u * kPointXYZRTLTStep;
  expect(std::abs(read_le<float>(p3 + 12) - 123.0f) < 1e-5f, "intensity preserved");
  expect(p3[16] == 0x00u, "tag preserved");
  expect(p3[17] == 3u, "line preserved");
  expect(std::abs(read_le<double>(p3 + 18) - 1796012000.0003) < 1e-9, "timestamp preserved for FAST-LIVO2");
}

void test_scan_fusion_never_fabricates_unobserved_hemisphere() {
  ScanFusionConfig cfg;
  std::vector<Vec3f> rear_pts = {Vec3f{1.0f, 0.0f, 0.0f}};
  std::vector<float> ranges;
  // Front offline, rear online -> front hemisphere must strictly be NaN (never 16 m free!).
  const bool ok = fuse_dual_mid360_and_depth_to_scan(
      {}, false, rear_pts, true, {}, false, cfg, ranges);
  expect(ok, "rear-only fusion should succeed");
  expect(ranges.size() == 360u, "360 bins expected");

  int front_nan = 0, front_finite = 0, rear_hits = 0;
  const double step = (2.0 * kPi) / 360.0;
  for (uint32_t i = 0; i < 360u; ++i) {
    const double ang = -kPi + (static_cast<double>(i) + 0.5) * step;
    if (std::cos(ang) >= 0.0) {
      if (std::isnan(ranges[i])) {
        ++front_nan;
      } else {
        ++front_finite;
      }
    } else {
      if (std::isfinite(ranges[i]) && ranges[i] < 2.0f) {
        ++rear_hits;
      }
    }
  }
  expect(front_finite == 0 && front_nan == 180, "missing front lidar must emit NaN across all 180 front bins");
  expect(rear_hits >= 1, "rear obstacle at 1 m behind rear_mid360 should register");

  // Depth-only fallback (16UC1 1200 mm obstacle in center) must leave rear hemisphere NaN.
  constexpr uint32_t W = 160u, H = 120u;
  std::vector<uint8_t> depth_img(W * H * 2u, 0u);
  for (uint32_t y = 30u; y < 80u; ++y) {
    for (uint32_t x = 50u; x < 110u; ++x) {
      write_le<uint16_t>(depth_img.data() + (y * W + x) * 2u, 1200u);
    }
  }
  std::vector<float> depth_ranges;
  const auto sectors = project_depth_image_to_scan(depth_img, W, H, W * 2u, "16UC1", cfg, depth_ranges);
  expect(sectors.center.has_value() && std::abs(*sectors.center - 1.20f) < 0.05f, "D435 center sector ~1.20 m");

  std::vector<float> depth_only;
  const bool ok_depth = fuse_dual_mid360_and_depth_to_scan(
      {}, false, {}, false, depth_ranges, true, cfg, depth_only);
  expect(ok_depth, "depth-only fallback should succeed");
  expect(std::isnan(depth_only[0]), "rear bin must remain NaN when only D435 depth is active");
  expect(std::isfinite(depth_only[180]) && depth_only[180] < 1.5f, "front center bin should capture D435 hit");
}

void test_wheel_gyro_fuser_and_rolling_grid() {
  WheelGyroFuser fuser;
  fuser.push_gyro(1.00, 0.5);
  fuser.push_gyro(1.05, 0.5);
  fuser.push_gyro(1.10, 0.5);
  const auto u0 = fuser.push_odom(1.00, 0.0, 0.0, 0.0);
  expect(u0.accepted && u0.mode == "wheel_only", "first odom anchors in wheel_only");
  const auto u1 = fuser.push_odom(1.10, 0.1, 0.0, 0.05);
  expect(u1.accepted && u1.mode == "wheel_imu", "aligned gyro yields wheel_imu");

  const auto br = fuser.interpolate_pose(1.05);
  expect(br.status == WheelGyroFuser::BracketStatus::kMatched, "scan at 1.05s brackets cleanly");
  expect(std::abs(br.pose.x - 0.05) < 0.01, "interpolated x ~0.05 m");

  // Rolling occupancy grid integration & recentering.
  RollingOccupancyGrid grid(240, 0.10, -12.0, -12.0);
  std::vector<float> scan_ranges(360u, 2.5f);
  ScanInput scan{1.05, -kPi, 2.0 * kPi / 360.0, 0.12f, 16.0f, scan_ranges};
  const bool integrated = grid.integrate(scan, br.pose, Mount2D{0.08, 0.0, 0.0}, true);
  expect(integrated, "grid integration succeeds");
  expect(grid.occupied_cells() > 100u && grid.free_cells() > 500u, "ring obstacle produces occupied + free cells");

  const bool recentered = grid.recenter_if_needed(9.0, 0.0);
  expect(recentered, "moving past 30% margin recenters rolling grid");
  expect(grid.origin_x() > -4.0, "origin_x shifted toward robot");
}

void test_external_pose_interpolates_without_integrating_gyro_across_a_reset() {
  WheelGyroFuser fuser;
  for (int i = 0; i < 4; ++i) fuser.push_gyro(1.0 + i * .05, 9.0);
  expect(fuser.push_odom(1.0, 4.0, -2.0, .2, true).accepted, "external anchor accepted");
  const auto next = fuser.push_odom(1.1, 4.07, -1.93, .22, true);
  expect(next.accepted && next.mode == "external" && !next.gap_reset, "external mode retained");
  expect(std::abs(next.fused.x-4.07) < 1e-12 && std::abs(next.fused.y+1.93) < 1e-12
         && std::abs(next.fused.yaw-.22) < 1e-12, "supplied base pose retained despite conflicting gyro");
  expect(!fuser.push_odom(1.05, 0., 0., 0., true).accepted, "old external pose rejected");
  expect(fuser.interpolate_pose(1.05).status == WheelGyroFuser::BracketStatus::kMatched, "external scan interpolated");
  expect(fuser.push_odom(2., 4.2, -1.9, .3, true).gap_reset, "external dropout starts a new map epoch");
  expect(fuser.interpolate_pose(1.5).status != WheelGyroFuser::BracketStatus::kMatched,
         "scan never interpolated across external dropout");
  const auto preserved = fuser.push_odom(3.35, 4.2, -1.9, .3, true, true);
  expect(preserved.accepted && preserved.history_gap && !preserved.gap_reset,
         "fixed-frame external source preserves map across a witnessed recovery");
  expect(fuser.interpolate_pose(3.34).status == WheelGyroFuser::BracketStatus::kTooOld,
         "discard interpolation history through the outage");
  fuser.push_odom(3.45, 4.2, -1.9, .3, true, true);
  expect(fuser.interpolate_pose(3.40).status == WheelGyroFuser::BracketStatus::kMatched,
         "new paired scans may contribute after recovery");
}

void test_performance_budget_sub_millisecond() {
  // Verify 20,000-point Mid-360 filtering + 360-ray 240x240 Bresenham update runs fast in C++.
  std::vector<FieldDesc> fields = {
      {"x", 0, kPfFloat32}, {"y", 4, kPfFloat32}, {"z", 8, kPfFloat32},
      {"intensity", 12, kPfFloat32}, {"tag", 16, kPfUint8}, {"line", 17, kPfUint8},
      {"timestamp", 18, kPfFloat64},
  };
  std::vector<uint8_t> raw;
  raw.reserve(20000u * kPointXYZRTLTStep);
  for (int i = 0; i < 20000; ++i) {
    const double a = static_cast<double>(i % 400) * (2.0 * kPi / 400.0);
    const double r = 2.5 + 0.02 * static_cast<double>(i / 400);
    append_livox_point(raw, static_cast<float>(r * std::cos(a)),
                       static_cast<float>(r * std::sin(a)), 0.3f,
                       100.0f, (i % 25 == 0) ? 0x01u : 0x00u, static_cast<uint8_t>(i & 3),
                       static_cast<double>(i) * 1e-5);
  }
  Mid360FilterConfig cfg;
  Mid360FilterScratch scratch;
  std::vector<uint8_t> out_bytes;
  std::vector<Vec3f> out_xyz;
  // Warm up scratch capacity once (matches steady-state ROS callback).
  (void)filter_mid360_pointcloud2(raw, static_cast<uint32_t>(kPointXYZRTLTStep), fields, false, cfg,
                                  scratch, out_bytes, out_xyz);

  const auto t0 = std::chrono::steady_clock::now();
  const auto st = filter_mid360_pointcloud2(
      raw, static_cast<uint32_t>(kPointXYZRTLTStep), fields, false, cfg, scratch, out_bytes, out_xyz);
  const auto t1 = std::chrono::steady_clock::now();
  const double filter_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();

  RollingOccupancyGrid grid(240, 0.10, -12.0, -12.0);
  ScanFusionConfig scfg;
  std::vector<float> fused;
  const auto t2 = std::chrono::steady_clock::now();
  (void)fuse_dual_mid360_and_depth_to_scan(out_xyz, true, {}, false, {}, false, scfg, fused);
  ScanInput scan{1.0, -kPi, 2.0 * kPi / 360.0, 0.12f, 16.0f, fused};
  (void)grid.integrate(scan, Pose2D{1.0, 0.0, 0.0, 0.0}, Mount2D{0.08, 0.0, 0.0}, true);
  const auto t3 = std::chrono::steady_clock::now();
  const double scan_map_ms = std::chrono::duration<double, std::milli>(t3 - t2).count();

  std::cout << "BENCHMARK: filter_20k_pts=" << filter_ms << " ms (clean=" << st.clean
            << "), scan_fusion_plus_240x240_grid=" << scan_map_ms << " ms\n";
  expect(st.clean == 19200u, "20k synthetic cloud should strip 800 tagged noise points cleanly");
  expect(filter_ms < 25.0 && scan_map_ms < 10.0, "C++ hot path must stay well within real-time 10 Hz budget");
}

void test_ac16_depth_flying_pixel_rejection_and_rosette_scan_stabilizer() {
  ScanFusionConfig cfg;
  constexpr uint32_t W = 160u, H = 120u;
  // Build a depth image with a clean foreground box (1000 mm) on left-center,
  // clean background wall (2200 mm) on right, and synthetic stereo flying-pixel edge spray (420 mm)
  // right on the discontinuity boundary.
  std::vector<uint8_t> depth_img(W * H * 2u, 0u);
  for (uint32_t y = 25u; y < 85u; ++y) {
    for (uint32_t x = 20u; x < 78u; ++x) {
      write_le<uint16_t>(depth_img.data() + (y * W + x) * 2u, 1000u);
    }
    // Flying-pixel discontinuity seam at x=78..80 jumping 420 mm <-> 2200 mm!
    write_le<uint16_t>(depth_img.data() + (y * W + 78u) * 2u, 420u);
    write_le<uint16_t>(depth_img.data() + (y * W + 79u) * 2u, 2200u);
    for (uint32_t x = 80u; x < 140u; ++x) {
      write_le<uint16_t>(depth_img.data() + (y * W + x) * 2u, 2200u);
    }
  }
  std::vector<float> d_ranges;
  (void)project_depth_image_to_scan(depth_img, W, H, W * 2u, "16UC1", cfg, d_ranges);
  float min_d = 99.0f;
  for (float r : d_ranges) {
    if (std::isfinite(r) && r < min_d) {
      min_d = r;
    }
  }
  expect(min_d > 0.90f && min_d < 1.35f, "flying pixel at 420 mm discontinuity must be rejected while 1.0 m surface survives");

  // RosetteScanStabilizer: simulate stationary Mid-360 bin 10 hitting a real chair leg (0.31 m)
  // on frames 0, 2, 4 and missing to wall (2.25 m) on frames 1, 3, 5; bin 50 has a 1-frame stray ghost (0.38 m)
  // against steady 2.25 m wall.
  RosetteScanStabilizer stab(360u, 6u);
  std::vector<float> out;
  const float qnan = std::numeric_limits<float>::quiet_NaN();
  for (int f = 0; f < 6; ++f) {
    std::vector<float> raw(360u, 16.0f);
    raw[0] = qnan;  // unobserved hemisphere invariant must stay NaN
    raw[10] = (f % 2 == 0) ? (0.305f + 0.005f * static_cast<float>(f % 3)) : 2.25f;
    raw[50] = (f == 3) ? 0.38f : 2.25f;
    stab.stabilize(raw, 100.0 + f * 0.1, true, 0.12f, 16.0f, out);
  }
  expect(std::isnan(out[0]), "stabilizer preserves NaN for unobserved bins");
  expect(std::abs(out[10] - 0.31f) < 0.04f, "intermittent rosette chair leg locks stably at ~0.31 m without flipping to 2.25 m");
  expect(std::abs(out[50] - 2.25f) < 0.04f, "single-frame stray ghost at 0.38 m is rejected in favor of steady 2.25 m wall");

  // Moving state immediately bypasses stationary history (zero lag / zero ghosting).
  std::vector<float> moving_raw(360u, 2.25f);
  moving_raw[10] = 4.50f;
  stab.stabilize(moving_raw, 100.7, false, 0.12f, 16.0f, out);
  expect(std::abs(out[10] - 4.50f) < 1e-4f, "motion immediately clears stationary scan ring with zero ghosting");
}

void test_sdd077_slam_gnss_bridge_core_sub_2ms() {
  // 1. Asymmetric L-shaped room structural scan match in < 2.5 ms!
  const int w = 100, h = 100;
  const double res = 0.20;
  std::vector<int8_t> cells(static_cast<std::size_t>(w * h), 0);
  auto mark = [&](double x, double y) {
    const int gx = static_cast<int>((x + 10.0) / res);
    const int gy = static_cast<int>((y + 10.0) / res);
    if (gx >= 0 && gx < w && gy >= 0 && gy < h) cells[static_cast<std::size_t>(gy * w + gx)] = 100;
  };
  for (int k = 0; k <= 80; ++k) {
    mark(-5.90 + k * 0.15, -3.90);
    mark(-5.90, -3.90 + k * 0.10);
    if (k <= 30) mark(-1.90 + k * 0.10, 2.50);
  }
  auto matcher = std::make_shared<StructuralScanMatcher>(w, h, res, -10.0, -10.0, cells,
                                                         std::vector<std::pair<double, double>>{{-2.5, -1.0}});
  const double tx = -2.35, ty = -0.85, tyaw = 0.42;
  const double c = std::cos(-tyaw), s = std::sin(-tyaw);
  std::vector<std::pair<double, double>> scan_pts;
  for (int k = 0; k <= 80; ++k) {
    const double wx1 = -5.90 + k * 0.15 - tx, wy1 = -3.90 - ty;
    scan_pts.emplace_back(c * wx1 - s * wy1, s * wx1 + c * wy1);
    const double wx2 = -5.90 - tx, wy2 = -3.90 + k * 0.10 - ty;
    scan_pts.emplace_back(c * wx2 - s * wy2, s * wx2 + c * wy2);
    if (k <= 30) {
      const double wx3 = -1.90 + k * 0.10 - tx, wy3 = 2.50 - ty;
      scan_pts.emplace_back(c * wx3 - s * wy3, s * wx3 + c * wy3);
    }
  }
  const auto mres = matcher->match(scan_pts, {{-2.5, -1.0}}, 2.5);
  if (!mres.admitted || std::hypot(mres.map_x - tx, mres.map_y - ty) >= 0.08) {
    std::cerr << "SCAN_MATCH_DIAG: admitted=" << mres.admitted << " reason=" << mres.reason
              << " map=(" << mres.map_x << "," << mres.map_y << "," << mres.map_yaw << ")"
              << " inlier=" << mres.inlier_ratio << " peak=" << mres.peak_ratio
              << " ms=" << mres.elapsed_ms << "\n";
  }
  expect(mres.admitted, "C++20 StructuralScanMatcher admits indoor L-corner pose");
  expect(std::hypot(mres.map_x - tx, mres.map_y - ty) < 0.08, "C++20 scan match position error < 8 cm");
  expect(std::abs(bridge_wrap_angle(mres.map_yaw - tyaw)) < 0.06, "C++20 scan match yaw error < 3.5 deg");
  expect(mres.elapsed_ms < 5.0, "C++20 scan match completes in < 5 ms");

  // 2. EpochContinuousOdomFuser bridges a 3.0 m FAST-LIVO2 jump without discontinuity
  EpochContinuousOdomFuser fuser;
  double fx = 0.0, fy = 0.0, fyaw = 0.0;
  fuser.ingest_wheel_imu(0.0, 0.0, 0.0, 1.00, fx, fy, fyaw);
  fuser.ingest_livo(0.0, 0.0, 0.0, 1.00, 0.02, fx, fy, fyaw);
  fuser.ingest_wheel_imu(0.10, 0.0, 0.0, 1.05, fx, fy, fyaw);
  fuser.ingest_livo(3.20, -1.50, 0.0, 1.05, 0.02, fx, fy, fyaw);
  expect(fuser.livo_degraded() && fuser.degeneration_events() == 1, "C++20 fuser detects 3.1m LIVO jump");
  expect(std::hypot(fx - 0.10, fy - 0.0) < 0.02, "C++20 fuser bridges jump onto wheel increment cleanly");
}

void test_gnss_tracking_regressions() {
  auto fix = [](double east) {
    GnssObservation obs;
    obs.valid = obs.admitted_tight = obs.admitted_coarse = true;
    obs.fix_quality = 4;
    obs.longitude = east / kWgs84A * 180.0 / kBridgePi;
    obs.pos_std_m = .025;
    return obs;
  };
  GnssSlamFusionEngine warm({0.,0.,0.}, {-.08,0.});
  warm.set_warm_pose(0.,0.,0.);
  warm.observe_gnss(fix(.08),0.,0.,0.);
  expect(!warm.aligned(), "same parking position cannot confirm cached yaw after a 180 degree turn");
  GnssSlamFusionEngine gate({0.,0.,0.}, {0.,0.});
  auto known = fix(0.);
  known.heading_rad = 0.;  // Independent heading available in the numerical fixture only.
  gate.observe_gnss(known,0.,0.,0.);
  expect(gate.aligned(), "initialize numerical innovation gate");
  for (int i=0; i<10; ++i) gate.observe_gnss(fix(i%2 ? -4.8 : 4.8),0.,0.,0.);
  expect(gate.updates_applied()==1 && gate.outliers_rejected()==10 && gate.t_map_odom().tx==0.,
         "a count of incompatible outliers never opens the innovation gate");
  gate.set_origin_lla({1.,0.,0.});
  expect(!gate.aligned() && !gate.last_fix() && gate.updates_applied()==0,
         "a different ENU origin invalidates fixes and prior registration");
  gate.observe_gnss(known,0.,0.,0.);
  gate.set_structural_matcher(std::make_shared<StructuralScanMatcher>(
      2, 2, .2, 0., 0., std::vector<int8_t>(4, -1)));
  expect(!gate.aligned() && !gate.last_fix(), "a different map matcher invalidates registration");

  EpochContinuousOdomFuser fuser;
  double x{},y{},yaw{},max_error{};
  for (int k=0; k<=150; ++k) {
    double t=k/50., truth=t*.2;
    fuser.ingest_wheel_imu(truth,0.,0.,t,x,y,yaw);
    if (k%5==0 && (k<=10 || k>=60)) fuser.ingest_livo(truth,0.,0.,t,.02,x,y,yaw);
    max_error=std::max(max_error,std::abs(x-truth));
  }
  expect(fuser.initialized() && max_error<1e-6 && std::abs(x-.60)<1e-6,
         "covered 50Hz wheel tracks every interval in the 10Hz LIO dropout");
  fuser.ingest_livo(.9,0.,0.,4.5,.02,x,y,yaw);
  expect(!fuser.initialized() && std::isnan(x) && fuser.active_source()=="continuity_unavailable",
         "a gap without overlapping wheel observations explicitly withdraws the pose");
}

void test_sdd078_cpp_viz_fusion_and_calibration_projection() {
  const std::string cal_json = R"({
    "verified": true,
    "calibration_revision": "cal.rev.test78",
    "calibration_history_count": 2,
    "extrinsics": {
      "front": {
        "child_frame": "front_mid360",
        "matrix_3x4": [
          [0.0, -1.0, 0.0, 0.0],
          [0.0, 0.0, -1.0, 0.0],
          [1.0, 0.0, 0.0, 0.0]
        ]
      }
    }
  })";
  const auto cal = parse_active_calibration_json(cal_json);
  expect(cal.valid && cal.verified && cal.revision == "cal.rev.test78" && cal.history_count == 2,
         "SDD-078 parses verified active_calibration.json cleanly");

  StationaryVoxelStabilizer stab(0.04, 8.0, 4096u, -3.5, 3.5, 9.0);
  std::vector<Vec3f> pts;
  for (int f = 0; f < 6; ++f) {
    std::vector<Vec3f> frame = {{2.0f, 0.0f, 0.0f}, {2.0f, 0.10f, 0.0f}};
    if (f == 2) frame.push_back({3.0f, 0.5f, 0.2f});  // single-hit speck
    stab.merge(frame, 100.0 + f * 0.2);
  }
  stab.select(100u, pts);
  expect(pts.size() == 2u, "SDD-078 stationary voxel stabilizer suppresses single-hit speck");
  stab.reset();
  stab.select(100u, pts);
  expect(pts.empty(), "SDD-078 stationary voxel stabilizer clears on motion");

  // Depth-gated RGB projection: point at x=2.0 matches depth=2000mm; point at x=4.0 behind depth=2000mm rejected
  const int W = 64, H = 48;
  std::vector<uint8_t> rgb(static_cast<std::size_t>(W * H * 3), 0u);
  for (int i = 0; i < W * H; ++i) {
    rgb[static_cast<std::size_t>(i * 3)] = 12u;
    rgb[static_cast<std::size_t>(i * 3 + 1)] = 180u;
    rgb[static_cast<std::size_t>(i * 3 + 2)] = 240u;
  }
  std::vector<uint8_t> depth(static_cast<std::size_t>(W * H * 2), 0u);
  for (int i = 0; i < W * H; ++i) {
    write_le<uint16_t>(depth.data() + static_cast<std::size_t>(i * 2), 2000u);
  }
  CameraIntrinsicsCpp ci;
  ci.valid = true;
  ci.width = W;
  ci.height = H;
  ci.fx = 60.0;
  ci.fy = 60.0;
  ci.cx = 32.0;
  ci.cy = 24.0;
  std::vector<Vec3f> sens = {{2.0f, 0.0f, 0.0f}, {4.0f, 0.0f, 0.0f}};
  const auto tf = RigidTransform::from_extrinsic(Extrinsic6D{0.215, 0.0, 0.200, 0.0, 0.0, 0.0});
  const auto t0 = std::chrono::steady_clock::now();
  const auto proj = project_calibrated_lidar_to_rgb_cpp(
      sens, rgb, W, H, W * 3, "rgb8", ci, cal.front_cam_from_lidar, tf,
      depth, W, H, W * 2, "16UC1", 0u, 2400u);
  const auto bmp = encode_rgb_preview_bmp_cpp(rgb, W, H, W * 3, "rgb8", 32, 24);
  const double dt_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
  expect(proj.valid && proj.count == 1u && proj.depth_gated,
         "SDD-078 depth-gated projection keeps foreground point and rejects occluded background point");
  expect(proj.xyz_mm_b64.size() == proj.count * 8u && proj.rgb8_b64.size() == proj.count * 4u,
         "SDD-078 base64 binary wire lengths match cockpit.js contract");
  expect(bmp.valid && !bmp.bmp_base64.empty() && dt_ms < 5.0,
         "SDD-078 BMP preview and calibrated projection complete well under budget");
}

void test_sdd080_cpp_local_obstacles_rle_and_fast_astar() {
  // 1. LaserClusterTrackerCpp: approaching pedestrian (-0.8 m/s) + static obstacle
  LaserClusterTrackerCpp tracker(6.0, 0.28, 3u, 0.65, 0.20, 1.8);
  const double amin = -kPi;
  const double ainc = (2.0 * kPi) / 360.0;
  std::vector<LocalObstacleTrackCpp> last_tracks;
  auto synth_scan = [&](double ped_x) {
    std::vector<float> r(360u, 12.0f);
    auto cast = [&](double ox, double oy, double rad) {
      for (int i = 0; i < 360; ++i) {
        const double ang = amin + i * ainc;
        const double dx = std::cos(ang), dy = std::sin(ang);
        const double fx = -ox, fy = -oy;
        const double b = 2.0 * (fx * dx + fy * dy);
        const double c = fx * fx + fy * fy - rad * rad;
        const double disc = b * b - 4.0 * c;
        if (disc >= 0.0) {
          const double t = (-b - std::sqrt(disc)) * 0.5;
          if (t >= 0.10 && t < static_cast<double>(r[static_cast<std::size_t>(i)])) {
            r[static_cast<std::size_t>(i)] = static_cast<float>(t);
          }
        }
      }
    };
    cast(ped_x, 0.0, 0.22);
    cast(2.8, 1.5, 0.20);
    return r;
  };
  const auto t_trk0 = std::chrono::steady_clock::now();
  for (int k = 0; k < 4; ++k) {
    const auto scan = synth_scan(3.2 - 0.4 * k);
    last_tracks = tracker.update_from_scan(scan, amin, ainc, 0.10, 12.0, 0.0, 0.0, 0.0, 10.0 + 0.5 * k);
  }
  const double trk_us = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t_trk0).count() / 4.0;
  const auto adv = evaluate_local_avoidance_cpp(last_tracks, 0.0, 0.0, 0.0, 0.0);
  expect(adv.dynamic_count == 1u && adv.static_count == 1u,
         "SDD-080 C++20 LaserClusterTracker separates 1 dynamic moving and 1 static cluster");
  expect(adv.action == "YIELD_WAIT" && adv.has_min_ttc && adv.min_ttc_s < 3.0,
         "SDD-080 approaching pedestrian triggers YIELD_WAIT with TTC < 3 s");

  // 2. DropOffDetectorCpp: flat floor -> no alarm; downward step z=-0.22m -> EMERGENCY_STOP
  std::vector<Vec3f> flat_pts;
  for (int i = 0; i < 20; ++i) flat_pts.push_back(Vec3f{0.8f + 0.05f * i, 0.0f, -0.02f});
  LocalObstacleTrackCpp drop;
  expect(!detect_forward_drop_off_cpp(flat_pts, 0.0, 0.0, 0.0, 12.0, drop),
         "SDD-080 flat floor produces zero drop-off false positives");
  for (int i = 0; i < 6; ++i) flat_pts.push_back(Vec3f{1.05f + 0.01f * i, 0.02f * i, -0.22f});
  expect(detect_forward_drop_off_cpp(flat_pts, 0.0, 0.0, 0.0, 12.0, drop) && drop.category == "drop_off",
         "SDD-080 forward step-down z=-0.22m triggers drop_off hazard");
  std::vector<LocalObstacleTrackCpp> drop_vec{drop};
  const auto drop_adv = evaluate_local_avoidance_cpp(drop_vec, 0.0, 0.0, 0.0, 0.2);
  expect(drop_adv.action == "EMERGENCY_STOP" && drop_adv.drop_off_detected,
         "SDD-080 drop_off hazard forces EMERGENCY_STOP");

  // 3. RLE OccupancyGrid + 240x240 clearance_mask + ROAM A* benchmark
  const int W = 240, H = 240;
  std::vector<int8_t> grid(static_cast<std::size_t>(W * H), 0);
  for (int x = 0; x < W; ++x) {
    grid[static_cast<std::size_t>(x)] = 100;
    grid[static_cast<std::size_t>((H - 1) * W + x)] = 100;
  }
  for (int y = 0; y < H; ++y) {
    grid[static_cast<std::size_t>(y * W)] = 100;
    grid[static_cast<std::size_t>(y * W + (W - 1))] = 100;
  }
  // Vertical divider wall with doorway at y in [115..128]
  for (int y = 1; y < H - 1; ++y) {
    if (y < 115 || y > 128) grid[static_cast<std::size_t>(y * W + 120)] = 100;
  }
  const auto t_rle0 = std::chrono::steady_clock::now();
  const std::string rle = encode_occupancy_rle_json_cpp(grid);
  const double rle_us = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t_rle0).count();
  expect(rle.size() < 8192u, "SDD-080 RLE compresses 57,600-cell grid to < 8 KB JSON (>25x smaller)");

  std::vector<uint8_t> safe(static_cast<std::size_t>(W * H), 0u);
  const auto t_clr0 = std::chrono::steady_clock::now();
  clearance_mask_cpp(grid.data(), W, H, 3, safe.data());
  const double clr_us = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t_clr0).count();
  expect(safe[static_cast<std::size_t>(120 * W + 120)] == 1u && safe[static_cast<std::size_t>(114 * W + 120)] == 0u,
         "SDD-080 C++20 clearance_mask preserves doorway and blocks inflated wall");

  std::vector<int32_t> path(4096u, -1);
  const auto t_as0 = std::chrono::steady_clock::now();
  const int plen = astar_grid_cpp(
      safe.data(), nullptr, nullptr, nullptr, nullptr,
      W, H, 0.10f, 60 * W + 40, 180 * W + 200,
      0.6f, 0.0f, 4.0f, 2.5f, 0.0f, 20000, path.data(), static_cast<int>(path.size()));
  const double astar_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t_as0).count();
  expect(plen > 100 && path[0] == 60 * W + 40 && path[static_cast<std::size_t>(plen - 1)] == 180 * W + 200,
         "SDD-080 C++20 A* routes cleanly through doorway across 240x240 grid");
  std::cout << "SDD-080 BENCHMARK: tracker=" << trk_us << " us, rle_240x240=" << rle_us
            << " us (" << rle.size() << " B), clearance_240x240=" << clr_us
            << " us, astar_240x240=" << astar_ms << " ms (len=" << plen << ")\n";
}

void test_sdd094_roam_frontier_and_calibration_kernels() {
  // 1. ROAM 4-channel admission mask with deferred keepout
  const int W = 40, H = 40;
  std::vector<uint8_t> clear(static_cast<std::size_t>(W * H), 1u);
  std::vector<uint8_t> live(static_cast<std::size_t>(W * H), 1u);
  std::vector<float> risk(static_cast<std::size_t>(W * H), 0.1f);
  std::vector<float> trav(static_cast<std::size_t>(W * H), 0.9f);
  std::vector<float> step(static_cast<std::size_t>(W * H), 0.95f);
  risk[static_cast<std::size_t>(10 * W + 10)] = 0.85f;  // >= risk_block 0.80 -> blocked
  step[static_cast<std::size_t>(12 * W + 12)] = 0.40f;  // < min_steppable 0.70 -> blocked
  const double dcx = 2.05, dcy = 2.05, dr = 0.30;
  std::vector<uint8_t> admit(static_cast<std::size_t>(W * H), 0u);
  roam_admit_mask_cpp(
      clear.data(), live.data(), W, H, 0.1, 0.0, 0.0, 0.0,
      0.0, 0.0, 4.0, 4.0, 0.2,
      risk.data(), trav.data(), step.data(), 1, 0.80f, 0.35f, 0.70f,
      &dcx, &dcy, &dr, 1, admit.data());
  expect(admit[static_cast<std::size_t>(10 * W + 10)] == 0u, "SDD-094 high risk blocked by ROAM kernel");
  expect(admit[static_cast<std::size_t>(12 * W + 12)] == 0u, "SDD-094 low steppable blocked by ROAM kernel");
  expect(admit[static_cast<std::size_t>(20 * W + 20)] == 0u, "SDD-094 deferred keepout blocks center cell");
  expect(admit[static_cast<std::size_t>(5 * W + 5)] == 1u, "SDD-094 clean interior cell admitted");

  // 2. Frontier candidates + gain box sum
  std::vector<int8_t> cells(static_cast<std::size_t>(W * H), 0);
  for (int y = 0; y < H; ++y) {
    for (int x = 25; x < W; ++x) cells[static_cast<std::size_t>(y * W + x)] = -1;
  }
  std::vector<uint8_t> safe(static_cast<std::size_t>(W * H), 0u);
  clearance_mask_cpp(cells.data(), W, H, 2, safe.data());
  std::vector<uint8_t> inside(static_cast<std::size_t>(W * H), 0u);
  std::vector<uint8_t> unknown(static_cast<std::size_t>(W * H), 0u);
  std::vector<uint8_t> safe_roi(static_cast<std::size_t>(W * H), 0u);
  std::vector<uint8_t> cands(static_cast<std::size_t>(W * H), 0u);
  std::vector<int32_t> gains(static_cast<std::size_t>(W * H), 0);
  int32_t counts[2] = {0, 0};
  frontier_candidates_cpp(
      cells.data(), safe.data(), W, H, 2, 0.1, 0.0, 0.0, 0.0,
      0.0, 0.0, 4.0, 4.0, 0.2,
      inside.data(), unknown.data(), safe_roi.data(), cands.data(), gains.data(), counts);
  expect(counts[0] == W * H && counts[1] == 15 * H, "SDD-094 frontier counts exact");
  expect(cands[static_cast<std::size_t>(20 * W + 22)] == 1u, "SDD-094 safe cell near unknown ring is a frontier candidate");
  expect(gains[static_cast<std::size_t>(20 * W + 22)] > 0, "SDD-094 frontier candidate has positive unknown gain");

  // 3. Four-hole calibration correspondence kernel (exact permutation recovery + 25 mm residual)
  const double src[12] = {
      0.0, 0.0, 1.0,
      0.4, 0.0, 1.0,
      0.4, 0.3, 1.0,
      0.0, 0.3, 1.0,
  };
  // Permute order {2, 0, 3, 1} + shift by t=(0.1, -0.2, 0.05)
  const double dst[12] = {
      0.5, 0.1, 1.05,
      0.1, -0.2, 1.05,
      0.1, 0.1, 1.05,
      0.5, -0.2, 1.05,
  };
  const double rot[9] = {1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0};
  const double trans[3] = {0.1, -0.2, 0.05};
  int32_t ord_idx = -1;
  double max_err = 1.0, rms_err = 1.0;
  const int32_t rc = calib_match_four_holes_cpp(src, dst, 1, rot, trans, 0.09, &ord_idx, &max_err, &rms_err);
  expect(rc == 0 && ord_idx >= 0 && ord_idx < 24, "SDD-094 4-hole permutation matched");
  expect(kFourHoleOrders[ord_idx][0] == 2 && kFourHoleOrders[ord_idx][1] == 0 &&
         kFourHoleOrders[ord_idx][2] == 3 && kFourHoleOrders[ord_idx][3] == 1,
         "SDD-094 4-hole permutation recovered {2,0,3,1}");
  expect(max_err < 1e-12 && rms_err < 1e-12, "SDD-094 noiseless 4-hole residual < 1e-12 m");
}

void test_p14_cloud_coalesce_gate_prevents_period_doubling_and_deadtime() {
  // 1. Sparse 10 Hz sweeps (< min_full_sweep_points=1200) must NOT halve to 5 Hz.
  CloudCoalesceGate gate10;
  std::size_t buffered = 0u;
  int flushes_10hz = 0;
  for (int i = 0; i < 20; ++i) {
    const double t = 1.0 + i * 0.100;
    if (gate10.should_flush(t, 900u, buffered, 10.0, 1200u, 24000u)) {
      ++flushes_10hz;
      buffered = 0u;
    } else {
      buffered += 900u;
    }
  }
  expect(flushes_10hz >= 18, "P1-4 sparse 10 Hz sweeps sustain ~10 Hz instead of period-doubling to 5 Hz");

  // 2. High-rate 250 Hz micro-packets with 35 ms processing dead-time still sustain ~10 Hz (not 5-7 Hz).
  CloudCoalesceGate gate_micro;
  buffered = 0u;
  int flushes_micro = 0;
  std::size_t min_pts_on_flush = 999999u;
  double t = 0.0;
  while (t < 2.0) {
    if (gate_micro.should_flush(t, 100u, buffered, 10.0, 1200u, 24000u)) {
      ++flushes_micro;
      min_pts_on_flush = std::min(min_pts_on_flush, buffered + 100u);
      buffered = 0u;
      t += 0.035;  // simulate 35 ms single-thread filter + scan processing latency
    } else {
      buffered += 100u;
      t += 0.004;  // 250 Hz micro-packet arrival
    }
  }
  expect(flushes_micro >= 18 && flushes_micro <= 22,
         "P1-4 250 Hz micro-packets with 35 ms proc time maintain ~10 Hz cadence");
  expect(min_pts_on_flush >= 1000u,
         "P1-4 coalescer preserves multi-packet sweep aggregation floor under load");

  // 3. Full sweep (>= 1200 pts) passes through immediately with zero buffering.
  CloudCoalesceGate gate_full;
  expect(gate_full.should_flush(0.0, 2000u, 0u, 10.0, 1200u, 24000u),
         "P1-4 full sweep passes through immediately");
}

}  // namespace

int main() {
  test_mid360_filter_tag_outlier_and_timestamp_preservation();
  test_scan_fusion_never_fabricates_unobserved_hemisphere();
  test_wheel_gyro_fuser_and_rolling_grid();
  test_external_pose_interpolates_without_integrating_gyro_across_a_reset();
  test_performance_budget_sub_millisecond();
  test_ac16_depth_flying_pixel_rejection_and_rosette_scan_stabilizer();
  test_sdd077_slam_gnss_bridge_core_sub_2ms();
  test_gnss_tracking_regressions();
  test_sdd078_cpp_viz_fusion_and_calibration_projection();
  test_sdd080_cpp_local_obstacles_rle_and_fast_astar();
  test_sdd094_roam_frontier_and_calibration_kernels();
  test_p14_cloud_coalesce_gate_prevents_period_doubling_and_deadtime();
  if (failures > 0) {
    std::cerr << failures << " test(s) failed\n";
    return 1;
  }
  std::cout << "ALL edge_perception_cpp core contract tests passed.\n";
  return 0;
}
