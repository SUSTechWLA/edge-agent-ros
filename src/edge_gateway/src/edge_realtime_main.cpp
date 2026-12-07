#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <edge_core/core_component.hpp>
#include <edge_gateway/gateway_component.hpp>
#include <edge_perception_cpp/perception_components.hpp>
#include <rclcpp/rclcpp.hpp>

int main(int argc, char** argv) {
  bool enable_perception = true;
  bool enable_gateway = true;
  bool enable_core = true;
  bool use_ipc = true;
  int threads = 3;
  std::string pose_topic = "/edge/perception/pose";
  std::string gateway_cmd_topic;
  std::string gateway_scan_topic;
  std::string core_nav_action;

  for (int i = 1; i < argc; ++i) {
    if (std::strcmp(argv[i], "--no-perception") == 0) {
      enable_perception = false;
    } else if (std::strcmp(argv[i], "--no-gateway") == 0) {
      enable_gateway = false;
    } else if (std::strcmp(argv[i], "--no-core") == 0) {
      enable_core = false;
    } else if (std::strcmp(argv[i], "--no-ipc") == 0) {
      use_ipc = false;
    } else if (std::strcmp(argv[i], "--threads") == 0 && i + 1 < argc) {
      threads = std::max(2, std::atoi(argv[++i]));
    } else if (std::strcmp(argv[i], "--tracking-pose-topic") == 0 && i + 1 < argc) {
      pose_topic = argv[++i];
    } else if (std::strcmp(argv[i], "--gateway-cmd-topic") == 0 && i + 1 < argc) {
      gateway_cmd_topic = argv[++i];
    } else if (std::strcmp(argv[i], "--gateway-scan-topic") == 0 && i + 1 < argc) {
      gateway_scan_topic = argv[++i];
    } else if (std::strcmp(argv[i], "--core-nav-action") == 0 && i + 1 < argc) {
      core_nav_action = argv[++i];
    }
  }

  rclcpp::init(argc, argv);
  try {
    std::shared_ptr<rclcpp::Node> perception_node;
    std::vector<std::shared_ptr<rclcpp::Node>> control_nodes;

    auto base_opts = [&](const std::vector<std::string>& extra_args = {},
                         const std::vector<rclcpp::Parameter>& overrides = {}) {
      rclcpp::NodeOptions opts;
      opts.use_intra_process_comms(use_ipc);
      if (!extra_args.empty()) {
        opts.arguments(extra_args);
      }
      if (!overrides.empty()) {
        opts.parameter_overrides(overrides);
      }
      return opts;
    };

    bool has_wheeled_arg = false;
    for (int i = 1; i < argc; ++i) {
      if (std::strstr(argv[i], "enable_wheeled_adapter") != nullptr) has_wheeled_arg = true;
    }

    if (enable_perception) {
      perception_node = edge_perception::make_edge_perception_node(base_opts());
    }
    if (enable_gateway) {
      std::vector<rclcpp::Parameter> gw_overrides;
      if (!has_wheeled_arg) gw_overrides.emplace_back("enable_wheeled_adapter", true);
      std::vector<std::string> gw_args{"--ros-args", "-r", "/odom:=" + pose_topic};
      if (!gateway_cmd_topic.empty()) {
        gw_args.push_back("-r");
        gw_args.push_back("/cmd_vel:=" + gateway_cmd_topic);
      }
      if (!gateway_scan_topic.empty()) {
        gw_args.push_back("-r");
        gw_args.push_back("/scan:=" + gateway_scan_topic);
      }
      control_nodes.push_back(edge::make_gateway_node(base_opts(gw_args, gw_overrides)));
    }
    if (enable_core) {
      std::vector<std::string> core_args{"--ros-args", "-r", "/odom:=" + pose_topic};
      if (!core_nav_action.empty()) {
        core_args.push_back("-r");
        core_args.push_back("/edge/navigate_to:=" + core_nav_action);
      }
      control_nodes.push_back(edge::make_core_node(base_opts(core_args)));
    }

    const std::size_t total_nodes = (perception_node ? 1u : 0u) + control_nodes.size();
    RCLCPP_INFO(rclcpp::get_logger("edge_realtime"),
                "Unified Orin NX C++20 realtime container active: nodes=%zu ipc=%s static_executors=split(perc+ctrl)",
                total_nodes, use_ipc ? "zero_copy_on" : "off");
    (void)threads;

    if (perception_node && !control_nodes.empty()) {
      rclcpp::executors::StaticSingleThreadedExecutor ctrl_exec;
      for (const auto& n : control_nodes) {
        ctrl_exec.add_node(n);
      }
      std::thread ctrl_thread([&ctrl_exec]() { ctrl_exec.spin(); });

      rclcpp::executors::StaticSingleThreadedExecutor perc_exec;
      perc_exec.add_node(perception_node);
      perc_exec.spin();

      ctrl_exec.cancel();
      if (ctrl_thread.joinable()) {
        ctrl_thread.join();
      }
    } else {
      rclcpp::executors::StaticSingleThreadedExecutor single_exec;
      if (perception_node) single_exec.add_node(perception_node);
      for (const auto& n : control_nodes) single_exec.add_node(n);
      single_exec.spin();
    }
  } catch (const std::exception& exc) {
    RCLCPP_FATAL(rclcpp::get_logger("edge_realtime"), "fatal error: %s", exc.what());
    rclcpp::shutdown();
    return 1;
  }
  rclcpp::shutdown();
  return 0;
}
