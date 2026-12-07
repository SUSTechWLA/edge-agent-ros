#!/usr/bin/env bash
# The field task owner stops the prior odometry publisher and starts a new map epoch.
set -eo pipefail
trial="${LIO_PERF_DIR:-/home/cas/edge-site/slam-build/lingao-perf-20261203-ygxy}"
base="${LIO_BASE_DIR:-/home/cas/edge-site/slam-build/fastlivo2-00fc6e-humble1}"
cd "$trial"
sha256sum --check --status <<'HASHES'
e40eb502b9fbebab60b6087e437c67f12a67433e95450fcad82fc37ea66f5a4b  install/fast_livo2/lib/fast_livo2/fastlivo_mapping
3686220b0ddd50cf5ffbf78b9ef0fb90e068f9fd1011e7a580c42a02f9e0e599  lingao-lio-perf1-strict-mask12.yaml
50095e3da431e9de83b15a8eb08e693f0e4cc8bb1723bbedcbb3432ebbb5cd8d  dds-loopback-transport-2m.xml
HASHES
source /opt/ros/humble/setup.bash
source "$base/install/setup.bash"
export ROS_DOMAIN_ID=61 ROS_LOCALHOST_ONLY=1 RMW_IMPLEMENTATION=rmw_fastrtps_cpp
export OMP_THREAD_LIMIT=2 OMP_DYNAMIC=FALSE
export FASTRTPS_DEFAULT_PROFILES_FILE="$trial/dds-loopback-transport-2m.xml"
export ROS_HOME="$trial/runtime-ros"
mkdir -p "$ROS_HOME"
exec "$trial/install/fast_livo2/lib/fast_livo2/fastlivo_mapping" --ros-args \
  --params-file "$trial/lingao-lio-perf1-strict-mask12.yaml" \
  -r __node:=edge_fast_livo2_candidate \
  -r /cloud_registered:=/edge/slam/candidate/cloud \
  -r /cloud_registered_rgb:=/edge/slam/candidate/rgb_cloud \
  -r /cloud_visual_sub_map_before:=/edge/slam/candidate/visual_submap \
  -r /cloud_effected:=/edge/slam/candidate/effective_cloud \
  -r /aft_mapped_to_init:=/edge/slam/candidate/imu_odom \
  -r /path:=/edge/slam/candidate/path \
  -r /mavros/vision_pose/pose:=/edge/slam/candidate/vision_pose \
  -r /rgb_img:=/edge/slam/candidate/rgb_image \
  -r /LIVO2/imu_propagate:=/edge/slam/candidate/imu_propagate \
  -r /planes:=/edge/slam/candidate/planes
