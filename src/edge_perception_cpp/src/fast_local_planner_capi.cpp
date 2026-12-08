#include <cstdint>

#include "edge_perception_cpp/calibration_kernel.hpp"
#include "edge_perception_cpp/fast_local_planner.hpp"
#include "edge_perception_cpp/roam_frontier_kernel.hpp"

extern "C" {

void edge_clearance_mask_u8(
    const int8_t* cells,
    int w,
    int h,
    int pad,
    uint8_t* out_safe) {
  edge_perception::clearance_mask_cpp(cells, w, h, pad, out_safe);
}

void edge_positive_obstacle_free_u8(
    const int8_t* cells,
    int w,
    int h,
    int pad,
    uint8_t* out_clear) {
  edge_perception::positive_obstacle_free_cpp(cells, w, h, pad, out_clear);
}

int edge_astar_grid_i32(
    const uint8_t* safe_mask,
    const float* gaps,
    const float* sem_risk,
    const float* sem_pref,
    const float* sem_step,
    int w,
    int h,
    float res,
    int start_idx,
    int goal_idx,
    float preferred_gap,
    float robot_pref,
    float risk_weight,
    float pref_weight,
    float step_weight,
    int max_nodes,
    int32_t* out_path,
    int out_cap) {
  return edge_perception::astar_grid_cpp(
      safe_mask, gaps, sem_risk, sem_pref, sem_step,
      w, h, res, start_idx, goal_idx,
      preferred_gap, robot_pref, risk_weight, pref_weight, step_weight,
      max_nodes, out_path, out_cap);
}

void edge_roam_admit_mask_u8(
    const uint8_t* clear_mask,
    const uint8_t* live_mask,
    int w,
    int h,
    double resolution,
    double ox,
    double oy,
    double yaw,
    double bx0,
    double by0,
    double bx1,
    double by1,
    double radius,
    const float* sem_risk,
    const float* sem_traversable,
    const float* sem_steppable,
    int sem_active,
    float risk_block,
    float min_traversable,
    float min_steppable,
    const double* deferred_cx,
    const double* deferred_cy,
    const double* deferred_r,
    int n_deferred,
    uint8_t* out_mask) {
  edge_perception::roam_admit_mask_cpp(
      clear_mask, live_mask, w, h, resolution, ox, oy, yaw,
      bx0, by0, bx1, by1, radius,
      sem_risk, sem_traversable, sem_steppable, sem_active,
      risk_block, min_traversable, min_steppable,
      deferred_cx, deferred_cy, deferred_r, n_deferred,
      out_mask);
}

void edge_frontier_candidates_u8(
    const int8_t* cells,
    const uint8_t* safe_mask,
    int w,
    int h,
    int pad,
    double resolution,
    double ox,
    double oy,
    double yaw,
    double x0,
    double y0,
    double x1,
    double y1,
    double radius,
    uint8_t* out_inside,
    uint8_t* out_unknown,
    uint8_t* out_safe_roi,
    uint8_t* out_candidates,
    int32_t* out_gain,
    int32_t* out_counts) {
  edge_perception::frontier_candidates_cpp(
      cells, safe_mask, w, h, pad, resolution, ox, oy, yaw,
      x0, y0, x1, y1, radius,
      out_inside, out_unknown, out_safe_roi, out_candidates, out_gain, out_counts);
}

int32_t edge_calib_match_four_holes_f64(
    const double* src_holes,
    const double* dst_holes,
    int n_views,
    const double* rot_3x3,
    const double* trans_3,
    double max_pair_err_m,
    int32_t* out_order_idx,
    double* out_max_err_m,
    double* out_rms_err_m) {
  return edge_perception::calib_match_four_holes_cpp(
      src_holes, dst_holes, n_views, rot_3x3, trans_3,
      max_pair_err_m, out_order_idx, out_max_err_m, out_rms_err_m);
}

}  // extern "C"
