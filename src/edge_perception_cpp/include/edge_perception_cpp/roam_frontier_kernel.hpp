#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace edge_perception {

/**
 * Combined ROAM 4-channel monotonic admission + ROI bounds + deferred keepout mask (SDD-094).
 *
 * Mirrors `navigation/grid_corridor.py::route_admission` and
 * `edge_contracts/semantic_costmap.py::monotonic_cell_admitted` in a single O(W*H) pass.
 */
inline void roam_admit_mask_cpp(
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
  if (!clear_mask || !live_mask || !out_mask || w <= 0 || h <= 0 || resolution <= 0.0) {
    return;
  }
  const double c = std::cos(yaw);
  const double s = std::sin(yaw);
  const double min_x = bx0 + radius;
  const double max_x = bx1 - radius;
  const double min_y = by0 + radius;
  const double max_y = by1 - radius;
  const bool use_sem = (sem_active != 0);
  const int ndef = (deferred_cx && deferred_cy && deferred_r && n_deferred > 0) ? n_deferred : 0;

  for (int y = 0; y < h; ++y) {
    const double ly = (static_cast<double>(y) + 0.5) * resolution;
    const double sy_x = -s * ly;
    const double sy_y = c * ly;
    const int row = y * w;
    for (int x = 0; x < w; ++x) {
      const int idx = row + x;
      if (clear_mask[idx] == 0u || live_mask[idx] == 0u) {
        out_mask[idx] = 0u;
        continue;
      }
      if (use_sem) {
        const float r = sem_risk ? sem_risk[idx] : 0.0f;
        const float tr = sem_traversable ? sem_traversable[idx] : 1.0f;
        const float st = sem_steppable ? sem_steppable[idx] : 1.0f;
        if (!(tr >= min_traversable && r < risk_block && st >= min_steppable)) {
          out_mask[idx] = 0u;
          continue;
        }
      }
      const double lx = (static_cast<double>(x) + 0.5) * resolution;
      const double wx = ox + c * lx + sy_x;
      const double wy = oy + s * lx + sy_y;
      if (!(wx >= min_x && wx <= max_x && wy >= min_y && wy <= max_y)) {
        out_mask[idx] = 0u;
        continue;
      }
      bool blocked = false;
      for (int k = 0; k < ndef; ++k) {
        const double dist = std::hypot(wx - deferred_cx[k], wy - deferred_cy[k]);
        if (dist <= deferred_r[k] + radius) {
          blocked = true;
          break;
        }
      }
      out_mask[idx] = blocked ? 0u : 1u;
    }
  }
}

/**
 * Single-pass ROI masks, multi-ring free-side frontier candidates, and 2D prefix-sum gain (SDD-094).
 *
 * Exact parity with `exploration/frontier.py::plan_frontier` (`_masks`, ring expansion, gain).
 */
inline void frontier_candidates_cpp(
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
  if (!cells || !safe_mask || !out_inside || !out_unknown || !out_safe_roi ||
      !out_candidates || !out_gain || !out_counts || w <= 0 || h <= 0 || resolution <= 0.0) {
    return;
  }
  const std::size_t n = static_cast<std::size_t>(w) * static_cast<std::size_t>(h);
  const double c = std::cos(yaw);
  const double s = std::sin(yaw);
  const double sx0 = x0 + radius;
  const double sx1 = x1 - radius;
  const double sy0 = y0 + radius;
  const double sy1 = y1 - radius;

  int32_t total_inside = 0;
  int32_t total_unknown = 0;

  for (int y = 0; y < h; ++y) {
    const double ly = (static_cast<double>(y) + 0.5) * resolution;
    const int row = y * w;
    for (int x = 0; x < w; ++x) {
      const int idx = row + x;
      const double lx = (static_cast<double>(x) + 0.5) * resolution;
      const double wx = ox + c * lx - s * ly;
      const double wy = oy + s * lx + c * ly;
      const uint8_t ins = (wx >= x0 && wx <= x1 && wy >= y0 && wy <= y1) ? 1u : 0u;
      const uint8_t unk = (ins != 0u && cells[idx] < 0) ? 1u : 0u;
      const uint8_t sroi = (safe_mask[idx] != 0u && wx >= sx0 && wx <= sx1 && wy >= sy0 && wy <= sy1) ? 1u : 0u;
      out_inside[idx] = ins;
      out_unknown[idx] = unk;
      out_safe_roi[idx] = sroi;
      out_candidates[idx] = 0u;
      total_inside += static_cast<int32_t>(ins);
      total_unknown += static_cast<int32_t>(unk);
    }
  }
  out_counts[0] = total_inside;
  out_counts[1] = total_unknown;

  // 1. Seed ring: inside free cells adjacent (4-connected) to unknown cells.
  std::vector<uint8_t> seen(n, 0u);
  std::vector<int> ring;
  std::vector<int> next_ring;
  ring.reserve(static_cast<std::size_t>(w + h) * 2u);
  for (int y = 0; y < h; ++y) {
    const int row = y * w;
    for (int x = 0; x < w; ++x) {
      const int idx = row + x;
      if (out_inside[idx] == 0u || cells[idx] != 0) continue;
      bool touches_unk = false;
      if (x + 1 < w && out_unknown[idx + 1] != 0u) touches_unk = true;
      else if (x > 0 && out_unknown[idx - 1] != 0u) touches_unk = true;
      else if (y + 1 < h && out_unknown[idx + w] != 0u) touches_unk = true;
      else if (y > 0 && out_unknown[idx - w] != 0u) touches_unk = true;
      if (touches_unk) {
        seen[static_cast<std::size_t>(idx)] = 1u;
        ring.push_back(idx);
      }
    }
  }

  // 2. Expand (2*pad + 2) rings through inside free cells, recording safe candidates.
  const int rings = 2 * std::max(0, pad) + 2;
  for (int step = 0; step < rings && !ring.empty(); ++step) {
    next_ring.clear();
    for (int idx : ring) {
      if (out_safe_roi[idx] != 0u) {
        out_candidates[idx] = 1u;
      }
      const int x = idx % w;
      const int y = idx / w;
      const int nbs[4] = {
          (x + 1 < w) ? (idx + 1) : -1,
          (y + 1 < h) ? (idx + w) : -1,
          (x > 0) ? (idx - 1) : -1,
          (y > 0) ? (idx - w) : -1,
      };
      for (int nb : nbs) {
        if (nb < 0) continue;
        if (out_inside[nb] != 0u && cells[nb] == 0 && seen[static_cast<std::size_t>(nb)] == 0u) {
          seen[static_cast<std::size_t>(nb)] = 1u;
          next_ring.push_back(nb);
        }
      }
    }
    ring.swap(next_ring);
  }

  // 3. 2D prefix sum of unknown cells and lookahead gain box sum (look = 2*pad + 3).
  const int stride = w + 1;
  std::vector<int32_t> summed(static_cast<std::size_t>(stride) * static_cast<std::size_t>(h + 1), 0);
  for (int y = 0; y < h; ++y) {
    int32_t acc = 0;
    const int row_cur = (y + 1) * stride;
    const int row_prev = y * stride;
    const int cell_row = y * w;
    for (int x = 0; x < w; ++x) {
      acc += static_cast<int32_t>(out_unknown[cell_row + x]);
      summed[static_cast<std::size_t>(row_cur + x + 1)] =
          summed[static_cast<std::size_t>(row_prev + x + 1)] + acc;
    }
  }
  const int look = 2 * std::max(0, pad) + 3;
  for (int y = 0; y < h; ++y) {
    const int top = std::max(0, y - look) * stride;
    const int bottom = std::min(h, y + look + 1) * stride;
    const int row = y * w;
    for (int x = 0; x < w; ++x) {
      const int left = std::max(0, x - look);
      const int right = std::min(w, x + look + 1);
      out_gain[row + x] = summed[static_cast<std::size_t>(bottom + right)]
                        - summed[static_cast<std::size_t>(top + right)]
                        - summed[static_cast<std::size_t>(bottom + left)]
                        + summed[static_cast<std::size_t>(top + left)];
    }
  }
}

}  // namespace edge_perception
