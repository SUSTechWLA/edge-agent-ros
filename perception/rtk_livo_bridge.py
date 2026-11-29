"""Backwards-compatible shim for perception.slam_gnss_bridge (SDD-065/069)."""
from perception.slam_gnss_bridge import (  # noqa: F401
    FRONT_MID360_EXTRINSIC,
    REAR_MID360_EXTRINSIC,
    _run_ros_bridge,
    build_localization_status_payload,
    extract_cloud_message_xyz,
    fuse_asymmetric_lidars_to_scan,
    main,
    transform_sensor_points_to_base,
    unpack_pointcloud2_xyz,
)

if __name__ == "__main__":
    main()
