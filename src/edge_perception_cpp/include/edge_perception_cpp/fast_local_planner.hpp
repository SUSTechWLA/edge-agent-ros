#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <queue>
#include <vector>

namespace edge_perception {

// Exact 2D prefix-sum clearance mask matching `edge_contracts/occupancy.py::clearance_mask`.
// Marks cell (x, y) as safe (1) iff all cells within square [x-pad..x+pad, y-pad..y+pad] are == 0 (free).
inline void clearance_mask_cpp(
    const int8_t* cells,
    int w,
    int h,
    int pad,
    uint8_t* out_safe) noexcept {
  if (!cells || !out_safe || w <= 0 || h <= 0) return;
  const int n = w * h;
  std::fill(out_safe, out_safe + n, static_cast<uint8_t>(0u));
  if (pad < 0 || 2 * pad >= std::min(w, h)) return;
  if (pad == 0) {
    for (int i = 0; i < n; ++i) {
      out_safe[i] = (cells[i] == 0) ? 1u : 0u;
    }
    return;
  }

  const int stride = w + 1;
  std::vector<int32_t> prefix(static_cast<std::size_t>(stride) * static_cast<std::size_t>(h + 1), 0);
  for (int y = 0; y < h; ++y) {
    int32_t row_sum = 0;
    const int row_off = y * w;
    const int p_cur = (y + 1) * stride;
    const int p_prev = y * stride;
    for (int x = 0; x < w; ++x) {
      row_sum += (cells[row_off + x] != 0) ? 1 : 0;
      prefix[p_cur + x + 1] = prefix[p_prev + x + 1] + row_sum;
    }
  }

  for (int y = pad; y < h - pad; ++y) {
    const int top = (y - pad) * stride;
    const int bottom = (y + pad + 1) * stride;
    const int row_off = y * w;
    for (int x = pad; x < w - pad; ++x) {
      const int left = x - pad;
      const int right = x + pad + 1;
      const int32_t blocked = prefix[bottom + right] - prefix[top + right] - prefix[bottom + left] + prefix[top + left];
      out_safe[row_off + x] = (blocked == 0) ? 1u : 0u;
    }
  }
}

// Exact 2D prefix-sum positive-obstacle-free mask matching `navigation/grid_corridor.py::_positive_obstacle_free`.
// Marks cell (x, y) as 1 iff no cell within square [x-pad..x+pad, y-pad..y+pad] has value > 0.
inline void positive_obstacle_free_cpp(
    const int8_t* cells,
    int w,
    int h,
    int pad,
    uint8_t* out_clear) noexcept {
  if (!cells || !out_clear || w <= 0 || h <= 0) return;
  const int n = w * h;
  if (pad <= 0) {
    for (int i = 0; i < n; ++i) {
      out_clear[i] = (cells[i] <= 0) ? 1u : 0u;
    }
    return;
  }

  const int stride = w + 1;
  std::vector<int32_t> prefix(static_cast<std::size_t>(stride) * static_cast<std::size_t>(h + 1), 0);
  for (int y = 0; y < h; ++y) {
    int32_t row_sum = 0;
    const int row_off = y * w;
    const int p_cur = (y + 1) * stride;
    const int p_prev = y * stride;
    for (int x = 0; x < w; ++x) {
      row_sum += (cells[row_off + x] > 0) ? 1 : 0;
      prefix[p_cur + x + 1] = prefix[p_prev + x + 1] + row_sum;
    }
  }

  for (int y = 0; y < h; ++y) {
    const int top = std::max(0, y - pad) * stride;
    const int bottom = std::min(h, y + pad + 1) * stride;
    const int row_off = y * w;
    for (int x = 0; x < w; ++x) {
      const int left = std::max(0, x - pad);
      const int right = std::min(w, x + pad + 1);
      const int32_t occ = prefix[bottom + right] - prefix[top + right] - prefix[bottom + left] + prefix[top + left];
      out_clear[row_off + x] = (occ == 0) ? 1u : 0u;
    }
  }
}

// Fast 8-connected A* planner over local grid with exact ROAM 4-channel cost & wall-clearance repulsion.
// Returns path length (>= 1) written into `out_path` (grid cell indices from start_idx to goal_idx),
// or 0 if unreachable / invalid, or -1 if max_nodes expanded exceeded.
inline int astar_grid_cpp(
    const uint8_t* safe_mask,
    const float* gaps,        // optional (nullable)
    const float* sem_risk,    // optional (nullable)
    const float* sem_pref,    // optional (nullable)
    const float* sem_step,    // optional (nullable)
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
  if (!safe_mask || !out_path || w <= 0 || h <= 0 || res <= 0.0f || out_cap <= 0) return 0;
  const int n = w * h;
  if (start_idx < 0 || start_idx >= n || goal_idx < 0 || goal_idx >= n) return 0;
  if (!safe_mask[start_idx] || !safe_mask[goal_idx]) return 0;
  if (start_idx == goal_idx) {
    out_path[0] = start_idx;
    return 1;
  }

  constexpr float kInf = std::numeric_limits<float>::infinity();
  std::vector<float> g_score(static_cast<std::size_t>(n), kInf);
  std::vector<int32_t> parent(static_cast<std::size_t>(n), -1);
  std::vector<uint8_t> closed(static_cast<std::size_t>(n), 0u);

  const int gx = goal_idx % w;
  const int gy = goal_idx / w;
  auto heur = [&](int idx) -> float {
    const int x = idx % w;
    const int y = idx / w;
    return std::hypot(static_cast<float>(gx - x), static_cast<float>(gy - y)) * res;
  };

  struct Node {
    float f;
    float g;
    int32_t idx;
    bool operator>(const Node& o) const noexcept {
      return (f != o.f) ? (f > o.f) : (g > o.g);
    }
  };
  std::priority_queue<Node, std::vector<Node>, std::greater<Node>> open;

  g_score[start_idx] = 0.0f;
  open.push(Node{heur(start_idx), 0.0f, start_idx});

  static constexpr int kDx[8] = {1, -1, 0, 0, 1, 1, -1, -1};
  static constexpr int kDy[8] = {0, 0, 1, -1, 1, -1, 1, -1};
  static constexpr float kStepScale[8] = {1.0f, 1.0f, 1.0f, 1.0f, 1.41421356f, 1.41421356f, 1.41421356f, 1.41421356f};

  int expanded = 0;
  const bool has_sem = (sem_risk != nullptr && sem_pref != nullptr);
  const float inv_pref_gap = (preferred_gap > 1e-6f) ? (1.0f / preferred_gap) : 0.0f;

  while (!open.empty()) {
    const Node cur = open.top();
    open.pop();
    if (closed[cur.idx]) continue;
    closed[cur.idx] = 1u;
    if (cur.idx == goal_idx) {
      std::vector<int32_t> rev;
      int32_t p = goal_idx;
      while (p >= 0) {
        rev.push_back(p);
        if (p == start_idx) break;
        p = parent[p];
      }
      if (rev.empty() || rev.back() != start_idx) return 0;
      const int len = static_cast<int>(rev.size());
      if (len > out_cap) return -2;
      for (int i = 0; i < len; ++i) {
        out_path[i] = rev[static_cast<std::size_t>(len - 1 - i)];
      }
      return len;
    }

    if (++expanded > max_nodes) return -1;

    const int cx = cur.idx % w;
    const int cy = cur.idx / w;
    for (int d = 0; d < 8; ++d) {
      const int nx = cx + kDx[d];
      const int ny = cy + kDy[d];
      if (nx < 0 || nx >= w || ny < 0 || ny >= h) continue;
      const int nidx = ny * w + nx;
      if (closed[nidx] || !safe_mask[nidx]) continue;
      // Prevent diagonal corner cutting across unsafe cells (matching adjacent_cells)
      if (d >= 4) {
        if (!safe_mask[cy * w + nx] || !safe_mask[ny * w + cx]) continue;
      }

      float factor = 1.0f;
      if (gaps != nullptr && inv_pref_gap > 0.0f) {
        const float gap = std::min(gaps[cur.idx], gaps[nidx]);
        if (gap < preferred_gap) {
          const float ratio = (preferred_gap - gap) * inv_pref_gap;
          factor += 16.0f * ratio * ratio;
        }
      }
      if (has_sem) {
        const float cell_risk = 0.5f * (sem_risk[cur.idx] + sem_risk[nidx]);
        const float cell_pref = 0.5f * (sem_pref[cur.idx] + sem_pref[nidx]);
        const float cell_step = (sem_step != nullptr) ? 0.5f * (sem_step[cur.idx] + sem_step[nidx]) : 1.0f;
        // Exact formula matching edge_contracts/semantic_costmap.py::conditional_preference_cost
        const float on_pref = (robot_pref >= 0.5f) ? 1.0f : 0.0f;
        float sem_mult = 1.0f + risk_weight * cell_risk + on_pref * pref_weight * (1.0f - cell_pref);
        if (step_weight > 0.0f) {
          sem_mult += step_weight * std::max(0.0f, 1.0f - cell_step);
        }
        factor *= sem_mult;
      }

      const float ng = cur.g + (kStepScale[d] * res) * factor;
      if (ng < g_score[nidx]) {
        g_score[nidx] = ng;
        parent[nidx] = cur.idx;
        open.push(Node{ng + heur(nidx), ng, nidx});
      }
    }
  }
  return 0;
}

}  // namespace edge_perception
