#include <cstdint>

#include "edge_perception_cpp/fast_local_planner.hpp"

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

}  // extern "C"
