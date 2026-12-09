#include "agent_supervisor.hpp"

#include <atomic>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <thread>

namespace {
std::atomic<bool> g_stop{false};
void on_signal(int) { g_stop.store(true); }
}  // namespace

int main(int argc, char** argv) {
  edge_agent::SupervisorConfig cfg;
  if (const char* v = std::getenv("EDGE_AGENT_BIND")) cfg.bind_host = v;
  if (const char* v = std::getenv("EDGE_AGENT_PORT")) cfg.port = std::atoi(v);
  if (const char* v = std::getenv("EDGE_CORE_BRIDGE_URL")) cfg.core_bridge_url = v;
  if (const char* v = std::getenv("EDGE_CONSOLE_PORT"))
    cfg.rtk_frame_url = "http://127.0.0.1:" + std::string(v) + "/api/live-sensor-frame?sensor=rtk";
  if (const char* v = std::getenv("EDGE_RTK_FRAME_URL")) cfg.rtk_frame_url = v;
  if (const char* v = std::getenv("EDGE_TASK_DIR")) cfg.task_dir = v;
  if (const char* v = std::getenv("EDGE_SKILLS_DIR")) cfg.skills_dir = v;
  if (const char* v = std::getenv("EDGE_EXTRA_PLUGIN_DIR")) cfg.tools_dir = v;
  if (const char* v = std::getenv("EDGE_FALLBACK_PLANNER_URL")) cfg.fallback_planner_url = v;

  bool experimental_ack = false;
  if (const char* v = std::getenv("EDGE_EXPERIMENTAL_CPP_SUPERVISOR")) {
    experimental_ack = (std::strcmp(v, "1") == 0);
  }
  for (int i = 1; i < argc; ++i) {
    if (std::strcmp(argv[i], "--experimental") == 0) {
      experimental_ack = true;
      continue;
    }
    if (i + 1 >= argc) break;
    if (std::strcmp(argv[i], "--bind") == 0) { cfg.bind_host = argv[++i]; }
    else if (std::strcmp(argv[i], "--port") == 0) { cfg.port = std::atoi(argv[++i]); }
    else if (std::strcmp(argv[i], "--core-bridge-url") == 0) { cfg.core_bridge_url = argv[++i]; }
    else if (std::strcmp(argv[i], "--task-dir") == 0) { cfg.task_dir = argv[++i]; }
    else if (std::strcmp(argv[i], "--skills-dir") == 0) { cfg.skills_dir = argv[++i]; }
    else if (std::strcmp(argv[i], "--tools-dir") == 0) { cfg.tools_dir = argv[++i]; }
    else if (std::strcmp(argv[i], "--fallback-planner-url") == 0) { cfg.fallback_planner_url = argv[++i]; }
    else if (std::strcmp(argv[i], "--http-workers") == 0) { cfg.http_workers = std::atoi(argv[++i]); }
    else if (std::strcmp(argv[i], "--exec-workers") == 0) { cfg.exec_workers = std::atoi(argv[++i]); }
  }
  if (!experimental_ack) {
    std::cerr << "edge_agent_supervisor is gated behind experimental configuration (SDD-095); "
              << "use scripts/embedded_control_plane.py for production or set EDGE_EXPERIMENTAL_CPP_SUPERVISOR=1\n";
    return 2;
  }

  std::signal(SIGINT, on_signal);
  std::signal(SIGTERM, on_signal);

  try {
    edge_agent::EdgeAgentSupervisor sup(cfg);
    if (!sup.start()) {
      std::cerr << "edge_agent_supervisor failed to bind " << cfg.bind_host << ":" << cfg.port << "\n";
      return 1;
    }
    std::cout << "edge_agent_supervisor (C++20 zero-ROS/zero-Python) listening on http://"
              << cfg.bind_host << ":" << cfg.port << " -> core=" << cfg.core_bridge_url << std::endl;
    while (!g_stop.load()) {
      std::this_thread::sleep_for(std::chrono::milliseconds(100));
    }
    sup.stop();
  } catch (const std::exception& exc) {
    std::cerr << "fatal: " << exc.what() << "\n";
    return 1;
  }
  return 0;
}
