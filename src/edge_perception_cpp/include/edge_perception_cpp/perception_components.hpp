#pragma once

#include <memory>
#include <rclcpp/rclcpp.hpp>

namespace edge_perception {

std::shared_ptr<rclcpp::Node> make_edge_perception_node(
    const rclcpp::NodeOptions& options = rclcpp::NodeOptions());

std::shared_ptr<rclcpp::Node> make_slam_gnss_bridge_node(
    const rclcpp::NodeOptions& options = rclcpp::NodeOptions());

}  // namespace edge_perception
