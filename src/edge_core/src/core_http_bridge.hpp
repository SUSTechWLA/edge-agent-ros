#pragma once

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <functional>
#include <iomanip>
#include <optional>
#include <sstream>
#include <string>
#include <thread>
#include <utility>
#include <vector>

namespace edge {

struct BridgeOdomSnapshot {
  std::string source;
  std::string frame;
  std::int64_t stamp_ns = 0;
  std::int32_t sec = 0;
  std::uint32_t nanosec = 0;
  double x = 0.0;
  double y = 0.0;
  double yaw = 0.0;
  double speed = 0.0;
  bool fresh = false;
  std::optional<double> yaw_rate;
};

struct BridgeSubmitResult {
  bool accepted = false;
  std::string state;
  std::string detail;
};

struct BridgeMissionStatus {
  bool found = false;
  std::string state;
  std::string detail;
  std::uint32_t verified_count = 0;
  std::vector<std::pair<double, double>> points;
};

struct BridgeHealthSnapshot {
  bool odom_fresh = false;
  std::optional<std::string> owner;
  double uptime_s = 0.0;
};

struct CoreBridgeCallbacks {
  std::function<BridgeHealthSnapshot()> health;
  std::function<BridgeOdomSnapshot()> odometry;
  std::function<BridgeSubmitResult(const std::string&, const std::vector<std::pair<double, double>>&, bool)> submit;
  std::function<BridgeMissionStatus(const std::string&)> get_mission;
  std::function<BridgeSubmitResult(const std::string&)> cancel_mission;
};

namespace bridge_detail {

inline std::string json_escape(const std::string& s) {
  std::string out;
  out.reserve(s.size() + 8);
  for (unsigned char c : s) {
    switch (c) {
      case '"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\b': out += "\\b"; break;
      case '\f': out += "\\f"; break;
      case '\n': out += "\\n"; break;
      case '\r': out += "\\r"; break;
      case '\t': out += "\\t"; break;
      default:
        if (c < 0x20) {
          char buf[8];
          std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned int>(c));
          out += buf;
        } else {
          out.push_back(static_cast<char>(c));
        }
    }
  }
  return out;
}

inline std::string url_decode(const std::string& in) {
  std::string out;
  out.reserve(in.size());
  for (std::size_t i = 0; i < in.size(); ++i) {
    if (in[i] == '%' && i + 2 < in.size()) {
      auto hex = [](char ch) -> int {
        if (ch >= '0' && ch <= '9') return ch - '0';
        if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
        if (ch >= 'A' && ch <= 'F') return ch - 'A' + 10;
        return -1;
      };
      int hi = hex(in[i + 1]);
      int lo = hex(in[i + 2]);
      if (hi >= 0 && lo >= 0) {
        out.push_back(static_cast<char>((hi << 4) | lo));
        i += 2;
        continue;
      }
    }
    out.push_back(in[i]);
  }
  return out;
}

inline bool extract_json_string(const std::string& body, const std::string& key, std::string& out) {
  const std::string needle = "\"" + key + "\"";
  std::size_t pos = body.find(needle);
  if (pos == std::string::npos) return false;
  pos = body.find(':', pos + needle.size());
  if (pos == std::string::npos) return false;
  ++pos;
  while (pos < body.size() && (body[pos] == ' ' || body[pos] == '\t' || body[pos] == '\r' || body[pos] == '\n')) ++pos;
  if (pos >= body.size() || body[pos] != '"') return false;
  ++pos;
  std::string res;
  while (pos < body.size()) {
    char c = body[pos++];
    if (c == '"') {
      out = std::move(res);
      return true;
    }
    if (c == '\\' && pos < body.size()) {
      char esc = body[pos++];
      switch (esc) {
        case '"': res.push_back('"'); break;
        case '\\': res.push_back('\\'); break;
        case '/': res.push_back('/'); break;
        case 'n': res.push_back('\n'); break;
        case 'r': res.push_back('\r'); break;
        case 't': res.push_back('\t'); break;
        default: res.push_back(esc); break;
      }
    } else {
      res.push_back(c);
    }
  }
  return false;
}

inline bool extract_json_bool(const std::string& body, const std::string& key, bool default_val) {
  const std::string needle = "\"" + key + "\"";
  std::size_t pos = body.find(needle);
  if (pos == std::string::npos) return default_val;
  pos = body.find(':', pos + needle.size());
  if (pos == std::string::npos) return default_val;
  ++pos;
  while (pos < body.size() && (body[pos] == ' ' || body[pos] == '\t' || body[pos] == '\r' || body[pos] == '\n')) ++pos;
  if (body.compare(pos, 4, "true") == 0) return true;
  if (body.compare(pos, 5, "false") == 0) return false;
  return default_val;
}

inline bool extract_waypoints_array(const std::string& body, std::vector<std::pair<double, double>>& pts) {
  pts.clear();
  const std::string needle = "\"waypoints\"";
  std::size_t pos = body.find(needle);
  if (pos == std::string::npos) return false;
  pos = body.find('[', pos + needle.size());
  if (pos == std::string::npos) return false;
  ++pos;
  auto skip_ws = [&]() {
    while (pos < body.size() && (body[pos] == ' ' || body[pos] == '\t' || body[pos] == '\r' || body[pos] == '\n')) ++pos;
  };
  skip_ws();
  if (pos < body.size() && body[pos] == ']') return true;
  while (pos < body.size()) {
    skip_ws();
    if (pos >= body.size() || body[pos] != '[') return false;
    ++pos;
    skip_ws();
    char* end1 = nullptr;
    double x = std::strtod(body.c_str() + pos, &end1);
    if (end1 == body.c_str() + pos || !std::isfinite(x)) return false;
    pos = static_cast<std::size_t>(end1 - body.c_str());
    skip_ws();
    if (pos >= body.size() || body[pos] != ',') return false;
    ++pos;
    skip_ws();
    char* end2 = nullptr;
    double y = std::strtod(body.c_str() + pos, &end2);
    if (end2 == body.c_str() + pos || !std::isfinite(y)) return false;
    pos = static_cast<std::size_t>(end2 - body.c_str());
    skip_ws();
    if (pos >= body.size() || body[pos] != ']') return false;
    ++pos;
    pts.emplace_back(x, y);
    if (pts.size() > 260) return false;
    skip_ws();
    if (pos < body.size() && body[pos] == ',') {
      ++pos;
      continue;
    }
    if (pos < body.size() && body[pos] == ']') return true;
    return false;
  }
  return false;
}

inline std::string fmt_double(double v) {
  if (!std::isfinite(v)) return "0.0";
  std::ostringstream oss;
  oss << std::setprecision(12) << v;
  return oss.str();
}

}  // namespace bridge_detail

/**
 * Lightweight zero-dependency POSIX HTTP/1.1 bridge embedded directly inside C++20 `edge_core`.
 * Exposes `/v1/health`, `/v1/odometry`, `/v1/missions/submit`, `/v1/missions/<id>`, `/v1/missions/<id>/cancel`
 * so top-level Agents (zero-rclpy Python, C++20 supervisor, Go/Rust) never need to spawn a DDS participant.
 */
class CoreHttpBridge {
 public:
  CoreHttpBridge(std::string bind_host, int port, CoreBridgeCallbacks cbs)
      : bind_host_(std::move(bind_host)), port_(port), cbs_(std::move(cbs)) {}

  ~CoreHttpBridge() { stop(); }

  bool start() {
    if (port_ <= 0 || running_.load()) return false;
    listen_fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
    if (listen_fd_ < 0) return false;
    int one = 1;
    ::setsockopt(listen_fd_, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));

    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(port_));
    if (bind_host_.empty() || bind_host_ == "0.0.0.0") {
      addr.sin_addr.s_addr = INADDR_ANY;
    } else if (::inet_pton(AF_INET, bind_host_.c_str(), &addr.sin_addr) != 1) {
      ::close(listen_fd_);
      listen_fd_ = -1;
      return false;
    }
    if (::bind(listen_fd_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
      ::close(listen_fd_);
      listen_fd_ = -1;
      return false;
    }
    if (::listen(listen_fd_, 32) != 0) {
      ::close(listen_fd_);
      listen_fd_ = -1;
      return false;
    }
    running_.store(true);
    thread_ = std::thread([this]() { serve_loop(); });
    return true;
  }

  void stop() {
    running_.store(false);
    int fd = listen_fd_.exchange(-1);
    if (fd >= 0) {
      ::shutdown(fd, SHUT_RDWR);
      ::close(fd);
    }
    if (thread_.joinable()) {
      thread_.join();
    }
  }

 private:
  void serve_loop() {
    while (running_.load()) {
      fd_set rfds;
      FD_ZERO(&rfds);
      int fd = listen_fd_.load();
      if (fd < 0) break;
      FD_SET(fd, &rfds);
      timeval tv{0, 150000};
      int r = ::select(fd + 1, &rfds, nullptr, nullptr, &tv);
      if (r <= 0) continue;
      sockaddr_in cli{};
      socklen_t clen = sizeof(cli);
      int cfd = ::accept(fd, reinterpret_cast<sockaddr*>(&cli), &clen);
      if (cfd < 0) continue;
      handle_client(cfd);
      ::close(cfd);
    }
  }

  static void send_json(int fd, int status, const char* reason, const std::string& json_body) {
    std::ostringstream resp;
    resp << "HTTP/1.1 " << status << " " << reason << "\r\n"
         << "Content-Type: application/json; charset=utf-8\r\n"
         << "Content-Length: " << json_body.size() << "\r\n"
         << "Connection: close\r\n\r\n"
         << json_body;
    const std::string raw = resp.str();
    std::size_t sent = 0;
    while (sent < raw.size()) {
      ssize_t n = ::send(fd, raw.data() + sent, raw.size() - sent, MSG_NOSIGNAL);
      if (n <= 0) break;
      sent += static_cast<std::size_t>(n);
    }
  }

  void handle_client(int cfd) {
    timeval tv{2, 0};
    ::setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    ::setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    std::string req;
    req.reserve(2048);
    char buf[4096];
    std::size_t header_end = std::string::npos;
    std::size_t content_len = 0;
    constexpr std::size_t kMaxReqBytes = 131072;

    while (req.size() < kMaxReqBytes) {
      ssize_t n = ::recv(cfd, buf, sizeof(buf), 0);
      if (n <= 0) break;
      req.append(buf, static_cast<std::size_t>(n));
      if (header_end == std::string::npos) {
        header_end = req.find("\r\n\r\n");
        if (header_end != std::string::npos) {
          std::string hdrs = req.substr(0, header_end);
          for (std::size_t p = 0; p < hdrs.size(); ) {
            std::size_t eol = hdrs.find("\r\n", p);
            std::string line = hdrs.substr(p, eol == std::string::npos ? std::string::npos : eol - p);
            if (line.size() >= 15 && ::strncasecmp(line.c_str(), "Content-Length:", 15) == 0) {
              content_len = static_cast<std::size_t>(std::strtoul(line.c_str() + 15, nullptr, 10));
            }
            if (eol == std::string::npos) break;
            p = eol + 2;
          }
          if (content_len > 65536) {
            send_json(cfd, 413, "Payload Too Large", "{\"code\":\"core.payload_too_large\"}");
            return;
          }
        }
      }
      if (header_end != std::string::npos && req.size() >= header_end + 4 + content_len) {
        break;
      }
    }
    if (header_end == std::string::npos) return;

    const std::size_t line_end = req.find("\r\n");
    const std::string first_line = req.substr(0, line_end);
    const std::size_t sp1 = first_line.find(' ');
    const std::size_t sp2 = (sp1 == std::string::npos) ? std::string::npos : first_line.find(' ', sp1 + 1);
    if (sp1 == std::string::npos || sp2 == std::string::npos) {
      send_json(cfd, 400, "Bad Request", "{\"code\":\"core.bad_request\"}");
      return;
    }
    const std::string method = first_line.substr(0, sp1);
    std::string target = first_line.substr(sp1 + 1, sp2 - sp1 - 1);
    const std::size_t qpos = target.find('?');
    if (qpos != std::string::npos) target.resize(qpos);
    const std::string body = req.substr(header_end + 4, content_len);

    if (method == "GET" && target == "/v1/health") {
      auto h = cbs_.health();
      std::ostringstream out;
      out << "{\"status\":\"ok\",\"node\":\"edge_core\",\"odom_fresh\":" << (h.odom_fresh ? "true" : "false")
          << ",\"owner\":" << (h.owner ? ("\"" + bridge_detail::json_escape(*h.owner) + "\"") : "null")
          << ",\"uptime_s\":" << bridge_detail::fmt_double(h.uptime_s) << "}";
      send_json(cfd, 200, "OK", out.str());
      return;
    }

    if (method == "GET" && target == "/v1/odometry") {
      auto o = cbs_.odometry();
      if (!o.fresh) {
        send_json(cfd, 503, "Service Unavailable",
                  "{\"code\":\"tool.odom_stale\",\"detail\":\"等待新鲜里程计\"}");
        return;
      }
      std::ostringstream out;
      out << "{\"source\":\"" << bridge_detail::json_escape(o.source) << "\""
          << ",\"frame\":\"" << bridge_detail::json_escape(o.frame) << "\""
          << ",\"stamp_ns\":" << o.stamp_ns
          << ",\"stamp\":{\"sec\":" << o.sec << ",\"nanosec\":" << o.nanosec << "}"
          << ",\"x\":" << bridge_detail::fmt_double(o.x)
          << ",\"y\":" << bridge_detail::fmt_double(o.y)
          << ",\"yaw\":" << bridge_detail::fmt_double(o.yaw)
          << ",\"speed\":" << bridge_detail::fmt_double(o.speed);
      if (o.yaw_rate) out << ",\"yaw_rate\":" << bridge_detail::fmt_double(*o.yaw_rate);
      out << "}";
      send_json(cfd, 200, "OK", out.str());
      return;
    }

    if (method == "POST" && target == "/v1/missions/submit") {
      std::string mission_id;
      std::vector<std::pair<double, double>> wps;
      if (!bridge_detail::extract_json_string(body, "mission_id", mission_id) ||
          !bridge_detail::extract_waypoints_array(body, wps)) {
        send_json(cfd, 400, "Bad Request",
                  "{\"code\":\"core.invalid_submit\",\"detail\":\"invalid mission_id or waypoints\"}");
        return;
      }
      const bool continuous = bridge_detail::extract_json_bool(body, "continuous", false);
      auto res = cbs_.submit(mission_id, wps, continuous);
      std::ostringstream out;
      out << "{\"accepted\":" << (res.accepted ? "true" : "false")
          << ",\"state\":\"" << bridge_detail::json_escape(res.state) << "\""
          << ",\"detail\":\"" << bridge_detail::json_escape(res.detail) << "\"}";
      send_json(cfd, 200, "OK", out.str());
      return;
    }

    const std::string m_prefix = "/v1/missions/";
    if (target.rfind(m_prefix, 0) == 0 && target.size() > m_prefix.size()) {
      std::string rest = target.substr(m_prefix.size());
      const std::string cancel_suffix = "/cancel";
      if (method == "POST" && rest.size() > cancel_suffix.size() &&
          rest.compare(rest.size() - cancel_suffix.size(), cancel_suffix.size(), cancel_suffix) == 0) {
        const std::string mid = bridge_detail::url_decode(rest.substr(0, rest.size() - cancel_suffix.size()));
        auto res = cbs_.cancel_mission(mid);
        std::ostringstream out;
        out << "{\"accepted\":" << (res.accepted ? "true" : "false")
            << ",\"state\":\"" << bridge_detail::json_escape(res.state) << "\""
            << ",\"detail\":\"" << bridge_detail::json_escape(res.detail) << "\"}";
        send_json(cfd, 200, "OK", out.str());
        return;
      }
      if (method == "GET" && rest.find('/') == std::string::npos) {
        const std::string mid = bridge_detail::url_decode(rest);
        auto st = cbs_.get_mission(mid);
        std::ostringstream out;
        out << "{\"found\":" << (st.found ? "true" : "false")
            << ",\"state\":\"" << bridge_detail::json_escape(st.state) << "\""
            << ",\"detail\":\"" << bridge_detail::json_escape(st.detail) << "\""
            << ",\"verified_count\":" << st.verified_count
            << ",\"points\":[";
        for (std::size_t i = 0; i < st.points.size(); ++i) {
          if (i > 0) out << ',';
          out << '[' << bridge_detail::fmt_double(st.points[i].first) << ','
              << bridge_detail::fmt_double(st.points[i].second) << ']';
        }
        out << "]}";
        send_json(cfd, 200, "OK", out.str());
        return;
      }
    }

    send_json(cfd, 404, "Not Found", "{\"code\":\"core.endpoint_not_found\"}");
  }

  std::string bind_host_;
  int port_ = 0;
  CoreBridgeCallbacks cbs_;
  std::atomic<bool> running_{false};
  std::atomic<int> listen_fd_{-1};
  std::thread thread_;
};

}  // namespace edge
