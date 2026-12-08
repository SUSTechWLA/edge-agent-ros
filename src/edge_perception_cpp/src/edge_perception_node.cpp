#include <chrono>
#include <cmath>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <iomanip>
#include <limits>
#include <memory>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

#include "builtin_interfaces/msg/time.hpp"
#include "nav_msgs/msg/occupancy_grid.hpp"
#include "nav_msgs/msg/odometry.hpp"
#include "rclcpp/rclcpp.hpp"
#include "rosgraph_msgs/msg/clock.hpp"
#include "sensor_msgs/msg/camera_info.hpp"
#include "sensor_msgs/msg/image.hpp"
#include "sensor_msgs/msg/imu.hpp"
#include "sensor_msgs/msg/laser_scan.hpp"
#include "sensor_msgs/msg/point_cloud2.hpp"
#include "sensor_msgs/msg/point_field.hpp"
#include "std_msgs/msg/string.hpp"
#include "std_srvs/srv/trigger.hpp"

#include <edge_perception_cpp/local_obstacles.hpp>
#include <edge_perception_cpp/perception_components.hpp>
#include <edge_perception_cpp/viz_fusion.hpp>
#include "perception_core.hpp"

namespace {

using SteadyClock = std::chrono::steady_clock;

inline double stamp_seconds(const builtin_interfaces::msg::Time& stamp) noexcept {
  return static_cast<double>(stamp.sec) + static_cast<double>(stamp.nanosec) * 1e-9;
}

inline bool same_stamp(const builtin_interfaces::msg::Time& a,
                       const builtin_interfaces::msg::Time& b) noexcept {
  return a.sec == b.sec && a.nanosec == b.nanosec;
}

inline bool is_nonzero_stamp(const builtin_interfaces::msg::Time& s) noexcept {
  return s.sec != 0 || s.nanosec != 0;
}

inline double elapsed_s(SteadyClock::time_point since, SteadyClock::time_point now) noexcept {
  return std::chrono::duration<double>(now - since).count();
}

std::string json_escape(const std::string& input) {
  std::string out;
  out.reserve(input.size() + 8u);
  for (char c : input) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default:
        if (static_cast<unsigned char>(c) < 0x20u) {
          out += ' ';
        } else {
          out += c;
        }
        break;
    }
  }
  return out;
}

std::string fmt_num(double v, int prec = 3) {
  if (!std::isfinite(v)) {
    return "null";
  }
  std::ostringstream oss;
  oss << std::fixed << std::setprecision(prec) << v;
  return oss.str();
}

std::vector<sensor_msgs::msg::PointField> make_pointxyzrtlt_fields() {
  using PF = sensor_msgs::msg::PointField;
  auto mk = [](const char* name, uint32_t offset, uint8_t datatype) {
    PF f;
    f.name = name;
    f.offset = offset;
    f.datatype = datatype;
    f.count = 1u;
    return f;
  };
  return {
      mk("x", 0u, PF::FLOAT32),
      mk("y", 4u, PF::FLOAT32),
      mk("z", 8u, PF::FLOAT32),
      mk("intensity", 12u, PF::FLOAT32),
      mk("tag", 16u, PF::UINT8),
      mk("line", 17u, PF::UINT8),
      mk("timestamp", 18u, PF::FLOAT64),
  };
}

class EdgePerceptionNode final : public rclcpp::Node {
 public:
  explicit EdgePerceptionNode(const rclcpp::NodeOptions& options = rclcpp::NodeOptions())
      : rclcpp::Node("edge_perception", options) {
    odom_frame_ = declare_parameter<std::string>("odom_frame", "odom");
    base_frame_ = declare_parameter<std::string>("base_frame", "base_link");
    const auto pose_mode = declare_parameter<std::string>("pose_mode", "wheel_imu");
    if (pose_mode != "wheel_imu" && pose_mode != "external") throw std::invalid_argument("invalid pose_mode");
    external_pose_ = (pose_mode == "external");
    external_preserve_frame_on_gap_ = declare_parameter<bool>("external_preserve_frame_on_gap", false);
    if (external_preserve_frame_on_gap_ && !external_pose_) {
      throw std::invalid_argument("external_preserve_frame_on_gap requires external pose_mode");
    }
    imu_frame_ = declare_parameter<std::string>("imu_frame", "imu_link");
    laser_frame_ = declare_parameter<std::string>("laser_frame", "laser_link");

    mount_.x = declare_parameter<double>("lidar_x", 0.08);
    mount_.y = declare_parameter<double>("lidar_y", 0.0);
    mount_.yaw = declare_parameter<double>("lidar_yaw", 0.0);
    clear_infinite_ = declare_parameter<bool>("clear_positive_infinity", true);
    rolling_grid_ = declare_parameter<bool>("rolling_grid", false);
    grid_cells_ = static_cast<int>(declare_parameter<int64_t>("grid_cells", 120));
    resolution_m_ = declare_parameter<double>("resolution_m", 0.10);
    const double default_origin = -static_cast<double>(grid_cells_) * resolution_m_ * 0.5;
    origin_x_ = declare_parameter<double>("grid_origin_x", default_origin);
    origin_y_ = declare_parameter<double>("grid_origin_y", default_origin);
    map_publish_hz_ = declare_parameter<double>("map_publish_hz", 1.0);

    if (!std::isfinite(origin_x_) || !std::isfinite(origin_y_)) {
      throw std::invalid_argument("grid origin must be finite");
    }
    if (grid_cells_ < 8 || grid_cells_ > 512 || !std::isfinite(resolution_m_) || resolution_m_ <= 0.0) {
      throw std::invalid_argument("grid_cells must be in [8,512] and resolution_m positive");
    }
    if (!std::isfinite(mount_.x) || !std::isfinite(mount_.y) || !std::isfinite(mount_.yaw)) {
      throw std::invalid_argument("lidar mount must have finite x, y, yaw");
    }
    if (!std::isfinite(map_publish_hz_) || map_publish_hz_ < 0.2 || map_publish_hz_ > 20.0) {
      throw std::invalid_argument("map_publish_hz must be in [0.2, 20.0]");
    }

    const std::string odom_topic = declare_parameter<std::string>("odom_topic", "/odom");
    const std::string imu_topic = declare_parameter<std::string>("imu_topic", "/imu");
    const std::string scan_topic = declare_parameter<std::string>("scan_topic", "/scan");
    const std::string clock_topic = declare_parameter<std::string>("clock_topic", "/clock");
    const std::string pose_topic = declare_parameter<std::string>("pose_topic", "/edge/perception/pose");
    const std::string map_topic = declare_parameter<std::string>("map_topic", "/edge/perception/map");
    const std::string status_topic = declare_parameter<std::string>("status_topic", "/edge/perception/status");
    const std::string reset_service = declare_parameter<std::string>("map_reset_service", "");

    // Optional native C++ Mid-360 filtering + dual-LiDAR/D435 /scan fusion pipeline.
    enable_mid360_filter_ = declare_parameter<bool>("enable_mid360_filter", false);
    enable_scan_fusion_ = declare_parameter<bool>("enable_scan_fusion", false);
    enable_depth_fallback_ = declare_parameter<bool>("enable_depth_fallback", true);
    cloud_reliable_qos_ = declare_parameter<bool>("cloud_reliable_qos", false);
    enable_viz_fusion_ = declare_parameter<bool>("enable_viz_fusion", false);
    viz_publish_hz_ = std::clamp(declare_parameter<double>("viz_publish_hz", 5.0), 1.0, 10.0);
    plugin_version_ = declare_parameter<std::string>("plugin_version", "edge_perception_cpp@2.4.0-coalesced");
    cloud_coalesce_hz_ = std::clamp(declare_parameter<double>("cloud_coalesce_hz", 10.0), 0.0, 50.0);
    min_full_sweep_points_ = static_cast<std::size_t>(
        std::clamp<int64_t>(declare_parameter<int64_t>("min_full_sweep_points", 1200), 64, 100000));
    max_coalesced_points_ = static_cast<std::size_t>(
        std::clamp<int64_t>(declare_parameter<int64_t>("max_coalesced_points", 24000), 1000, 200000));
    viz_shm_path_ = declare_parameter<std::string>("viz_shm_path", "");
    const std::string viz_preview_topic =
        declare_parameter<std::string>("viz_preview_topic", "/edge/perception/viz_preview");
    const std::string imu_summary_topic =
        declare_parameter<std::string>("imu_summary_topic", "/edge/perception/imu_summary");
    const std::string local_obstacles_topic =
        declare_parameter<std::string>("local_obstacles_topic", "/edge/perception/local_obstacles");
    enable_local_obstacle_tracker_ =
        declare_parameter<bool>("enable_local_obstacle_tracker", enable_scan_fusion_ || enable_viz_fusion_);
    rgb_topic_ = declare_parameter<std::string>("rgb_topic", "/camera/camera/color/image_raw");
    const std::string camera_info_topic =
        declare_parameter<std::string>("camera_info_topic", "/camera/camera/color/camera_info");
    active_calibration_path_ =
        declare_parameter<std::string>("active_calibration_path", "/var/lib/edge-calibration/active_calibration.json");
    front_cloud_topic_ =
        declare_parameter<std::string>("front_cloud_topic", "/livox/lidar_192_168_123_210");
    rear_cloud_topic_ =
        declare_parameter<std::string>("rear_cloud_topic", "/livox/lidar_192_168_123_211");
    const std::string& front_cloud_topic = front_cloud_topic_;
    const std::string& rear_cloud_topic = rear_cloud_topic_;
    const std::string front_filtered_topic =
        declare_parameter<std::string>("front_filtered_topic", "/livox/lidar_front/filtered");
    const std::string rear_filtered_topic =
        declare_parameter<std::string>("rear_filtered_topic", "/livox/lidar_rear/filtered");
    depth_topic_ =
        declare_parameter<std::string>("depth_topic", "/camera/camera/aligned_depth_to_color/image_raw");
    const std::string& depth_topic = depth_topic_;
    const std::string lidar_quality_topic =
        declare_parameter<std::string>("lidar_quality_topic", "/edge/perception/lidar_quality");
    front_frame_ = declare_parameter<std::string>("front_frame", "front_mid360");
    rear_frame_ = declare_parameter<std::string>("rear_frame", "rear_mid360");

    filter_cfg_.min_range_m = static_cast<float>(declare_parameter<double>("min_range_m", 0.18));
    filter_cfg_.max_range_m = static_cast<float>(declare_parameter<double>("max_range_m", 40.0));
    filter_cfg_.filter_tag = declare_parameter<bool>("filter_livox_tag", true);
    filter_cfg_.remove_isolated_outliers = declare_parameter<bool>("remove_isolated_outliers", true);
    filter_cfg_.outlier_voxel_m = static_cast<float>(declare_parameter<double>("outlier_voxel_m", 0.12));
    filter_cfg_.outlier_min_neighbors =
        static_cast<uint32_t>(std::max<int64_t>(1, declare_parameter<int64_t>("outlier_min_neighbors", 2)));

    scan_cfg_.scan_origin_x_m = declare_parameter<double>("scan_origin_x_m", mount_.x);
    scan_cfg_.rear_extrinsic_margin_m = declare_parameter<double>("rear_extrinsic_margin_m", 0.05);
    scan_cfg_.depth_extrinsic_margin_m = declare_parameter<double>("depth_extrinsic_margin_m", 0.04);
    scan_cfg_.min_obstacle_z_m = declare_parameter<double>("min_obstacle_z_m", 0.08);
    scan_cfg_.max_obstacle_z_m = declare_parameter<double>("max_obstacle_z_m", 0.55);
    scan_cfg_.depth_min_m = declare_parameter<double>("depth_min_m", 0.20);
    scan_cfg_.depth_max_m = declare_parameter<double>("depth_max_m", 2.50);
    scan_cfg_.depth_lidar_supplement_max_m = declare_parameter<double>("depth_lidar_supplement_max_m", 1.80);
    scan_cfg_.depth_reject_flying_pixels = declare_parameter<bool>("depth_reject_flying_pixels", true);
    scan_publish_hz_ = std::clamp(declare_parameter<double>("scan_publish_hz", 10.0), 1.0, 30.0);

    const auto front_xyz = declare_parameter<std::vector<double>>("front_xyz", {0.215, 0.0, 0.200});
    const auto front_rpy = declare_parameter<std::vector<double>>("front_rpy", {0.0, 0.6977, 0.0});
    const auto rear_xyz = declare_parameter<std::vector<double>>("rear_xyz", {-0.170, 0.110, 0.250});
    const auto rear_rpy =
        declare_parameter<std::vector<double>>("rear_rpy", {0.0, 0.0, edge_perception::kPi});
    if (front_xyz.size() == 3u) {
      scan_cfg_.front_ext.x = front_xyz[0];
      scan_cfg_.front_ext.y = front_xyz[1];
      scan_cfg_.front_ext.z = front_xyz[2];
    }
    if (front_rpy.size() == 3u) {
      scan_cfg_.front_ext.roll = front_rpy[0];
      scan_cfg_.front_ext.pitch = front_rpy[1];
      scan_cfg_.front_ext.yaw = front_rpy[2];
    }
    if (rear_xyz.size() == 3u) {
      scan_cfg_.rear_ext.x = rear_xyz[0];
      scan_cfg_.rear_ext.y = rear_xyz[1];
      scan_cfg_.rear_ext.z = rear_xyz[2];
    }
    if (rear_rpy.size() == 3u) {
      scan_cfg_.rear_ext.roll = rear_rpy[0];
      scan_cfg_.rear_ext.pitch = rear_rpy[1];
      scan_cfg_.rear_ext.yaw = rear_rpy[2];
    }

    out_fields_ = make_pointxyzrtlt_fields();
    grid_ = std::make_unique<edge_perception::RollingOccupancyGrid>(
        grid_cells_, resolution_m_, origin_x_, origin_y_);
    reset_state("waiting for fresh wheel odometry");

    // Publishers
    pose_pub_ = create_publisher<nav_msgs::msg::Odometry>(pose_topic, rclcpp::QoS(1));
    rclcpp::QoS map_qos(rclcpp::KeepLast(1));
    map_qos.reliable();
    map_qos.transient_local();
    rclcpp::PublisherOptions no_ipc_pub;
    no_ipc_pub.use_intra_process_comm = rclcpp::IntraProcessSetting::Disable;
    map_pub_ = create_publisher<nav_msgs::msg::OccupancyGrid>(map_topic, map_qos, no_ipc_pub);
    status_pub_ = create_publisher<std_msgs::msg::String>(status_topic, rclcpp::QoS(1));

    rclcpp::QoS reliable_stream_qos(rclcpp::KeepLast(5));
    reliable_stream_qos.reliable();
    reliable_stream_qos.durability_volatile();

    if (enable_mid360_filter_) {
      front_filtered_pub_ =
          create_publisher<sensor_msgs::msg::PointCloud2>(front_filtered_topic, reliable_stream_qos);
      if (!rear_cloud_topic.empty() && !rear_filtered_topic.empty()) {
        rear_filtered_pub_ =
            create_publisher<sensor_msgs::msg::PointCloud2>(rear_filtered_topic, reliable_stream_qos);
      }
      lidar_quality_pub_ = create_publisher<std_msgs::msg::String>(lidar_quality_topic, rclcpp::QoS(10));
    }

    if (enable_scan_fusion_) {
      scan_pub_ = create_publisher<sensor_msgs::msg::LaserScan>(scan_topic, reliable_stream_qos);
    }

    if (enable_viz_fusion_) {
      rclcpp::QoS viz_qos(rclcpp::KeepLast(2));
      viz_qos.reliable();
      viz_qos.durability_volatile();
      if (!viz_preview_topic.empty()) {
        viz_preview_pub_ = create_publisher<std_msgs::msg::String>(viz_preview_topic, viz_qos);
      }
      if (!imu_summary_topic.empty()) {
        imu_summary_pub_ = create_publisher<sensor_msgs::msg::Imu>(imu_summary_topic, viz_qos);
      }
      refresh_active_calibration(true);
    }
    if (enable_local_obstacle_tracker_ && !local_obstacles_topic.empty()) {
      rclcpp::QoS obs_qos(rclcpp::KeepLast(2));
      obs_qos.reliable();
      obs_qos.durability_volatile();
      local_obstacles_pub_ = create_publisher<std_msgs::msg::String>(local_obstacles_topic, obs_qos);
    }

    // Subscriptions
    const auto sensor_qos = rclcpp::SensorDataQoS();
    const int64_t cloud_sub_depth = std::clamp<int64_t>(declare_parameter<int64_t>("cloud_sub_depth", 16), 2, 128);
    rclcpp::QoS cloud_sub_qos{rclcpp::KeepLast(static_cast<std::size_t>(cloud_sub_depth))};
    cloud_sub_qos.reliable();
    cloud_sub_qos.durability_volatile();
    rclcpp::QoS best_effort_cloud_qos{rclcpp::KeepLast(static_cast<std::size_t>(cloud_sub_depth))};
    best_effort_cloud_qos.best_effort();
    best_effort_cloud_qos.durability_volatile();
    const rclcpp::QoS high_bw_qos = cloud_reliable_qos_ ? cloud_sub_qos : best_effort_cloud_qos;
    rclcpp::SubscriptionOptions no_ipc_sub;
    no_ipc_sub.use_intra_process_comm = rclcpp::IntraProcessSetting::Disable;
    imu_sub_ = create_subscription<sensor_msgs::msg::Imu>(
        imu_topic, sensor_qos,
        [this](sensor_msgs::msg::Imu::ConstSharedPtr msg) { on_imu(*msg); });
    odom_sub_ = create_subscription<nav_msgs::msg::Odometry>(
        odom_topic, sensor_qos,
        [this](nav_msgs::msg::Odometry::ConstSharedPtr msg, const rclcpp::MessageInfo& info) { on_odom(*msg, info); },
        no_ipc_sub);
    clock_sub_ = create_subscription<rosgraph_msgs::msg::Clock>(
        clock_topic, sensor_qos,
        [this](rosgraph_msgs::msg::Clock::ConstSharedPtr msg) { on_clock(*msg); });

    if (!enable_scan_fusion_) {
      scan_sub_ = create_subscription<sensor_msgs::msg::LaserScan>(
          scan_topic, sensor_qos,
          [this](sensor_msgs::msg::LaserScan::ConstSharedPtr msg) { on_scan(*msg); });
    }

    if (enable_mid360_filter_ || enable_scan_fusion_ || enable_viz_fusion_) {
      if (!front_cloud_topic.empty()) {
        front_cloud_sub_ = create_subscription<sensor_msgs::msg::PointCloud2>(
            front_cloud_topic, high_bw_qos,
            [this](sensor_msgs::msg::PointCloud2::ConstSharedPtr msg) { on_cloud(true, *msg); });
      }
      if (!rear_cloud_topic.empty()) {
        rear_cloud_sub_ = create_subscription<sensor_msgs::msg::PointCloud2>(
            rear_cloud_topic, high_bw_qos,
            [this](sensor_msgs::msg::PointCloud2::ConstSharedPtr msg) { on_cloud(false, *msg); });
      }
    }

    if (((enable_scan_fusion_ && enable_depth_fallback_) || enable_viz_fusion_) && !depth_topic.empty()) {
      depth_sub_ = create_subscription<sensor_msgs::msg::Image>(
          depth_topic, high_bw_qos,
          [this](sensor_msgs::msg::Image::ConstSharedPtr msg) { on_depth(*msg); });
    }

    if (enable_viz_fusion_) {
      if (!rgb_topic_.empty()) {
        rgb_sub_ = create_subscription<sensor_msgs::msg::Image>(
            rgb_topic_, high_bw_qos,
            [this](sensor_msgs::msg::Image::ConstSharedPtr msg) { on_rgb(*msg); });
      }
      if (!camera_info_topic.empty()) {
        camera_info_sub_ = create_subscription<sensor_msgs::msg::CameraInfo>(
            camera_info_topic, high_bw_qos,
            [this](sensor_msgs::msg::CameraInfo::ConstSharedPtr msg) { on_camera_info(*msg); });
      }
    }

    if (!reset_service.empty()) {
      reset_srv_ = create_service<std_srvs::srv::Trigger>(
          reset_service,
          [this](const std::shared_ptr<std_srvs::srv::Trigger::Request>,
                 std::shared_ptr<std_srvs::srv::Trigger::Response> reply) {
            begin_mapping(*reply);
          });
    }

    process_timer_ = create_wall_timer(
        std::chrono::milliseconds(50),
        [this]() { process_scans(); });

    if (enable_scan_fusion_) {
      const auto scan_period = std::chrono::milliseconds(
          std::max<int64_t>(20, static_cast<int64_t>(std::llround(1000.0 / scan_publish_hz_))));
      scan_fallback_timer_ = create_wall_timer(scan_period, [this]() { on_scan_fallback_timer(); });
    }

    if (map_publish_hz_ > 1.0) {
      const auto map_period = std::chrono::milliseconds(
          std::max<int64_t>(25, static_cast<int64_t>(std::llround(1000.0 / map_publish_hz_))));
      map_timer_ = create_wall_timer(map_period, [this]() { publish_map_if_updated(); });
    }

    summary_timer_ = create_wall_timer(
        std::chrono::seconds(1),
        [this]() {
          publish_summary();
          if (enable_mid360_filter_) {
            publish_lidar_quality();
          }
        });

    if (enable_viz_fusion_ && viz_preview_pub_) {
      const auto viz_period = std::chrono::milliseconds(
          std::max<int64_t>(100, static_cast<int64_t>(std::llround(1000.0 / viz_publish_hz_))));
      viz_timer_ = create_wall_timer(viz_period, [this]() { publish_viz_preview(); });
    }

    RCLCPP_INFO(
        get_logger(),
        "edge_perception C++20 (-O3) started: grid=%dx%d@%.2fm rolling=%s map_hz=%.1f mid360_filter=%s scan_fusion=%s viz_fusion=%s reliable_qos=%s",
        grid_cells_, grid_cells_, resolution_m_, rolling_grid_ ? "true" : "false",
        map_publish_hz_, enable_mid360_filter_ ? "true" : "false",
        enable_scan_fusion_ ? "true" : "false",
        enable_viz_fusion_ ? "true" : "false",
        cloud_reliable_qos_ ? "true" : "false");
  }

 private:
  struct PendingScan {
    SteadyClock::time_point arrival;
    sensor_msgs::msg::LaserScan msg;
  };

  struct CloudStreamState {
    uint64_t frames{0u};
    uint64_t packets_coalesced{0u};
    bool has_sample{false};
    SteadyClock::time_point last_mono{};
    builtin_interfaces::msg::Time last_stamp{};
    double proc_ms{0.0};
    std::string frame_id;
    edge_perception::Mid360FilterStats stats{};
    std::vector<edge_perception::Vec3f> sensor_xyz;
    std::vector<edge_perception::Vec3f> body_xyz;
    std::vector<uint8_t> coalesce_bytes;
    std::size_t coalesce_points{0u};
    uint32_t coalesce_point_step{0u};
    bool coalesce_bigendian{false};
    SteadyClock::time_point coalesce_start_mono{};
    edge_perception::CloudCoalesceGate coalesce_gate{};
  };

  bool future_stamp(double t) const noexcept {
    return last_clock_s_.has_value() && t > (*last_clock_s_ + 1.0);
  }

  void reset_state(const std::string& reason) {
    map_epoch_.reset();
    fuser_.reset(reason);
    pending_scans_.clear();
    has_odom_ = false;
    has_last_odom_stamp_ = false;
    last_scan_stamp_s_.reset();
    mapped_stamp_.reset();
    published_map_stamp_.reset();
    grid_->reset(origin_x_, origin_y_);
    depth_stabilizer_.reset();
    scan_stabilizer_.reset();
    stationary_anchor_.reset();
    stationary_ = false;
    matched_scans_ = 0u;
    dropped_scans_ = 0u;
    scan_reason_ = "waiting for scan";
  }

  void on_clock(const rosgraph_msgs::msg::Clock& msg) {
    const double now = stamp_seconds(msg.clock);
    if (last_clock_s_.has_value() && now < *last_clock_s_) {
      reset_state("simulation clock rewound; map and sensor history cleared");
      publish_grid(msg.clock);
    }
    last_clock_s_ = now;
  }

  void begin_mapping(std_srvs::srv::Trigger::Response& reply) {
    if (!mapped_stamp_.has_value()) {
      reply.success = false;
      reply.message = "waiting for a sensor-timed map epoch";
      return;
    }
    const auto prior_stamp = *mapped_stamp_;
    map_epoch_ = prior_stamp;
    grid_->reset(origin_x_, origin_y_);
    pending_scans_.clear();
    mapped_stamp_.reset();
    published_map_stamp_.reset();
    publish_grid(prior_stamp);
    const int64_t stamp_ns =
        static_cast<int64_t>(prior_stamp.sec) * 1000000000LL + static_cast<int64_t>(prior_stamp.nanosec);
    reply.success = true;
    reply.message = std::to_string(stamp_ns);
  }

  void on_imu(const sensor_msgs::msg::Imu& msg) {
    if (external_pose_) return;
    const double t = stamp_seconds(msg.header.stamp);
    const double wz = msg.angular_velocity.z;
    if (msg.header.frame_id != imu_frame_ || !std::isfinite(wz) || future_stamp(t)) {
      return;
    }
    if (msg.angular_velocity_covariance[0] < 0.0) {
      return;
    }
    fuser_.push_gyro(t, wz);
    if (imu_summary_pub_) {
      const auto now = SteadyClock::now();
      if (!has_imu_summary_ || elapsed_s(last_imu_summary_mono_, now) >= 0.20) {
        imu_summary_pub_->publish(msg);
        last_imu_summary_mono_ = now;
        has_imu_summary_ = true;
      }
    }
  }

  void on_odom(const nav_msgs::msg::Odometry& msg, const rclcpp::MessageInfo& info) {
    const double t = stamp_seconds(msg.header.stamp);
    const auto& p = msg.pose.pose.position;
    const auto& q = msg.pose.pose.orientation;
    const auto wy = edge_perception::quaternion_yaw(q.x, q.y, q.z, q.w);
    if (msg.header.frame_id != odom_frame_ || msg.child_frame_id != base_frame_ ||
        !wy.has_value() || !std::isfinite(p.x) || !std::isfinite(p.y) || future_stamp(t)) {
      return;
    }
    if (external_pose_) {
      if (odom_sub_->get_publisher_count() != 1) return;
      const double age = get_clock()->now().seconds() - t;
      const auto& twist = msg.twist.twist;
      if (!(t > 0.0 && age >= -0.2 && age <= 0.5) ||
          !std::isfinite(twist.linear.x) || !std::isfinite(twist.linear.y) || !std::isfinite(twist.linear.z) ||
          !std::isfinite(twist.angular.x) || !std::isfinite(twist.angular.y) || !std::isfinite(twist.angular.z)) return;
      const auto& gid = info.get_rmw_message_info().publisher_gid;
      const std::string sender(reinterpret_cast<const char*>(gid.data), sizeof(gid.data));
      if (sender.find_first_not_of('\0') == std::string::npos) return;
      if (!external_sender_.empty() && sender != external_sender_) {
        reset_state("external base pose publisher changed");
      }
      external_sender_ = sender;
    }
    const auto upd = fuser_.push_odom(t, p.x, p.y, *wy, external_pose_, external_preserve_frame_on_gap_);
    if (!upd.accepted) {
      return;
    }
    if (upd.history_gap && !upd.gap_reset) {
      dropped_scans_ += pending_scans_.size();
      pending_scans_.clear();
      scan_reason_ = "external pose history interrupted; waiting for newly paired scan";
    }
    if (upd.gap_reset) {
      map_epoch_ = msg.header.stamp;
      pending_scans_.clear();
      last_scan_stamp_s_.reset();
      mapped_stamp_.reset();
      published_map_stamp_.reset();
      grid_->reset(origin_x_, origin_y_);
      matched_scans_ = 0u;
      dropped_scans_ = 0u;
      scan_reason_ = "waiting for scan";
      publish_grid(msg.header.stamp);
    }
    has_odom_ = true;
    last_odom_mono_ = SteadyClock::now();
    last_odom_stamp_ = msg.header.stamp;
    has_last_odom_stamp_ = true;

    const double lin_v = std::isfinite(msg.twist.twist.linear.x) ? msg.twist.twist.linear.x : 0.0;
    const double ang_w = std::isfinite(msg.twist.twist.angular.z) ? msg.twist.twist.angular.z : 0.0;
    const bool vel_still = std::abs(lin_v) < 0.03 && std::abs(ang_w) < 0.05;
    bool pose_moved = false;
    if (vel_still) {
      if (!stationary_anchor_.has_value()) {
        stationary_anchor_ = edge_perception::Pose2D{t, p.x, p.y, *wy};
      } else {
        const double dp = std::hypot(p.x - stationary_anchor_->x, p.y - stationary_anchor_->y);
        const double dyaw = std::abs(edge_perception::wrap_angle(*wy - stationary_anchor_->yaw));
        if (dp > 0.02 || dyaw > 0.025) {
          pose_moved = true;
        }
      }
    }
    const bool now_stationary = vel_still && !pose_moved;
    if (!now_stationary) {
      if (stationary_) {
        depth_stabilizer_.reset();
        scan_stabilizer_.reset();
        front_body_voxels_.reset();
        rear_body_voxels_.reset();
        front_sensor_voxels_.reset();
        depth_body_voxels_.reset();
      }
      stationary_anchor_.reset();
    }
    stationary_ = now_stationary;

    nav_msgs::msg::Odometry out;
    last_pose_x_ = upd.fused.x;
    last_pose_y_ = upd.fused.y;
    last_pose_yaw_ = upd.fused.yaw;
    last_odom_vx_ = std::isfinite(msg.twist.twist.linear.x) ? msg.twist.twist.linear.x : 0.0;
    out.header = msg.header;
    out.child_frame_id = base_frame_;
    out.pose.pose.position.x = upd.fused.x;
    out.pose.pose.position.y = upd.fused.y;
    out.pose.pose.position.z = 0.0;
    out.pose.pose.orientation.x = 0.0;
    out.pose.pose.orientation.y = 0.0;
    out.pose.pose.orientation.z = std::sin(upd.fused.yaw * 0.5);
    out.pose.pose.orientation.w = std::cos(upd.fused.yaw * 0.5);
    out.twist = msg.twist;
    pose_pub_->publish(out);

    if (!pending_scans_.empty()) {
      process_scans();
    }
  }

  void on_cloud(bool is_front, const sensor_msgs::msg::PointCloud2& msg) {
    const auto t0 = SteadyClock::now();
    CloudStreamState& st = is_front ? front_stream_ : rear_stream_;
    const std::size_t msg_pts =
        (msg.point_step > 0u) ? (msg.data.size() / static_cast<std::size_t>(msg.point_step)) : 0u;

    std::span<const uint8_t> cloud_bytes(msg.data.data(), msg.data.size());
    const double now_mono_s = std::chrono::duration<double>(t0.time_since_epoch()).count();
    if (cloud_coalesce_hz_ > 0.0 && msg.point_step > 0u &&
        (msg_pts < min_full_sweep_points_ || st.coalesce_points > 0u)) {
      if (st.coalesce_points > 0u &&
          (st.coalesce_point_step != msg.point_step || st.coalesce_bigendian != msg.is_bigendian)) {
        st.coalesce_bytes.clear();
        st.coalesce_points = 0u;
        st.coalesce_gate.reset();
      }
      const std::size_t buffered_before = st.coalesce_points;
      const bool flush_now = st.coalesce_gate.should_flush(
          now_mono_s, msg_pts, buffered_before,
          cloud_coalesce_hz_, min_full_sweep_points_, max_coalesced_points_);
      if (buffered_before == 0u && flush_now) {
        // Discrete sweep already at target cadence: zero-copy passthrough.
      } else {
        if (st.coalesce_points == 0u) {
          st.coalesce_start_mono = t0;
          st.coalesce_point_step = msg.point_step;
          st.coalesce_bigendian = msg.is_bigendian;
          st.coalesce_bytes.reserve(max_coalesced_points_ * static_cast<std::size_t>(msg.point_step));
        }
        const std::size_t room_pts =
            (st.coalesce_points < max_coalesced_points_) ? (max_coalesced_points_ - st.coalesce_points) : 0u;
        const std::size_t copy_pts = std::min(msg_pts, room_pts);
        if (copy_pts > 0u) {
          const std::size_t copy_bytes = copy_pts * static_cast<std::size_t>(msg.point_step);
          st.coalesce_bytes.insert(st.coalesce_bytes.end(), msg.data.begin(),
                                   msg.data.begin() + static_cast<std::ptrdiff_t>(copy_bytes));
          st.coalesce_points += copy_pts;
          st.packets_coalesced += 1u;
        }
        if (!flush_now) {
          return;
        }
        cloud_bytes = std::span<const uint8_t>(st.coalesce_bytes.data(), st.coalesce_bytes.size());
      }
    } else if (msg.point_step > 0u) {
      // Keep gate cadence anchored during full-sweep zero-copy passthrough.
      (void)st.coalesce_gate.should_flush(
          now_mono_s, msg_pts, 0u, cloud_coalesce_hz_, min_full_sweep_points_, max_coalesced_points_);
    }

    std::vector<edge_perception::FieldDesc> fields;
    fields.reserve(msg.fields.size());
    for (const auto& f : msg.fields) {
      fields.push_back(edge_perception::FieldDesc{f.name, f.offset, f.datatype});
    }

    std::vector<uint8_t> out_bytes;
    const auto stats = edge_perception::filter_mid360_pointcloud2(
        cloud_bytes,
        msg.point_step,
        std::span<const edge_perception::FieldDesc>(fields.data(), fields.size()),
        msg.is_bigendian,
        filter_cfg_,
        filter_scratch_,
        out_bytes,
        st.sensor_xyz);
    if (st.coalesce_points > 0u) {
      st.coalesce_bytes.clear();
      st.coalesce_points = 0u;
    }

    const auto t_filter = SteadyClock::now();
    const std::string& frame_override = is_front ? front_frame_ : rear_frame_;
    const std::string out_frame = frame_override.empty() ? msg.header.frame_id : frame_override;

    if (enable_mid360_filter_) {
      auto& pub = is_front ? front_filtered_pub_ : rear_filtered_pub_;
      if (pub) {
        sensor_msgs::msg::PointCloud2 out;
        out.header = msg.header;
        out.header.frame_id = out_frame;
        out.height = 1u;
        out.width = stats.clean;
        out.fields = out_fields_;
        out.is_bigendian = false;
        out.point_step = static_cast<uint32_t>(edge_perception::kPointXYZRTLTStep);
        out.row_step = static_cast<uint32_t>(edge_perception::kPointXYZRTLTStep) * stats.clean;
        out.is_dense = true;
        out.data = std::move(out_bytes);
        pub->publish(out);
      }
    }

    const auto t1 = SteadyClock::now();
    st.frames += 1u;
    st.has_sample = true;
    st.last_mono = t1;
    st.last_stamp = msg.header.stamp;
    st.proc_ms = std::chrono::duration<double, std::milli>(t_filter - t0).count();
    st.frame_id = out_frame;
    st.stats = stats;

    if (enable_viz_fusion_) {
      const auto tf = edge_perception::RigidTransform::from_extrinsic(
          is_front ? scan_cfg_.front_ext : scan_cfg_.rear_ext);
      st.body_xyz.clear();
      st.body_xyz.reserve(st.sensor_xyz.size());
      const double mx = is_front ? scan_cfg_.front_ext.x : scan_cfg_.rear_ext.x;
      const double my = is_front ? scan_cfg_.front_ext.y : scan_cfg_.rear_ext.y;
      for (const auto& pt : st.sensor_xyz) {
        double bx = 0.0, by = 0.0, bz = 0.0;
        tf.transform(pt.x, pt.y, pt.z, bx, by, bz);
        const double d = std::hypot(bx - mx, by - my);
        if (d < 0.16 || d > 12.0) continue;
        if (bx >= -0.25 && bx <= 0.25 && by >= -0.18 && by <= 0.18 && bz <= 0.42) continue;
        if (bz < -0.15 || bz > 2.75) continue;
        st.body_xyz.push_back(edge_perception::Vec3f{
            static_cast<float>(bx), static_cast<float>(by), static_cast<float>(bz)});
      }
      const double now_s = std::chrono::duration<double>(t1.time_since_epoch()).count();
      if (stationary_) {
        if (is_front) {
          front_body_voxels_.merge(st.body_xyz, now_s);
          front_sensor_voxels_.merge(st.sensor_xyz, now_s);
        } else {
          rear_body_voxels_.merge(st.body_xyz, now_s);
        }
      }
    }

    // Trigger low-latency /scan + map update on primary front LiDAR sweep, gated by scan_publish_hz_.
    if (enable_scan_fusion_ && is_front) {
      const double min_scan_dt = 0.88 / std::max(1.0, scan_publish_hz_);
      if (!has_emitted_fused_scan_ || elapsed_s(last_fused_scan_emit_mono_, t1) >= min_scan_dt) {
        emit_fused_scan(t1);
      }
    }
  }

  void on_depth(const sensor_msgs::msg::Image& msg) {
    const auto now = SteadyClock::now();
    if (depth_has_sample_ && elapsed_s(depth_last_mono_, now) < 0.08) {
      return;
    }
    std::vector<float> raw_depth_ranges;
    depth_sectors_ = edge_perception::project_depth_image_to_scan(
        std::span<const uint8_t>(msg.data.data(), msg.data.size()),
        msg.width, msg.height, msg.step, msg.encoding, scan_cfg_, raw_depth_ranges);
    const double mono_s = std::chrono::duration<double>(now.time_since_epoch()).count();
    depth_stabilizer_.stabilize(raw_depth_ranges, mono_s, stationary_, depth_scan_ranges_);
    if (enable_viz_fusion_ && (!depth_viz_has_sample_ || elapsed_s(depth_viz_last_mono_, now) >= 0.18)) {
      depth_raw_bytes_ = msg.data;
      depth_raw_w_ = static_cast<int>(msg.width);
      depth_raw_h_ = static_cast<int>(msg.height);
      depth_raw_step_ = static_cast<int>(msg.step);
      depth_raw_encoding_ = msg.encoding;
      const edge_perception::Extrinsic6D cam_mount{0.17, 0.0, 0.40, 0.0, 0.0, 0.0};
      edge_perception::backproject_depth_image_3d_cpp(
          std::span<const uint8_t>(depth_raw_bytes_.data(), depth_raw_bytes_.size()),
          depth_raw_w_, depth_raw_h_, depth_raw_step_, depth_raw_encoding_,
          cam_mount, 650u, depth_preview_3d_);
      if (stationary_) {
        depth_body_voxels_.merge(depth_preview_3d_, mono_s);
      }
      depth_viz_last_mono_ = now;
      depth_viz_has_sample_ = true;
    }
    depth_has_sample_ = true;
    depth_last_mono_ = now;
    depth_last_stamp_ = msg.header.stamp;
  }

  void on_rgb(const sensor_msgs::msg::Image& msg) {
    const auto now = SteadyClock::now();
    if (rgb_has_sample_ && elapsed_s(rgb_last_mono_, now) < 0.18) {
      return;
    }
    rgb_raw_bytes_ = msg.data;
    rgb_raw_w_ = static_cast<int>(msg.width);
    rgb_raw_h_ = static_cast<int>(msg.height);
    rgb_raw_step_ = static_cast<int>(msg.step);
    rgb_raw_encoding_ = msg.encoding;
    rgb_last_stamp_ = msg.header.stamp;
    rgb_last_mono_ = now;
    rgb_has_sample_ = true;
  }

  void on_camera_info(const sensor_msgs::msg::CameraInfo& msg) {
    if (msg.width == 0u || msg.height == 0u || msg.k[0] <= 1.0 || msg.k[4] <= 1.0) {
      return;
    }
    edge_perception::CameraIntrinsicsCpp ci;
    ci.valid = true;
    ci.width = static_cast<int>(msg.width);
    ci.height = static_cast<int>(msg.height);
    ci.fx = msg.k[0];
    ci.fy = msg.k[4];
    ci.cx = msg.k[2];
    ci.cy = msg.k[5];
    ci.d_count = std::min<std::size_t>(5u, msg.d.size());
    for (std::size_t i = 0u; i < ci.d_count; ++i) {
      ci.d[i] = std::isfinite(msg.d[i]) ? msg.d[i] : 0.0;
    }
    ci.source = "camera_info";
    camera_info_ = ci;
  }

  void refresh_active_calibration(bool force = false) {
    const auto now = SteadyClock::now();
    if (!force && cal_checked_ && elapsed_s(cal_last_check_mono_, now) < 2.0) {
      return;
    }
    cal_last_check_mono_ = now;
    cal_checked_ = true;
    if (active_calibration_path_.empty()) {
      active_cal_ = {};
      return;
    }
    std::error_code ec;
    const auto ftime = std::filesystem::last_write_time(active_calibration_path_, ec);
    if (ec) {
      active_cal_ = {};
      cal_has_mtime_ = false;
      return;
    }
    if (!force && cal_has_mtime_ && ftime == cal_mtime_) {
      return;
    }
    cal_mtime_ = ftime;
    cal_has_mtime_ = true;
    active_cal_ = edge_perception::load_active_calibration_file(active_calibration_path_);
  }

  void publish_viz_preview() {
    if (!viz_preview_pub_) {
      return;
    }
    const auto t0 = SteadyClock::now();
    refresh_active_calibration(false);

    const bool front_fresh = front_stream_.has_sample && elapsed_s(front_stream_.last_mono, t0) <= 2.5;
    const bool rear_fresh = rear_stream_.has_sample && elapsed_s(rear_stream_.last_mono, t0) <= 2.5;
    const bool depth_fresh = depth_has_sample_ && elapsed_s(depth_last_mono_, t0) <= 2.5;
    const bool rgb_fresh = rgb_has_sample_ && elapsed_s(rgb_last_mono_, t0) <= 2.5;

    std::vector<edge_perception::Vec3f> front_pts;
    std::vector<edge_perception::Vec3f> rear_pts;
    if (front_fresh) {
      if (stationary_ && front_body_voxels_.size() > 0u) {
        front_body_voxels_.select(4200u, front_pts);
      } else {
        const auto& src = front_stream_.body_xyz;
        const std::size_t n = std::min<std::size_t>(src.size(), 4200u);
        front_pts.assign(src.begin(), src.begin() + static_cast<std::ptrdiff_t>(n));
      }
    }
    if (rear_fresh) {
      if (stationary_ && rear_body_voxels_.size() > 0u) {
        rear_body_voxels_.select(2200u, rear_pts);
      } else {
        const auto& src = rear_stream_.body_xyz;
        const std::size_t n = std::min<std::size_t>(src.size(), 2200u);
        rear_pts.assign(src.begin(), src.begin() + static_cast<std::ptrdiff_t>(n));
      }
    }

    std::vector<edge_perception::Vec3f> depth_pts;
    if (depth_fresh) {
      if (stationary_ && depth_body_voxels_.size() > 0u) {
        depth_body_voxels_.select(650u, depth_pts);
      } else {
        depth_pts = depth_preview_3d_;
      }
    }

    std::vector<edge_perception::TaggedPoint3f> tagged;
    tagged.reserve(front_pts.size() + rear_pts.size() + depth_pts.size());
    for (const auto& p : front_pts) tagged.push_back(edge_perception::TaggedPoint3f{p.x, p.y, p.z, 0u});
    for (const auto& p : rear_pts) tagged.push_back(edge_perception::TaggedPoint3f{p.x, p.y, p.z, 1u});
    for (const auto& p : depth_pts) tagged.push_back(edge_perception::TaggedPoint3f{p.x, p.y, p.z, 2u});
    const std::string cloud_b64 = edge_perception::encode_tagged_points_3d_i16_b64_cpp(tagged);

    edge_perception::RgbPreviewBmpCpp rgb_bmp;
    std::string rgb_stamp_str;
    if (rgb_fresh) {
      rgb_bmp = edge_perception::encode_rgb_preview_bmp_cpp(
          std::span<const uint8_t>(rgb_raw_bytes_.data(), rgb_raw_bytes_.size()),
          rgb_raw_w_, rgb_raw_h_, rgb_raw_step_, rgb_raw_encoding_, 160, 120);
      const int64_t ns = is_nonzero_stamp(rgb_last_stamp_)
                             ? (static_cast<int64_t>(rgb_last_stamp_.sec) * 1000000000LL +
                                static_cast<int64_t>(rgb_last_stamp_.nanosec))
                             : std::chrono::duration_cast<std::chrono::nanoseconds>(
                                   std::chrono::system_clock::now().time_since_epoch())
                                   .count();
      rgb_stamp_str = std::to_string(std::max<int64_t>(1LL, ns));
    }

    edge_perception::CalibratedRgbCloudCpp cal_cloud;
    if (rgb_fresh && front_fresh && active_cal_.valid) {
      const auto& intr = active_cal_.camera_intrinsics.valid ? active_cal_.camera_intrinsics : camera_info_;
      if (intr.valid) {
        std::vector<edge_perception::Vec3f> sensor_pts;
        if (stationary_ && front_sensor_voxels_.size() > 0u) {
          front_sensor_voxels_.select(4800u, sensor_pts);
        } else {
          sensor_pts = front_stream_.sensor_xyz;
        }
        const auto body_from_lidar = edge_perception::RigidTransform::from_extrinsic(scan_cfg_.front_ext);
        cal_cloud = edge_perception::project_calibrated_lidar_to_rgb_cpp(
            sensor_pts,
            std::span<const uint8_t>(rgb_raw_bytes_.data(), rgb_raw_bytes_.size()),
            rgb_raw_w_, rgb_raw_h_, rgb_raw_step_, rgb_raw_encoding_,
            intr, active_cal_.front_cam_from_lidar, body_from_lidar,
            depth_fresh ? std::span<const uint8_t>(depth_raw_bytes_.data(), depth_raw_bytes_.size())
                        : std::span<const uint8_t>{},
            depth_fresh ? depth_raw_w_ : 0,
            depth_fresh ? depth_raw_h_ : 0,
            depth_fresh ? depth_raw_step_ : 0,
            depth_fresh ? std::string_view(depth_raw_encoding_) : std::string_view{},
            0u, 2400u);
      }
    }

    const double proc_ms = std::chrono::duration<double, std::milli>(SteadyClock::now() - t0).count();
    std::ostringstream oss;
    oss << "{\"schema_version\":1,\"engine\":\"cpp_O3\",\"plugin_version\":\"" << json_escape(plugin_version_)
        << "\",\"proc_ms\":" << fmt_num(proc_ms, 2)
        << ",\"stationary\":" << (stationary_ ? "true" : "false")
        << ",\"body_frame\":\"" << json_escape(base_frame_) << "\""
        << ",\"front_fresh\":" << (front_fresh ? "true" : "false")
        << ",\"rear_fresh\":" << (rear_fresh ? "true" : "false")
        << ",\"rgb_fresh\":" << (rgb_fresh ? "true" : "false")
        << ",\"depth_fresh\":" << (depth_fresh ? "true" : "false")
        << ",\"front_topic\":\"" << json_escape(front_cloud_topic_) << "\""
        << ",\"rear_topic\":\"" << json_escape(rear_cloud_topic_) << "\""
        << ",\"rgb_topic\":\"" << json_escape(rgb_topic_) << "\""
        << ",\"depth_topic\":\"" << json_escape(depth_topic_) << "\""
        << ",\"d435_sectors_m\":{\"left\":"
        << (depth_fresh && depth_sectors_.left ? fmt_num(*depth_sectors_.left, 2) : "null")
        << ",\"center\":"
        << (depth_fresh && depth_sectors_.center ? fmt_num(*depth_sectors_.center, 2) : "null")
        << ",\"right\":"
        << (depth_fresh && depth_sectors_.right ? fmt_num(*depth_sectors_.right, 2) : "null")
        << "}"
        << ",\"cloud_3d_b64\":\"" << cloud_b64 << "\""
        << ",\"cloud_3d\":[";
    bool first_pt = true;
    auto emit_preview_pts = [&](const std::vector<edge_perception::Vec3f>& pts, std::size_t cap, int src) {
      const std::size_t n = std::min(pts.size(), cap);
      const std::size_t step = n > 0u ? std::max<std::size_t>(1u, pts.size() / n) : 1u;
      std::size_t emitted = 0u;
      for (std::size_t i = 0u; i < pts.size() && emitted < n; i += step, ++emitted) {
        if (!first_pt) oss << ",";
        oss << "[" << fmt_num(pts[i].x, 3) << "," << fmt_num(pts[i].y, 3) << "," << fmt_num(pts[i].z, 3) << "," << src << "]";
        first_pt = false;
      }
    };
    emit_preview_pts(front_pts, 220u, 0);
    emit_preview_pts(rear_pts, 140u, 1);
    emit_preview_pts(depth_pts, 120u, 2);
    oss << "]";

    if (rgb_bmp.valid) {
      oss << ",\"rgb_preview\":{\"width\":" << rgb_bmp.width
          << ",\"height\":" << rgb_bmp.height
          << ",\"source_width\":" << rgb_bmp.source_width
          << ",\"source_height\":" << rgb_bmp.source_height
          << ",\"stamp_ns\":\"" << rgb_stamp_str << "\""
          << ",\"topic\":\"" << json_escape(rgb_topic_) << "\""
          << ",\"bmp_base64\":\"" << rgb_bmp.bmp_base64 << "\"}";
    } else {
      oss << ",\"rgb_preview\":null";
    }

    if (cal_cloud.valid && rgb_bmp.valid) {
      oss << ",\"colored_lidar_cloud\":{\"count\":" << cal_cloud.count
          << ",\"xyz_mm_b64\":\"" << cal_cloud.xyz_mm_b64 << "\""
          << ",\"rgb8_b64\":\"" << cal_cloud.rgb8_b64 << "\""
          << ",\"lidar_id_b64\":\"" << cal_cloud.lidar_id_b64 << "\""
          << ",\"pixel_uv_b64\":\"" << cal_cloud.pixel_uv_b64 << "\""
          << ",\"depth_gated\":" << (cal_cloud.depth_gated ? "true" : "false")
          << ",\"intrinsics_source\":\"" << json_escape(cal_cloud.intrinsics_source) << "\""
          << ",\"source_id\":\"lidar_camera_rgb\""
          << ",\"topic\":\"" << json_escape(front_cloud_topic_) << "\""
          << ",\"image_topic\":\"" << json_escape(rgb_topic_) << "\""
          << ",\"source_frame\":\"" << json_escape(active_cal_.front_child_frame) << "\""
          << ",\"frame\":\"" << json_escape(base_frame_) << "\""
          << ",\"stamp_ns\":\"" << rgb_stamp_str << "\""
          << ",\"registration\":\"calibrated_extrinsic\""
          << ",\"calibration_revision\":\"" << json_escape(active_cal_.revision) << "\""
          << ",\"calibration_history_count\":" << active_cal_.history_count
          << "}";
    } else {
      oss << ",\"colored_lidar_cloud\":null";
    }
    // SDD-080: Compact RLE local occupancy grid (~2-6 KB) + C++20 local avoidance summary inside SHM.
    {
      const auto& gdata = grid_->data();
      const std::string rle = edge_perception::encode_occupancy_rle_json_cpp(
          std::span<const int8_t>(gdata.data(), gdata.size()));
      const double map_stamp_s = mapped_stamp_.has_value() ? stamp_seconds(*mapped_stamp_) : 0.0;
      oss << ",\"local_grid\":{\"frame\":\"" << json_escape(odom_frame_)
          << "\",\"width\":" << grid_->size()
          << ",\"height\":" << grid_->size()
          << ",\"resolution\":" << fmt_num(grid_->resolution(), 4)
          << ",\"origin_x\":" << fmt_num(grid_->origin_x(), 4)
          << ",\"origin_y\":" << fmt_num(grid_->origin_y(), 4)
          << ",\"origin_yaw\":0.0"
          << ",\"stamp_s\":" << fmt_num(map_stamp_s, 6)
          << ",\"cells_rle\":" << rle << "}";
      oss << ",\"local_avoidance\":{\"action\":\"" << json_escape(last_avoidance_.action)
          << "\",\"reason\":\"" << json_escape(last_avoidance_.reason)
          << "\",\"nearest_obstacle_m\":"
          << (last_avoidance_.has_nearest ? fmt_num(last_avoidance_.nearest_obstacle_m, 3) : "null")
          << ",\"min_ttc_s\":"
          << (last_avoidance_.has_min_ttc ? fmt_num(last_avoidance_.min_ttc_s, 2) : "null")
          << ",\"active_count\":" << last_avoidance_.active_count
          << ",\"dynamic_count\":" << last_avoidance_.dynamic_count
          << ",\"static_count\":" << last_avoidance_.static_count
          << ",\"drop_off_detected\":" << (last_avoidance_.drop_off_detected ? "true" : "false")
          << ",\"tracker_proc_us\":" << fmt_num(last_tracker_proc_us_, 1)
          << ",\"persist_to_global_map\":false}";
    }
    oss << "}";

    const std::string payload_str = oss.str();
    ++viz_seq_;
    std_msgs::msg::String out_msg;
    if (!viz_shm_path_.empty()) {
      const std::string tmp_path = viz_shm_path_ + ".tmp";
      std::ofstream ofs(tmp_path, std::ios::binary | std::ios::trunc);
      if (ofs.is_open()) {
        ofs.write(payload_str.data(), static_cast<std::streamsize>(payload_str.size()));
        ofs.close();
        std::error_code ec;
        std::filesystem::permissions(
            tmp_path,
            std::filesystem::perms::owner_read | std::filesystem::perms::owner_write |
                std::filesystem::perms::group_read | std::filesystem::perms::others_read,
            ec);
        std::filesystem::rename(tmp_path, viz_shm_path_, ec);
        if (!ec) {
          std::ostringstream ptr;
          ptr << "{\"schema_version\":1,\"transport\":\"shm\",\"shm_path\":\""
              << json_escape(viz_shm_path_) << "\",\"seq\":" << viz_seq_
              << ",\"bytes\":" << payload_str.size()
              << ",\"plugin_version\":\"" << json_escape(plugin_version_) << "\""
              << ",\"proc_ms\":" << fmt_num(proc_ms, 2) << "}";
          out_msg.data = ptr.str();
          viz_preview_pub_->publish(out_msg);
          return;
        }
      }
    }
    out_msg.data = payload_str;
    viz_preview_pub_->publish(out_msg);
  }

  void on_scan_fallback_timer() {
    const auto now = SteadyClock::now();
    // When front Mid-360 is fresh, on_cloud(true) already drives 10 Hz fusion with <1 ms latency.
    const bool front_live = front_stream_.has_sample && elapsed_s(front_stream_.last_mono, now) <= 0.35;
    if (front_live) {
      return;
    }
    emit_fused_scan(now);
  }

  void emit_fused_scan(SteadyClock::time_point now) {
    if (!scan_pub_) {
      return;
    }
    const bool front_fresh =
        front_stream_.has_sample && elapsed_s(front_stream_.last_mono, now) <= 0.6;
    const bool rear_fresh =
        rear_stream_.has_sample && elapsed_s(rear_stream_.last_mono, now) <= 0.6;
    const bool depth_fresh =
        depth_has_sample_ && elapsed_s(depth_last_mono_, now) <= 1.2;

    const auto t0 = SteadyClock::now();
    std::vector<float> raw_fused;
    if (!edge_perception::fuse_dual_mid360_and_depth_to_scan(
            front_stream_.sensor_xyz, front_fresh,
            rear_stream_.sensor_xyz, rear_fresh,
            depth_scan_ranges_, depth_fresh,
            scan_cfg_, raw_fused)) {
      return;
    }
    const double mono_s = std::chrono::duration<double>(now.time_since_epoch()).count();
    std::vector<float> fused;
    scan_stabilizer_.stabilize(raw_fused, mono_s, stationary_, scan_cfg_.range_min, scan_cfg_.range_max, fused);
    const auto t1 = SteadyClock::now();
    last_scan_proc_us_ = std::chrono::duration<double, std::micro>(t1 - t0).count();

    builtin_interfaces::msg::Time chosen_stamp{};
    if (front_fresh && is_nonzero_stamp(front_stream_.last_stamp)) {
      chosen_stamp = front_stream_.last_stamp;
    } else if (rear_fresh && is_nonzero_stamp(rear_stream_.last_stamp)) {
      chosen_stamp = rear_stream_.last_stamp;
    } else if (depth_fresh && is_nonzero_stamp(depth_last_stamp_)) {
      chosen_stamp = depth_last_stamp_;
    }
    if (!is_nonzero_stamp(chosen_stamp)) {
      chosen_stamp = has_last_odom_stamp_
                         ? last_odom_stamp_
                         : static_cast<builtin_interfaces::msg::Time>(this->now());
    } else if (has_last_odom_stamp_ &&
               std::abs(stamp_seconds(chosen_stamp) - stamp_seconds(last_odom_stamp_)) > 1.0) {
      chosen_stamp = last_odom_stamp_;
    }

    sensor_msgs::msg::LaserScan scan;
    scan.header.stamp = chosen_stamp;
    scan.header.frame_id = laser_frame_;
    scan.angle_min = static_cast<float>(-edge_perception::kPi);
    scan.angle_increment =
        static_cast<float>((2.0 * edge_perception::kPi) / static_cast<double>(scan_cfg_.num_bins));
    scan.angle_max = static_cast<float>(edge_perception::kPi) - scan.angle_increment;
    scan.range_min = scan_cfg_.range_min;
    scan.range_max = scan_cfg_.range_max;
    scan.ranges = std::move(fused);

    scan_pub_->publish(scan);
    has_emitted_fused_scan_ = true;
    last_fused_scan_emit_mono_ = now;
    // SDD-080: 10 Hz zero-copy C++20 local dynamic obstacle tracking & forward drop-off detection (<0.2 ms)
    if (enable_local_obstacle_tracker_) {
      update_local_obstacles(scan, mono_s, front_fresh);
    }
    // Feed fused scan directly into local occupancy mapper without DDS loopback overhead.
    const double scan_t = stamp_seconds(scan.header.stamp);
    if (!last_scan_stamp_s_.has_value() || scan_t > *last_scan_stamp_s_) {
      on_scan(scan);
      process_scans();
    }
  }

  void update_local_obstacles(const sensor_msgs::msg::LaserScan& scan, double mono_s, bool front_fresh) {
    const auto t0 = SteadyClock::now();
    const double scan_t = stamp_seconds(scan.header.stamp);
    const auto br = fuser_.interpolate_pose(scan_t);
    const bool matched = (br.status == edge_perception::WheelGyroFuser::BracketStatus::kMatched);
    const double rx = matched ? br.pose.x : last_pose_x_;
    const double ry = matched ? br.pose.y : last_pose_y_;
    const double ryaw = matched ? br.pose.yaw : last_pose_yaw_;

    const auto& tracks = local_tracker_.update_from_scan(
        std::span<const float>(scan.ranges.data(), scan.ranges.size()),
        static_cast<double>(scan.angle_min),
        static_cast<double>(scan.angle_increment),
        static_cast<double>(scan.range_min),
        static_cast<double>(scan.range_max),
        rx, ry, ryaw, mono_s);

    std::vector<edge_perception::LocalObstacleTrackCpp> combined = tracks;
    if (front_fresh && !front_stream_.body_xyz.empty()) {
      edge_perception::LocalObstacleTrackCpp drop;
      if (edge_perception::detect_forward_drop_off_cpp(
              std::span<const edge_perception::Vec3f>(front_stream_.body_xyz.data(), front_stream_.body_xyz.size()),
              rx, ry, ryaw, mono_s, drop)) {
        combined.push_back(std::move(drop));
      }
    }
    last_avoidance_ = edge_perception::evaluate_local_avoidance_cpp(
        std::span<const edge_perception::LocalObstacleTrackCpp>(combined.data(), combined.size()),
        rx, ry, ryaw, last_odom_vx_);
    last_tracker_proc_us_ = std::chrono::duration<double, std::micro>(SteadyClock::now() - t0).count();

    if (local_obstacles_pub_) {
      std::ostringstream oss;
      oss << "{\"schema_version\":1,\"engine\":\"cpp_O3\",\"frame\":\"" << json_escape(odom_frame_)
          << "\",\"stamp_s\":" << fmt_num(scan_t, 6)
          << ",\"proc_us\":" << fmt_num(last_tracker_proc_us_, 1)
          << ",\"persist_to_global_map\":false"
          << ",\"avoidance\":{\"action\":\"" << json_escape(last_avoidance_.action)
          << "\",\"reason\":\"" << json_escape(last_avoidance_.reason)
          << "\",\"nearest_obstacle_m\":"
          << (last_avoidance_.has_nearest ? fmt_num(last_avoidance_.nearest_obstacle_m, 3) : "null")
          << ",\"min_ttc_s\":"
          << (last_avoidance_.has_min_ttc ? fmt_num(last_avoidance_.min_ttc_s, 2) : "null")
          << ",\"active_count\":" << last_avoidance_.active_count
          << ",\"dynamic_count\":" << last_avoidance_.dynamic_count
          << ",\"static_count\":" << last_avoidance_.static_count
          << ",\"drop_off_detected\":" << (last_avoidance_.drop_off_detected ? "true" : "false")
          << "},\"obstacles\":[";
      const std::size_t cap = std::min<std::size_t>(combined.size(), 24u);
      for (std::size_t i = 0u; i < cap; ++i) {
        if (i > 0u) oss << ",";
        const auto& o = combined[i];
        oss << "{\"track_id\":\"trk-" << o.track_id
            << "\",\"category\":\"" << json_escape(o.category)
            << "\",\"x_m\":" << fmt_num(o.x_m, 3)
            << ",\"y_m\":" << fmt_num(o.y_m, 3)
            << ",\"radius_m\":" << fmt_num(o.radius_m, 3)
            << ",\"vx_mps\":" << fmt_num(o.vx_mps, 3)
            << ",\"vy_mps\":" << fmt_num(o.vy_mps, 3)
            << ",\"dynamic\":" << (o.dynamic ? "true" : "false")
            << ",\"risk\":" << fmt_num(o.risk, 2)
            << ",\"preferred_action\":\"" << json_escape(o.preferred_action) << "\"}";
      }
      oss << "]}";
      std_msgs::msg::String msg;
      msg.data = oss.str();
      local_obstacles_pub_->publish(msg);
    }
  }

  void on_scan(const sensor_msgs::msg::LaserScan& msg) {
    const double t = stamp_seconds(msg.header.stamp);
    if (future_stamp(t)) {
      ++dropped_scans_;
      scan_reason_ = "scan ahead of simulation clock";
      return;
    }
    if (msg.header.frame_id != laser_frame_ || msg.ranges.empty() ||
        !std::isfinite(msg.angle_min) || !std::isfinite(msg.angle_increment) ||
        !std::isfinite(msg.range_min) || !std::isfinite(msg.range_max) ||
        msg.angle_increment == 0.0f || msg.range_min < 0.0f || msg.range_min >= msg.range_max ||
        (last_scan_stamp_s_.has_value() && t <= *last_scan_stamp_s_)) {
      ++dropped_scans_;
      scan_reason_ = "invalid frame, ranges or repeated scan stamp";
      return;
    }
    last_scan_stamp_s_ = t;
    if (pending_scans_.size() >= 10u) {
      pending_scans_.pop_front();
      ++dropped_scans_;
    }
    pending_scans_.push_back(PendingScan{SteadyClock::now(), msg});
  }

  void process_scans() {
    const auto now = SteadyClock::now();
    while (!pending_scans_.empty()) {
      const auto& front = pending_scans_.front();
      const double t = stamp_seconds(front.msg.header.stamp);
      if (elapsed_s(front.arrival, now) > 0.5) {
        ++dropped_scans_;
        scan_reason_ = "no matching recent pose";
        pending_scans_.pop_front();
        continue;
      }
      const auto br = fuser_.interpolate_pose(t);
      if (br.status == edge_perception::WheelGyroFuser::BracketStatus::kWaitForNewerPose) {
        return;
      }
      if (br.status == edge_perception::WheelGyroFuser::BracketStatus::kTooOld) {
        ++dropped_scans_;
        scan_reason_ = "no matching recent pose";
        pending_scans_.pop_front();
        continue;
      }
      if (br.status == edge_perception::WheelGyroFuser::BracketStatus::kPoseGapExceeded) {
        ++dropped_scans_;
        scan_reason_ = "pose gap exceeds 150 ms";
        pending_scans_.pop_front();
        continue;
      }

      const auto msg = std::move(pending_scans_.front().msg);
      pending_scans_.pop_front();

      const auto t0 = SteadyClock::now();
      if (rolling_grid_) {
        grid_->recenter_if_needed(br.pose.x, br.pose.y);
      }
      edge_perception::ScanInput input{
          t,
          static_cast<double>(msg.angle_min),
          static_cast<double>(msg.angle_increment),
          msg.range_min,
          msg.range_max,
          std::span<const float>(msg.ranges.data(), msg.ranges.size()),
      };
      if (!grid_->integrate(input, br.pose, mount_, clear_infinite_)) {
        ++dropped_scans_;
        scan_reason_ = "no grid evidence from scan";
        continue;
      }
      const auto t1 = SteadyClock::now();
      last_map_proc_us_ = std::chrono::duration<double, std::micro>(t1 - t0).count();
      ++matched_scans_;
      scan_reason_ = "scan integrated";
      mapped_stamp_ = msg.header.stamp;
    }
  }

  void publish_grid(const builtin_interfaces::msg::Time& stamp) {
    if (!map_epoch_.has_value()) map_epoch_ = stamp;
    nav_msgs::msg::OccupancyGrid m;
    m.header.frame_id = odom_frame_;
    m.header.stamp = stamp;
    m.info.map_load_time = *map_epoch_;
    m.info.width = static_cast<uint32_t>(grid_->size());
    m.info.height = static_cast<uint32_t>(grid_->size());
    m.info.resolution = static_cast<float>(grid_->resolution());
    m.info.origin.position.x = grid_->origin_x();
    m.info.origin.position.y = grid_->origin_y();
    m.info.origin.orientation.w = 1.0;
    m.data = grid_->data();
    map_pub_->publish(m);
  }

  void publish_map_if_updated() {
    if (mapped_stamp_.has_value() &&
        (!published_map_stamp_.has_value() || !same_stamp(*mapped_stamp_, *published_map_stamp_))) {
      publish_grid(*mapped_stamp_);
      published_map_stamp_ = mapped_stamp_;
    }
  }

  void publish_summary() {
    const auto now = SteadyClock::now();
    std::string mode = fuser_.mode();
    std::string reason = fuser_.reason();
    if (has_odom_ && elapsed_s(last_odom_mono_, now) > 1.0) {
      mode = "stale_odom";
      reason = "wheel odometry timed out";
    }
    publish_map_if_updated();

    const bool front_live = front_stream_.has_sample && elapsed_s(front_stream_.last_mono, now) <= 1.5;
    const bool rear_live = rear_stream_.has_sample && elapsed_s(rear_stream_.last_mono, now) <= 1.5;
    const bool depth_live = depth_has_sample_ && elapsed_s(depth_last_mono_, now) <= 1.8;

    std::ostringstream oss;
    oss << "{"
        << "\"engine\":\"cpp_O3\","
        << "\"plugin_version\":\"" << json_escape(plugin_version_) << "\","
        << "\"mode\":\"" << json_escape(mode) << "\","
        << "\"pose_mode\":\"" << (external_pose_ ? "external" : "wheel_imu") << "\","
        << "\"external_preserve_frame_on_gap\":" << (external_preserve_frame_on_gap_ ? "true," : "false,")
        << "\"reason\":\"" << json_escape(reason) << "\","
        << "\"matched_scans\":" << matched_scans_ << ","
        << "\"dropped_scans\":" << dropped_scans_ << ","
        << "\"scan_reason\":\"" << json_escape(scan_reason_) << "\","
        << "\"occupied_cells\":" << grid_->occupied_cells() << ","
        << "\"free_cells\":" << grid_->free_cells() << ","
        << "\"odom_frame\":\"" << json_escape(odom_frame_) << "\","
        << "\"base_frame\":\"" << json_escape(base_frame_) << "\","
        << "\"laser_frame\":\"" << json_escape(laser_frame_) << "\","
        << "\"imu_frame\":\"" << json_escape(imu_frame_) << "\","
        << "\"rolling_grid\":" << (rolling_grid_ ? "true" : "false") << ","
        << "\"grid_origin\":[" << fmt_num(grid_->origin_x(), 3) << "," << fmt_num(grid_->origin_y(), 3) << "],"
        << "\"mount\":{\"x\":" << fmt_num(mount_.x, 4) << ",\"y\":" << fmt_num(mount_.y, 4)
        << ",\"yaw\":" << fmt_num(mount_.yaw, 4) << "},"
        << "\"map_publish_hz\":" << fmt_num(map_publish_hz_, 1) << ","
        << "\"map_proc_us\":" << fmt_num(last_map_proc_us_, 1) << ","
        << "\"scan_proc_us\":" << fmt_num(last_scan_proc_us_, 1) << ","
        << "\"stationary\":" << (stationary_ ? "true" : "false") << ","
        << "\"scan_fusion_enabled\":" << (enable_scan_fusion_ ? "true" : "false") << ","
        << "\"active_scan_sources\":[";
    bool first_src = true;
    auto add_src = [&](const char* name) {
      if (!first_src) {
        oss << ",";
      }
      oss << "\"" << name << "\"";
      first_src = false;
    };
    if (enable_scan_fusion_) {
      if (front_live) add_src("front_mid360");
      if (rear_live) add_src("rear_mid360");
      if (depth_live) add_src("d435_depth");
    }
    oss << "],\"d435_sectors_m\":{\"left\":"
        << (depth_live && depth_sectors_.left ? fmt_num(*depth_sectors_.left, 2) : "null")
        << ",\"center\":"
        << (depth_live && depth_sectors_.center ? fmt_num(*depth_sectors_.center, 2) : "null")
        << ",\"right\":"
        << (depth_live && depth_sectors_.right ? fmt_num(*depth_sectors_.right, 2) : "null")
        << "}}";

    std_msgs::msg::String msg;
    msg.data = oss.str();
    status_pub_->publish(msg);
  }

  void publish_lidar_quality() {
    if (!lidar_quality_pub_) {
      return;
    }
    const auto now = SteadyClock::now();
    const bool front_fresh = front_stream_.has_sample && elapsed_s(front_stream_.last_mono, now) <= 1.5;
    const bool rear_fresh = rear_stream_.has_sample && elapsed_s(rear_stream_.last_mono, now) <= 1.5;
    const bool fast_livo2_ready = front_fresh && front_stream_.stats.clean >= 500u;

    auto write_stream = [&](std::ostringstream& oss, const char* role, const CloudStreamState& st, bool fresh) {
      const double ratio =
          static_cast<double>(st.stats.clean) / static_cast<double>(std::max<uint32_t>(1u, st.stats.raw));
      oss << "\"" << role << "\":{"
          << "\"frames\":" << st.frames << ","
          << "\"proc_ms\":" << fmt_num(st.proc_ms, 3) << ","
          << "\"frame_id\":\"" << json_escape(st.frame_id) << "\","
          << "\"raw\":" << st.stats.raw << ","
          << "\"nonfinite_or_zero\":" << st.stats.nonfinite_or_zero << ","
          << "\"tag_rejected\":" << st.stats.tag_rejected << ","
          << "\"range_rejected\":" << st.stats.range_rejected << ","
          << "\"self_box_rejected\":" << st.stats.self_box_rejected << ","
          << "\"outlier_rejected\":" << st.stats.outlier_rejected << ","
          << "\"clean\":" << st.stats.clean << ","
          << "\"clean_ratio\":" << fmt_num(ratio, 4) << ","
          << "\"fresh\":" << (fresh ? "true" : "false")
          << "}";
    };

    std::ostringstream oss;
    oss << "{\"schema_version\":1,\"engine\":\"cpp_O3\",\"source\":\"livox_ros_driver2_filtered\","
        << "\"fast_livo2_ready\":" << (fast_livo2_ready ? "true" : "false") << ",\"streams\":{";
    bool any = false;
    if (front_stream_.has_sample) {
      write_stream(oss, "front", front_stream_, front_fresh);
      any = true;
    }
    if (rear_stream_.has_sample) {
      if (any) {
        oss << ",";
      }
      write_stream(oss, "rear", rear_stream_, rear_fresh);
    }
    oss << "}}";

    std_msgs::msg::String msg;
    msg.data = oss.str();
    lidar_quality_pub_->publish(msg);
  }

  std::string odom_frame_;
  bool external_pose_{false};
  bool external_preserve_frame_on_gap_{false};
  std::string external_sender_;
  std::string base_frame_;
  std::string imu_frame_;
  std::string laser_frame_;
  std::string front_frame_;
  std::string rear_frame_;
  edge_perception::Mount2D mount_{};
  bool clear_infinite_{true};
  bool rolling_grid_{false};
  int grid_cells_{120};
  double resolution_m_{0.10};
  double origin_x_{-6.0};
  double origin_y_{-6.0};
  double map_publish_hz_{1.0};
  bool enable_mid360_filter_{false};
  bool enable_scan_fusion_{false};
  bool enable_depth_fallback_{true};
  bool cloud_reliable_qos_{false};
  bool enable_viz_fusion_{false};
  double scan_publish_hz_{10.0};
  double viz_publish_hz_{5.0};
  double cloud_coalesce_hz_{10.0};
  std::size_t min_full_sweep_points_{1200u};
  std::size_t max_coalesced_points_{24000u};
  bool has_emitted_fused_scan_{false};
  SteadyClock::time_point last_fused_scan_emit_mono_{};
  std::string front_cloud_topic_;
  std::string rear_cloud_topic_;
  std::string rgb_topic_;
  std::string depth_topic_;
  std::string active_calibration_path_;

  edge_perception::Mid360FilterConfig filter_cfg_{};
  edge_perception::Mid360FilterScratch filter_scratch_{};
  edge_perception::ScanFusionConfig scan_cfg_{};
  std::vector<sensor_msgs::msg::PointField> out_fields_;

  std::unique_ptr<edge_perception::RollingOccupancyGrid> grid_;
  edge_perception::WheelGyroFuser fuser_;
  std::deque<PendingScan> pending_scans_;
  std::optional<double> last_clock_s_;
  std::optional<double> last_scan_stamp_s_;
  std::optional<builtin_interfaces::msg::Time> mapped_stamp_;
  std::optional<builtin_interfaces::msg::Time> map_epoch_;
  std::optional<builtin_interfaces::msg::Time> published_map_stamp_;
  bool has_odom_{false};
  SteadyClock::time_point last_odom_mono_{};
  bool has_last_odom_stamp_{false};
  builtin_interfaces::msg::Time last_odom_stamp_{};
  uint64_t matched_scans_{0u};
  uint64_t dropped_scans_{0u};
  std::string scan_reason_{"waiting for scan"};
  double last_map_proc_us_{0.0};
  double last_scan_proc_us_{0.0};

  CloudStreamState front_stream_{};
  CloudStreamState rear_stream_{};
  bool depth_has_sample_{false};
  SteadyClock::time_point depth_last_mono_{};
  builtin_interfaces::msg::Time depth_last_stamp_{};
  std::vector<float> depth_scan_ranges_;
  edge_perception::DepthSectors depth_sectors_{};
  edge_perception::DepthScanStabilizer depth_stabilizer_{360u};
  edge_perception::RosetteScanStabilizer scan_stabilizer_{360u, 6u};
  bool stationary_{false};
  std::optional<edge_perception::Pose2D> stationary_anchor_;

  edge_perception::StationaryVoxelStabilizer front_body_voxels_{0.04, 8.0, 16000u, -0.12, 2.10, 9.0};
  edge_perception::StationaryVoxelStabilizer rear_body_voxels_{0.04, 8.0, 16000u, -0.12, 2.10, 9.0};
  edge_perception::StationaryVoxelStabilizer front_sensor_voxels_{0.04, 8.0, 12000u, -3.5, 3.5, 9.0};
  edge_perception::StationaryVoxelStabilizer depth_body_voxels_{0.035, 6.0, 4000u, -0.10, 2.00, 6.0};
  std::vector<uint8_t> depth_raw_bytes_;
  int depth_raw_w_{0};
  int depth_raw_h_{0};
  int depth_raw_step_{0};
  std::string depth_raw_encoding_;
  bool depth_viz_has_sample_{false};
  SteadyClock::time_point depth_viz_last_mono_{};
  std::vector<edge_perception::Vec3f> depth_preview_3d_;

  std::vector<uint8_t> rgb_raw_bytes_;
  int rgb_raw_w_{0};
  int rgb_raw_h_{0};
  int rgb_raw_step_{0};
  std::string rgb_raw_encoding_;
  bool rgb_has_sample_{false};
  SteadyClock::time_point rgb_last_mono_{};
  builtin_interfaces::msg::Time rgb_last_stamp_{};
  edge_perception::CameraIntrinsicsCpp camera_info_{};
  edge_perception::ActiveCalibrationCpp active_cal_{};
  bool cal_checked_{false};
  SteadyClock::time_point cal_last_check_mono_{};
  bool cal_has_mtime_{false};
  std::filesystem::file_time_type cal_mtime_{};
  bool has_imu_summary_{false};
  SteadyClock::time_point last_imu_summary_mono_{};
  std::string plugin_version_{"edge_perception_cpp@2.2.0"};
  std::string viz_shm_path_;
  uint64_t viz_seq_{0u};
  bool enable_local_obstacle_tracker_{false};
  double last_pose_x_{0.0};
  double last_pose_y_{0.0};
  double last_pose_yaw_{0.0};
  double last_odom_vx_{0.0};
  double last_tracker_proc_us_{0.0};
  edge_perception::LaserClusterTrackerCpp local_tracker_{5.5, 0.28, 3u, 0.65, 0.20, 1.8};
  edge_perception::LocalAvoidanceAdviceCpp last_avoidance_{};

  rclcpp::Publisher<nav_msgs::msg::Odometry>::SharedPtr pose_pub_;
  rclcpp::Publisher<nav_msgs::msg::OccupancyGrid>::SharedPtr map_pub_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr status_pub_;
  rclcpp::Publisher<sensor_msgs::msg::PointCloud2>::SharedPtr front_filtered_pub_;
  rclcpp::Publisher<sensor_msgs::msg::PointCloud2>::SharedPtr rear_filtered_pub_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr lidar_quality_pub_;
  rclcpp::Publisher<sensor_msgs::msg::LaserScan>::SharedPtr scan_pub_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr viz_preview_pub_;
  rclcpp::Publisher<sensor_msgs::msg::Imu>::SharedPtr imu_summary_pub_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr local_obstacles_pub_;

  rclcpp::Subscription<sensor_msgs::msg::Imu>::SharedPtr imu_sub_;
  rclcpp::Subscription<nav_msgs::msg::Odometry>::SharedPtr odom_sub_;
  rclcpp::Subscription<sensor_msgs::msg::LaserScan>::SharedPtr scan_sub_;
  rclcpp::Subscription<rosgraph_msgs::msg::Clock>::SharedPtr clock_sub_;
  rclcpp::Subscription<sensor_msgs::msg::PointCloud2>::SharedPtr front_cloud_sub_;
  rclcpp::Subscription<sensor_msgs::msg::PointCloud2>::SharedPtr rear_cloud_sub_;
  rclcpp::Subscription<sensor_msgs::msg::Image>::SharedPtr depth_sub_;
  rclcpp::Subscription<sensor_msgs::msg::Image>::SharedPtr rgb_sub_;
  rclcpp::Subscription<sensor_msgs::msg::CameraInfo>::SharedPtr camera_info_sub_;

  rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr reset_srv_;
  rclcpp::TimerBase::SharedPtr process_timer_;
  rclcpp::TimerBase::SharedPtr scan_fallback_timer_;
  rclcpp::TimerBase::SharedPtr map_timer_;
  rclcpp::TimerBase::SharedPtr summary_timer_;
  rclcpp::TimerBase::SharedPtr viz_timer_;
};

}  // namespace

namespace edge_perception {
std::shared_ptr<rclcpp::Node> make_edge_perception_node(const rclcpp::NodeOptions& options) {
  return std::make_shared<EdgePerceptionNode>(options);
}
}  // namespace edge_perception

#ifndef EDGE_PERCEPTION_LIBRARY_ONLY
int main(int argc, char** argv) {
  rclcpp::init(argc, argv);
  try {
    auto node = std::make_shared<EdgePerceptionNode>();
    rclcpp::spin(node);
  } catch (const std::exception& exc) {
    RCLCPP_FATAL(rclcpp::get_logger("edge_perception"), "fatal startup error: %s", exc.what());
    rclcpp::shutdown();
    return 1;
  }
  rclcpp::shutdown();
  return 0;
}
#endif
