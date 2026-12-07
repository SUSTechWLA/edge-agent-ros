#include "edge_perception_cpp/slam_gnss_bridge_core.hpp"
#include <cmath>
#include <iomanip>
#include <iostream>

using namespace edge_perception;

GnssObservation good_fix(double east_m) {
  GnssObservation fix;
  fix.valid = fix.admitted_coarse = fix.admitted_tight = true;
  fix.fix_quality = 4;
  fix.satellites = 22;
  fix.hdop = .7;
  // Synthetic WGS84 origin at the equator makes east longitude vary linearly over these few metres.
  fix.longitude = east_m / kWgs84A * 180. / kBridgePi;
  fix.pos_std_m = .025;
  return fix;
}

int main() {
  GnssSlamFusionEngine warm({0.,0.,0.}, {-.08,0.});
  warm.set_warm_pose(0.,0.,0.);
  // Same parking position, true yaw pi; the west-mounted antenna now lies east of base.
  warm.observe_gnss(good_fix(.08),0.,0.,0.);
  GnssSlamFusionEngine gate({0.,0.,0.}, {0.,0.});
  GnssObservation initial = good_fix(0.);
  initial.heading_rad = 0.;
  gate.observe_gnss(initial,0.,0.,0.);
  int initial_updates = gate.updates_applied();
  int first_accepted_at = 0;
  for (int i=1; i<=10; ++i) {
    gate.observe_gnss(good_fix(i%2 ? 4.8 : -4.8),0.,0.,0.);
    if (!first_accepted_at && gate.updates_applied()>initial_updates) first_accepted_at=i;
  }

  EpochContinuousOdomFuser fuser;
  double x=0.,y=0.,yaw=0.,max_error=0.;
  for (int tick=0;tick<=150;++tick) {
    double t=tick/50., real_x=.2*t;
    fuser.ingest_wheel_imu(real_x,0.,0.,t,x,y,yaw);
    if (tick%5==0 && (tick<=10 || tick>=60))
      fuser.ingest_livo(real_x,0.,0.,t,.02,x,y,yaw);
    if (tick>10 && tick<60) max_error=std::max(max_error,std::abs(x-real_x));
  }
  std::cout << std::boolalpha << std::setprecision(12)
      << "{\n  \"warm_start\": {\"true_yaw_deg\":180, \"aligned\":" << warm.aligned()
      << ",\"method\":\"" << warm.reloc_method() << "\",\"published_yaw_rad\":" << warm.t_map_odom().yaw
      << ",\"yaw_std_deg\":" << warm.yaw_std_deg() << "},\n"
      << "  \"alternating_multipath\":{\"alternating_offset_m\":4.8,\"count\":10,\"first_accepted_at\":" << first_accepted_at
      << ",\"accepted\":" << gate.updates_applied()-initial_updates << ",\"rejected\":" << gate.outliers_rejected()
      << ",\"false_shift_m\":" << gate.t_map_odom().tx << "},\n"
      << "  \"asynchronous_odometry\":{\"wheel_hz\":50,\"lio_hz\":10,\"lio_missing_s\":[0.2,1.2],\"speed_m_s\":0.2,"
      << "\"max_error_during_dropout_m\":" << max_error << ",\"true_final_m\":0.6,\"published_final_m\":" << x << "}\n}\n";
  return (warm.aligned() && first_accepted_at==7 && max_error>.05 && std::abs(x-.6)>.01) ? 0 : 1;
}
