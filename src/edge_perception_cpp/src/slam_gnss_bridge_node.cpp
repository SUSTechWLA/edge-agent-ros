#include <edge_perception_cpp/perception_components.hpp>

#include <stdexcept>

namespace edge_perception {

std::shared_ptr<rclcpp::Node> make_slam_gnss_bridge_node(const rclcpp::NodeOptions&) {
  throw std::invalid_argument(
      "embedded_gnss_provider_retired: select the standalone GNSS provider with --tracking-manifest");
}

}  // namespace edge_perception

#ifndef EDGE_PERCEPTION_LIBRARY_ONLY
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <set>
#include <string>
#include <unistd.h>
#include <vector>

// Compatibility entry point v1.1.0. The SDD-065 strict provider is the sole global
// alignment owner. It consumes the vehicle pose already transformed by SDD-069.
int main(int argc, char** argv) {
  const std::set<std::string> allowed{
      "--tracking-manifest", "--rtk-topic", "--navsatfix-topic", "--perception-status-topic", "--scan-out-topic"};
  std::vector<std::string> command{"python3", "-m", "perception.slam_gnss_bridge",
                                   "--external-scan-fusion", "--min-align-span-m", "1.20"};
  std::set<std::string> seen;
  std::string manifest;
  for (int i = 1; i < argc; ++i) {
    const std::string option(argv[i]);
    if (option == "--version" && argc == 2) {
      std::puts("strict-gnss-launcher 1.1.0");
      return 0;
    }
    if (!allowed.count(option) || !seen.insert(option).second || i + 1 >= argc ||
        !argv[i + 1][0] || argv[i + 1][0] == '-') {
      std::fprintf(stderr, "unsupported_gnss_launch_argument: %s\n", option.c_str());
      return 64;
    }
    std::string value(argv[++i]);
    if (option == "--tracking-manifest") manifest = value;
    command.push_back(option);
    command.push_back(std::move(value));
  }
  std::error_code ec;
  if (manifest.empty() || !std::filesystem::is_regular_file(manifest, ec)) {
    std::fputs("strict_tracking_manifest_required: supply --tracking-manifest PATH\n", stderr);
    return 78;
  }

  std::vector<char*> args;
  for (auto& item : command) args.push_back(item.data());
  args.push_back(nullptr);
  execvp(args.front(), args.data());
  std::fprintf(stderr, "strict_gnss_provider_exec_failed: %s\n", std::strerror(errno));
  return 127;
}
#endif
