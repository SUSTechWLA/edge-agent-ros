#include "agent_supervisor.hpp"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace fs = std::filesystem;

namespace {

int g_failures = 0;

void expect(bool cond, const std::string& msg) {
  if (!cond) {
    std::cerr << "FAIL: " << msg << "\n";
    ++g_failures;
  }
}

int bind_ephemeral_port(int& out_fd) {
  int fd = ::socket(AF_INET, SOCK_STREAM, 0);
  int yes = 1;
  ::setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
  sockaddr_in addr{};
  addr.sin_family = AF_INET;
  addr.sin_port = 0;
  addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
  if (::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0 || ::listen(fd, 32) != 0) {
    ::close(fd);
    out_fd = -1;
    return -1;
  }
  socklen_t len = sizeof(addr);
  ::getsockname(fd, reinterpret_cast<sockaddr*>(&addr), &len);
  out_fd = fd;
  return ntohs(addr.sin_port);
}

class MockToolServer {
 public:
  bool start() {
    port_ = bind_ephemeral_port(listen_fd_);
    if (port_ <= 0) return false;
    running_.store(true);
    worker_ = std::thread([this]() { loop(); });
    return true;
  }

  void stop() {
    if (!running_.exchange(false)) return;
    if (listen_fd_ >= 0) {
      ::shutdown(listen_fd_, SHUT_RDWR);
      ::close(listen_fd_);
      listen_fd_ = -1;
    }
    if (worker_.joinable()) worker_.join();
  }

  ~MockToolServer() { stop(); }

  int port() const { return port_; }

  int count_for(const std::string& path) const {
    std::lock_guard<std::mutex> lk(mu_);
    auto it = post_counts_.find(path);
    return it == post_counts_.end() ? 0 : it->second;
  }

  int total_posts() const {
    std::lock_guard<std::mutex> lk(mu_);
    int s = 0;
    for (const auto& kv : post_counts_) s += kv.second;
    return s;
  }

 private:
  void loop() {
    while (running_.load()) {
      fd_set rfds;
      FD_ZERO(&rfds);
      if (listen_fd_ < 0) break;
      FD_SET(listen_fd_, &rfds);
      timeval tv{0, 100000};
      if (::select(listen_fd_ + 1, &rfds, nullptr, nullptr, &tv) <= 0) continue;
      sockaddr_in cli{};
      socklen_t clen = sizeof(cli);
      int cfd = ::accept(listen_fd_, reinterpret_cast<sockaddr*>(&cli), &clen);
      if (cfd < 0) continue;
      std::string raw;
      char buf[4096];
      while (true) {
        ssize_t n = ::recv(cfd, buf, sizeof(buf), 0);
        if (n <= 0) break;
        raw.append(buf, static_cast<std::size_t>(n));
        auto hdr_end = raw.find("\r\n\r\n");
        if (hdr_end != std::string::npos) {
          std::size_t cl = 0;
          auto pos = raw.find("Content-Length:");
          if (pos != std::string::npos && pos < hdr_end) {
            cl = static_cast<std::size_t>(std::strtoul(raw.c_str() + pos + 15, nullptr, 10));
          }
          if (raw.size() >= hdr_end + 4 + cl) break;
        }
      }
      std::string method, path;
      {
        std::istringstream iss(raw);
        iss >> method >> path;
      }
      std::string body_in;
      auto hdr_end = raw.find("\r\n\r\n");
      if (hdr_end != std::string::npos) body_in = raw.substr(hdr_end + 4);
      if (method == "POST") {
        std::lock_guard<std::mutex> lk(mu_);
        post_counts_[path]++;
      }
      std::string op_id;
      edge::bridge_detail::extract_json_string(body_in, "operation_id", op_id);
      std::string resp_body =
          "{\"state\":\"SUCCEEDED\",\"detail\":\"ok\",\"operation_id\":\"" +
          edge::bridge_detail::json_escape(op_id) + "\"}";
      std::string resp =
          "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " +
          std::to_string(resp_body.size()) + "\r\nConnection: close\r\n\r\n" + resp_body;
      (void)::send(cfd, resp.data(), resp.size(), MSG_NOSIGNAL);
      ::close(cfd);
    }
  }

  int listen_fd_ = -1;
  int port_ = 0;
  std::atomic<bool> running_{false};
  std::thread worker_;
  mutable std::mutex mu_;
  std::map<std::string, int> post_counts_;
};

std::string wait_terminal_state(int sup_port, const std::string& task_id) {
  const std::string base = "http://127.0.0.1:" + std::to_string(sup_port);
  for (int i = 0; i < 60; ++i) {
    auto r = edge_agent::http_request_json("GET", base + "/agent/tasks?id=" + task_id, "", 2);
    if (r.status == 200) {
      std::string st;
      edge::bridge_detail::extract_json_string(r.body, "state", st);
      if (st == "SUCCEEDED" || st == "BLOCKED" || st == "FAILED" || st == "RECOVERY_REQUIRED") {
        return st;
      }
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(30));
  }
  return "TIMEOUT";
}

}  // namespace

int main() {
  MockToolServer provider;
  if (!provider.start()) {
    std::cerr << "Failed to start mock tool provider\n";
    return 1;
  }

  int probe_fd = -1;
  int sup_port = bind_ephemeral_port(probe_fd);
  if (probe_fd >= 0) ::close(probe_fd);

  fs::path tmp = fs::temp_directory_path() / ("edge_sup_adm_" + std::to_string(::getpid()));
  fs::create_directories(tmp / "tasks");
  fs::create_directories(tmp / "tools");

  const std::string pbase = "http://127.0.0.1:" + std::to_string(provider.port());
  auto write_tool = [&](const std::string& id, const std::string& path, const std::string& effect) {
    std::ofstream f(tmp / "tools" / (id + ".json"));
    f << "{\"id\":\"" << id << "\",\"version\":\"1.0.0\",\"effect\":\"" << effect
      << "\",\"endpoint\":\"" << pbase << path << "\"}";
  };
  write_tool("survey_area", "/tool/survey_area", "actuate");
  write_tool("relocalize_outdoor_pose", "/tool/relocalize", "actuate");
  write_tool("navigate_survey_place", "/tool/navigate", "actuate");

  edge_agent::SupervisorConfig cfg;
  cfg.bind_host = "127.0.0.1";
  cfg.port = sup_port;
  cfg.task_dir = (tmp / "tasks").string();
  cfg.tools_dir = (tmp / "tools").string();
  cfg.http_workers = 2;
  cfg.exec_workers = 1;

  {
    edge_agent::EdgeAgentSupervisor sup(cfg);
    expect(sup.start(), "EdgeAgentSupervisor starts on ephemeral loopback port");
    const std::string sbase = "http://127.0.0.1:" + std::to_string(sup_port);

    // 1. All negated, prohibited, interrogative, and confirmation-gated utterances MUST emit 0 POSTs
    const std::vector<std::pair<std::string, std::string>> blocked_cases = {
        {"neg-exp-1", "不要自主探索建图"},
        {"neg-exp-2", "禁止扫描建图"},
        {"ask-exp-3", "能不能自主探索建图？"},
        {"cfm-exp-4", "等我确认后再自主探索建图"},
        {"neg-reloc-1", "不要重定位"},
        {"ask-reloc-2", "现在可以重定位吗？"},
        {"neg-nav-1", "不要去大厅"},
        {"ask-nav-2", "开到东侧大门了吗？"},
    };
    for (const auto& [tid, text] : blocked_cases) {
      auto post = edge_agent::http_request_json(
          "POST", sbase + "/agent/tasks",
          "{\"id\":\"" + tid + "\",\"text\":\"" + edge::bridge_detail::json_escape(text) + "\"}", 2);
      expect(post.status == 202, "POST /agent/tasks accepted for " + tid);
      std::string st = wait_terminal_state(sup_port, tid);
      expect(st == "BLOCKED", tid + " (" + text + ") must terminate BLOCKED, got " + st);
    }
    expect(provider.total_posts() == 0,
           "side-effecting tools must receive 0 HTTP POSTs across all negated/question/confirmation inputs, got " +
               std::to_string(provider.total_posts()));

    // 2. Positive controls must still dispatch exactly 1 POST each
    auto p1 = edge_agent::http_request_json(
        "POST", sbase + "/agent/tasks", "{\"id\":\"pos-exp\",\"text\":\"自主探索建图\"}", 2);
    expect(p1.status == 202 && wait_terminal_state(sup_port, "pos-exp") == "SUCCEEDED",
           "positive exploration command succeeds");
    expect(provider.count_for("/tool/survey_area") == 1, "survey_area dispatched exactly once");

    auto p2 = edge_agent::http_request_json(
        "POST", sbase + "/agent/tasks", "{\"id\":\"pos-reloc\",\"text\":\"重定位\"}", 2);
    expect(p2.status == 202 && wait_terminal_state(sup_port, "pos-reloc") == "SUCCEEDED",
           "positive relocalization command succeeds");
    expect(provider.count_for("/tool/relocalize") == 1, "relocalize_outdoor_pose dispatched exactly once");

    sup.stop();
  }

  provider.stop();
  std::error_code ec;
  fs::remove_all(tmp, ec);

  if (g_failures > 0) {
    std::cerr << g_failures << " supervisor_admission_test failure(s)\n";
    return 1;
  }
  std::cout << "ALL edge_core AgentSupervisor side-effect admission tests passed.\n";
  return 0;
}
