#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>

namespace edge_perception {

/**
 * All 24 lexicographical permutations of {0, 1, 2, 3}, matching Python `itertools.permutations(range(4))`.
 */
inline constexpr int kFourHoleOrders[24][4] = {
    {0, 1, 2, 3}, {0, 1, 3, 2}, {0, 2, 1, 3}, {0, 2, 3, 1}, {0, 3, 1, 2}, {0, 3, 2, 1},
    {1, 0, 2, 3}, {1, 0, 3, 2}, {1, 2, 0, 3}, {1, 2, 3, 0}, {1, 3, 0, 2}, {1, 3, 2, 0},
    {2, 0, 1, 3}, {2, 0, 3, 1}, {2, 1, 0, 3}, {2, 1, 3, 0}, {2, 3, 0, 1}, {2, 3, 1, 0},
    {3, 0, 1, 2}, {3, 0, 2, 1}, {3, 1, 0, 2}, {3, 1, 2, 0}, {3, 2, 0, 1}, {3, 2, 1, 0},
};

/**
 * Evaluate all 24 four-hole permutations across N calibration views for rigid transform (R, t) (SDD-094).
 *
 * Exact parity with `calibration/circle_target.py::_paired`:
 * - Transforms each view's 4 source points via `p' = R * p + t`
 * - Selects the permutation minimizing mean squared 3D residual against the 4 target holes
 * - Rejects with `-2` if any view's best permutation has a hole error exceeding `max_pair_err_m`
 * - Writes `out_order_idx[v]`, `*out_max_err_m`, `*out_rms_err_m` and returns `0` on success.
 */
inline int32_t calib_match_four_holes_cpp(
    const double* src_holes,
    const double* dst_holes,
    int n_views,
    const double* rot_3x3,
    const double* trans_3,
    double max_pair_err_m,
    int32_t* out_order_idx,
    double* out_max_err_m,
    double* out_rms_err_m) noexcept {
  if (!src_holes || !dst_holes || !rot_3x3 || !trans_3 || !out_order_idx ||
      n_views <= 0 || !std::isfinite(max_pair_err_m) || max_pair_err_m <= 0.0) {
    return -1;
  }

  const double r00 = rot_3x3[0], r01 = rot_3x3[1], r02 = rot_3x3[2];
  const double r10 = rot_3x3[3], r11 = rot_3x3[4], r12 = rot_3x3[5];
  const double r20 = rot_3x3[6], r21 = rot_3x3[7], r22 = rot_3x3[8];
  const double tx = trans_3[0], ty = trans_3[1], tz = trans_3[2];

  double global_max_err = 0.0;
  double global_sum_sq = 0.0;

  for (int v = 0; v < n_views; ++v) {
    const double* sbase = src_holes + static_cast<std::size_t>(v) * 12u;
    const double* dbase = dst_holes + static_cast<std::size_t>(v) * 12u;

    double transformed[4][3];
    for (int i = 0; i < 4; ++i) {
      const double sx = sbase[i * 3 + 0];
      const double sy = sbase[i * 3 + 1];
      const double sz = sbase[i * 3 + 2];
      transformed[i][0] = r00 * sx + r01 * sy + r02 * sz + tx;
      transformed[i][1] = r10 * sx + r11 * sy + r12 * sz + ty;
      transformed[i][2] = r20 * sx + r21 * sy + r22 * sz + tz;
    }

    // Precompute 4x4 pairwise squared distances between transformed[i] and dst[j].
    double d2[4][4];
    for (int i = 0; i < 4; ++i) {
      for (int j = 0; j < 4; ++j) {
        const double dx = transformed[i][0] - dbase[j * 3 + 0];
        const double dy = transformed[i][1] - dbase[j * 3 + 1];
        const double dz = transformed[i][2] - dbase[j * 3 + 2];
        d2[i][j] = dx * dx + dy * dy + dz * dz;
      }
    }

    int best_ord = 0;
    double best_sum_sq = std::numeric_limits<double>::infinity();
    for (int o = 0; o < 24; ++o) {
      const double sum_sq = d2[kFourHoleOrders[o][0]][0]
                          + d2[kFourHoleOrders[o][1]][1]
                          + d2[kFourHoleOrders[o][2]][2]
                          + d2[kFourHoleOrders[o][3]][3];
      if (sum_sq < best_sum_sq) {
        best_sum_sq = sum_sq;
        best_ord = o;
      }
    }

    double view_max_err = 0.0;
    for (int j = 0; j < 4; ++j) {
      const double err = std::sqrt(d2[kFourHoleOrders[best_ord][j]][j]);
      if (err > view_max_err) {
        view_max_err = err;
      }
    }
    if (!std::isfinite(view_max_err) || view_max_err > max_pair_err_m) {
      return -2;
    }
    out_order_idx[v] = static_cast<int32_t>(best_ord);
    if (view_max_err > global_max_err) {
      global_max_err = view_max_err;
    }
    global_sum_sq += best_sum_sq;
  }

  if (out_max_err_m) {
    *out_max_err_m = global_max_err;
  }
  if (out_rms_err_m) {
    *out_rms_err_m = std::sqrt(global_sum_sq / static_cast<double>(n_views * 4));
  }
  return 0;
}

}  // namespace edge_perception
