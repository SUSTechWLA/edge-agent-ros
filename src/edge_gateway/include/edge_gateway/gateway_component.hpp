#pragma once

#include <memory>
#include <rclcpp/rclcpp.hpp>

namespace edge {

std::shared_ptr<rclcpp::Node> make_gateway_node(
    const rclcpp::NodeOptions& options = rclcpp::NodeOptions());

}  // namespace edge
