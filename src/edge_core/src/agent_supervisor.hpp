#pragma once

#include "core_http_bridge.hpp"

#include <arpa/inet.h>
#include <netdb.h>
#include <netinet/in.h>
#include <sqlite3.h>
#include <json-c/json.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <map>
#include <memory>
#include <cmath>
#include <mutex>
#include <optional>
#include <queue>
#include <regex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace edge_agent {

namespace fs = std::filesystem;
using edge::bridge_detail::extract_json_string;
using edge::bridge_detail::json_escape;
using edge::bridge_detail::url_decode;

inline std::string utc_now_iso() {
  std::time_t t = std::time(nullptr);
  std::tm tm_utc{};
  gmtime_r(&t, &tm_utc);
  char buf[32];
  std::strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &tm_utc);
  return std::string(buf);
}

inline double process_rss_mib() {
  std::ifstream f("/proc/self/status");
  std::string line;
  while (std::getline(f, line)) {
    if (line.rfind("VmRSS:", 0) == 0) {
      std::istringstream iss(line.substr(6));
      long kb = 0;
      if (iss >> kb) return static_cast<double>(kb) / 1024.0;
    }
  }
  return 0.0;
}

struct HttpResponse {
  int status = 0;
  std::string body;
  std::string error;
};

using JsonDoc = std::unique_ptr<json_object, decltype(&json_object_put)>;

inline json_object* field(json_object* obj, const char* name) {
  json_object* result = nullptr;
  return obj && json_object_object_get_ex(obj, name, &result) ? result : nullptr;
}

inline std::string string_field(json_object* obj, const char* name) {
  auto value = field(obj, name);
  return json_object_is_type(value, json_type_string) ? json_object_get_string(value) : "";
}

inline std::optional<double> number_field(json_object* obj, const char* name) {
  auto value = field(obj, name);
  if (!json_object_is_type(value, json_type_double) && !json_object_is_type(value, json_type_int)) return {};
  double n = json_object_get_double(value);
  return std::isfinite(n) ? std::optional<double>(n) : std::nullopt;
}

struct ParsedUrl {
  std::string host;
  int port = 80;
  std::string path = "/";
  bool ok = false;
};

inline ParsedUrl parse_http_url(const std::string& url) {
  ParsedUrl u;
  const std::string pfx = "http://";
  if (url.rfind(pfx, 0) != 0) return u;
  std::string rest = url.substr(pfx.size());
  std::size_t slash = rest.find('/');
  std::string hostport = (slash == std::string::npos) ? rest : rest.substr(0, slash);
  u.path = (slash == std::string::npos) ? "/" : rest.substr(slash);
  std::size_t colon = hostport.rfind(':');
  if (colon != std::string::npos) {
    u.host = hostport.substr(0, colon);
    u.port = std::atoi(hostport.substr(colon + 1).c_str());
  } else {
    u.host = hostport;
    u.port = 80;
  }
  u.ok = !u.host.empty() && u.port > 0 && u.port <= 65535;
  return u;
}

inline HttpResponse http_request_json(const std::string& method,
                                      const std::string& url,
                                      const std::string& body = "",
                                      int timeout_s = 4) {
  HttpResponse res;
  ParsedUrl u = parse_http_url(url);
  if (!u.ok) {
    res.error = "invalid_url";
    return res;
  }
  addrinfo hints{};
  hints.ai_family = AF_INET;
  hints.ai_socktype = SOCK_STREAM;
  addrinfo* ai = nullptr;
  const std::string port_s = std::to_string(u.port);
  if (::getaddrinfo(u.host.c_str(), port_s.c_str(), &hints, &ai) != 0 || !ai) {
    res.error = "resolve_failed";
    return res;
  }
  int fd = ::socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
  if (fd < 0) {
    ::freeaddrinfo(ai);
    res.error = "socket_failed";
    return res;
  }
  timeval tv{timeout_s, 0};
  ::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
  ::setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
  if (::connect(fd, ai->ai_addr, ai->ai_addrlen) != 0) {
    ::close(fd);
    ::freeaddrinfo(ai);
    res.error = "connect_failed";
    return res;
  }
  ::freeaddrinfo(ai);

  std::ostringstream req;
  req << method << " " << u.path << " HTTP/1.1\r\n"
      << "Host: " << u.host << ":" << u.port << "\r\n"
      << "Accept: application/json\r\n"
      << "Connection: close\r\n";
  if (!body.empty() || method == "POST") {
    req << "Content-Type: application/json; charset=utf-8\r\n"
        << "Content-Length: " << body.size() << "\r\n";
  }
  req << "\r\n" << body;
  const std::string raw = req.str();
  std::size_t sent = 0;
  while (sent < raw.size()) {
    ssize_t n = ::send(fd, raw.data() + sent, raw.size() - sent, MSG_NOSIGNAL);
    if (n <= 0) {
      ::close(fd);
      res.error = "send_failed";
      return res;
    }
    sent += static_cast<std::size_t>(n);
  }

  std::string resp;
  char buf[4096];
  while (resp.size() < 2 * 1024 * 1024) {
    ssize_t n = ::recv(fd, buf, sizeof(buf), 0);
    if (n <= 0) break;
    resp.append(buf, static_cast<std::size_t>(n));
  }
  ::close(fd);

  std::size_t hend = resp.find("\r\n\r\n");
  if (hend == std::string::npos) {
    res.error = "malformed_http";
    return res;
  }
  std::size_t sp1 = resp.find(' ');
  if (sp1 != std::string::npos && sp1 + 4 <= hend) {
    res.status = std::atoi(resp.c_str() + sp1 + 1);
  }
  res.body = resp.substr(hend + 4);
  return res;
}

struct ToolSpec {
  std::string id;
  std::string version;
  std::string endpoint;
  std::string effect;
};

struct SkillSpec {
  std::string id;
  std::string version;
  std::string name;
  std::string tool;
};

struct TaskRow {
  std::string id;
  std::string text;
  std::string state;
  std::string detail;
  std::string provider;
  std::string result_json;
  std::string created;
  std::string updated;
};

class TaskLedgerCpp {
 public:
  explicit TaskLedgerCpp(const fs::path& dir) {
    fs::create_directories(dir);
    db_path_ = dir / "tasks.db";
    if (sqlite3_open(db_path_.c_str(), &db_) != SQLITE_OK) {
      throw std::runtime_error("cannot open sqlite tasks.db");
    }
    exec(
        "PRAGMA journal_mode=WAL;"
        "PRAGMA synchronous=FULL;"
        "PRAGMA busy_timeout=5000;"
        "CREATE TABLE IF NOT EXISTS tasks("
        "  id TEXT PRIMARY KEY, text TEXT NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL,"
        "  provider TEXT NOT NULL DEFAULT '', result_json TEXT NOT NULL DEFAULT '{}',"
        "  created TEXT NOT NULL, updated TEXT NOT NULL);"
        "CREATE TABLE IF NOT EXISTS events("
        "  seq INTEGER PRIMARY KEY AUTOINCREMENT, utc TEXT NOT NULL, task_id TEXT NOT NULL,"
        "  kind TEXT NOT NULL, detail TEXT NOT NULL, payload TEXT NOT NULL DEFAULT '{}');"
        "CREATE INDEX IF NOT EXISTS events_by_task ON events(task_id, seq);");
  }

  ~TaskLedgerCpp() {
    if (db_) sqlite3_close(db_);
  }

  // Crash recovery: re-queue any interrupted RUNNING tasks on supervisor restart.
  std::vector<std::string> recover_in_flight() {
    std::lock_guard<std::mutex> lk(mu_);
    std::vector<std::string> ids;
    sqlite3_stmt* st = nullptr;
    if (sqlite3_prepare_v2(db_, "SELECT id FROM tasks WHERE state IN ('QUEUED','RUNNING') ORDER BY created ASC;", -1, &st, nullptr) == SQLITE_OK) {
      while (sqlite3_step(st) == SQLITE_ROW) {
        const unsigned char* s = sqlite3_column_text(st, 0);
        if (s) ids.emplace_back(reinterpret_cast<const char*>(s));
      }
      sqlite3_finalize(st);
    }
    for (const auto& id : ids) {
      append_event_locked(id, "recovered", "supervisor restarted; re-queued in-flight task", "{}");
    }
    return ids;
  }

  bool create_or_existing(const std::string& id, const std::string& text, TaskRow& out, bool& created_new) {
    std::lock_guard<std::mutex> lk(mu_);
    if (auto existing = find_locked(id)) {
      out = *existing;
      created_new = false;
      return existing->text == text;
    }
    const std::string now = utc_now_iso();
    sqlite3_stmt* st = nullptr;
    const char* sql = "INSERT INTO tasks(id,text,state,detail,provider,result_json,created,updated) VALUES(?,?,?,?,?,?,?,?);";
    if (sqlite3_prepare_v2(db_, sql, -1, &st, nullptr) != SQLITE_OK) return false;
    sqlite3_bind_text(st, 1, id.c_str(), -1, SQLITE_TRANSIENT);
    sqlite3_bind_text(st, 2, text.c_str(), -1, SQLITE_TRANSIENT);
    sqlite3_bind_text(st, 3, "QUEUED", -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 4, "queued", -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 5, "", -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 6, "{}", -1, SQLITE_STATIC);
    sqlite3_bind_text(st, 7, now.c_str(), -1, SQLITE_TRANSIENT);
    sqlite3_bind_text(st, 8, now.c_str(), -1, SQLITE_TRANSIENT);
    bool ok = (sqlite3_step(st) == SQLITE_DONE);
    sqlite3_finalize(st);
    if (ok) {
      append_event_locked(id, "created", text, "{}");
      out = {id, text, "QUEUED", "queued", "", "{}", now, now};
      created_new = true;
    }
    return ok;
  }

  void update(const std::string& id, const std::string& state, const std::string& detail,
              const std::string& provider, const std::string& result_json,
              const std::string& event_kind) {
    std::lock_guard<std::mutex> lk(mu_);
    const std::string now = utc_now_iso();
    sqlite3_stmt* st = nullptr;
    const char* sql = "UPDATE tasks SET state=?, detail=?, provider=?, result_json=?, updated=? WHERE id=?;";
    if (sqlite3_prepare_v2(db_, sql, -1, &st, nullptr) == SQLITE_OK) {
      sqlite3_bind_text(st, 1, state.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 2, detail.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 3, provider.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 4, result_json.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 5, now.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 6, id.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_step(st);
      sqlite3_finalize(st);
    }
    append_event_locked(id, event_kind, detail, result_json);
  }

  std::optional<TaskRow> find(const std::string& id) {
    std::lock_guard<std::mutex> lk(mu_);
    return find_locked(id);
  }

  std::pair<int, std::string> tool_plan(const std::string& id, const std::string& proposed = "") {
    std::lock_guard<std::mutex> lk(mu_);
    sqlite3_stmt* st = nullptr;
    std::pair<int, std::string> result{0, "[]"};
    if (sqlite3_prepare_v2(db_, "SELECT seq,payload FROM events WHERE task_id=? AND kind='tool_plan' ORDER BY seq LIMIT 1;",
                           -1, &st, nullptr) != SQLITE_OK) return result;
    sqlite3_bind_text(st, 1, id.c_str(), -1, SQLITE_TRANSIENT);
    if (sqlite3_step(st) == SQLITE_ROW) {
      result = {sqlite3_column_int(st, 0), reinterpret_cast<const char*>(sqlite3_column_text(st, 1))};
    }
    sqlite3_finalize(st);
    if (result.first == 0 && !proposed.empty()) {
      append_event_locked(id, "tool_plan", "持久化工具绑定与原操作号", proposed);
      if (sqlite3_errcode(db_) == SQLITE_OK && sqlite3_changes(db_) == 1)
        result = {static_cast<int>(sqlite3_last_insert_rowid(db_)), proposed};
    }
    return result;
  }

  std::string events_json(const std::string& id, int limit = 64) {
    std::lock_guard<std::mutex> lk(mu_);
    std::ostringstream oss;
    oss << "[";
    sqlite3_stmt* st = nullptr;
    const char* sql = "SELECT seq, utc, kind, detail FROM events WHERE task_id=? ORDER BY seq ASC LIMIT ?;";
    if (sqlite3_prepare_v2(db_, sql, -1, &st, nullptr) == SQLITE_OK) {
      sqlite3_bind_text(st, 1, id.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_int(st, 2, limit);
      bool first = true;
      while (sqlite3_step(st) == SQLITE_ROW) {
        if (!first) oss << ",";
        first = false;
        const int seq = sqlite3_column_int(st, 0);
        auto col = [&](int idx) -> std::string {
          const unsigned char* s = sqlite3_column_text(st, idx);
          return s ? reinterpret_cast<const char*>(s) : "";
        };
        oss << "{\"seq\":" << seq << ",\"utc\":\"" << json_escape(col(1))
            << "\",\"kind\":\"" << json_escape(col(2))
            << "\",\"detail\":\"" << json_escape(col(3)) << "\"}";
      }
      sqlite3_finalize(st);
    }
    oss << "]";
    return oss.str();
  }

  int active_count() {
    std::lock_guard<std::mutex> lk(mu_);
    int cnt = 0;
    sqlite3_stmt* st = nullptr;
    if (sqlite3_prepare_v2(db_, "SELECT COUNT(*) FROM tasks WHERE state IN ('QUEUED','RUNNING');", -1, &st, nullptr) == SQLITE_OK) {
      if (sqlite3_step(st) == SQLITE_ROW) cnt = sqlite3_column_int(st, 0);
      sqlite3_finalize(st);
    }
    return cnt;
  }

 private:
  void exec(const char* sql) {
    char* err = nullptr;
    if (sqlite3_exec(db_, sql, nullptr, nullptr, &err) != SQLITE_OK) {
      std::string msg = err ? err : "sqlite_exec_failed";
      sqlite3_free(err);
      throw std::runtime_error(msg);
    }
  }

  std::optional<TaskRow> find_locked(const std::string& id) {
    sqlite3_stmt* st = nullptr;
    const char* sql = "SELECT id,text,state,detail,provider,result_json,created,updated FROM tasks WHERE id=?;";
    if (sqlite3_prepare_v2(db_, sql, -1, &st, nullptr) != SQLITE_OK) return std::nullopt;
    sqlite3_bind_text(st, 1, id.c_str(), -1, SQLITE_TRANSIENT);
    std::optional<TaskRow> res;
    if (sqlite3_step(st) == SQLITE_ROW) {
      auto col = [&](int idx) -> std::string {
        const unsigned char* s = sqlite3_column_text(st, idx);
        return s ? reinterpret_cast<const char*>(s) : "";
      };
      res = TaskRow{col(0), col(1), col(2), col(3), col(4), col(5), col(6), col(7)};
    }
    sqlite3_finalize(st);
    return res;
  }

  void append_event_locked(const std::string& task_id, const std::string& kind,
                           const std::string& detail, const std::string& payload) {
    const std::string now = utc_now_iso();
    sqlite3_stmt* st = nullptr;
    const char* sql = "INSERT INTO events(utc,task_id,kind,detail,payload) VALUES(?,?,?,?,?);";
    if (sqlite3_prepare_v2(db_, sql, -1, &st, nullptr) == SQLITE_OK) {
      sqlite3_bind_text(st, 1, now.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 2, task_id.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 3, kind.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 4, detail.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_bind_text(st, 5, payload.c_str(), -1, SQLITE_TRANSIENT);
      sqlite3_step(st);
      sqlite3_finalize(st);
    }
  }

  fs::path db_path_;
  sqlite3* db_ = nullptr;
  std::mutex mu_;
};

struct SupervisorConfig {
  std::string bind_host = "127.0.0.1";
  int port = 8090;
  std::string core_bridge_url = "http://127.0.0.1:8129";
  std::string fallback_planner_url;
  std::string rtk_frame_url = "http://127.0.0.1:8765/api/live-sensor-frame?sensor=rtk";
  fs::path task_dir = "/var/lib/edge-tasks";
  fs::path skills_dir;
  fs::path tools_dir;
  int http_workers = 4;
  int exec_workers = 2;
};

/**
 * Ultra-lightweight C++20 native Edge Agent Supervisor (SDD-083).
 * Zero ROS / Zero Python / Zero GC: owns durable SQLite WAL task ledger, declarative 0-LLM skill
 * dispatch, CoreHttpBridge odometry & mission control, HTTP tool execution, and optional LLM fallback.
 */
class EdgeAgentSupervisor {
 public:
  explicit EdgeAgentSupervisor(SupervisorConfig cfg)
      : cfg_(std::move(cfg)), ledger_(cfg_.task_dir) {
    load_catalogs();
  }

  ~EdgeAgentSupervisor() { stop(); }

  bool start() {
    listen_fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
    if (listen_fd_ < 0) return false;
    int one = 1;
    ::setsockopt(listen_fd_, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(static_cast<uint16_t>(cfg_.port));
    if (cfg_.bind_host.empty() || cfg_.bind_host == "0.0.0.0") {
      addr.sin_addr.s_addr = INADDR_ANY;
    } else if (::inet_pton(AF_INET, cfg_.bind_host.c_str(), &addr.sin_addr) != 1) {
      ::close(listen_fd_);
      listen_fd_ = -1;
      return false;
    }
    if (::bind(listen_fd_, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0 ||
        ::listen(listen_fd_, 64) != 0) {
      ::close(listen_fd_);
      listen_fd_ = -1;
      return false;
    }
    running_.store(true);

    // Recover any interrupted tasks from durable SQLite WAL ledger
    for (const auto& id : ledger_.recover_in_flight()) {
      enqueue_task(id);
    }

    for (int i = 0; i < std::max(1, cfg_.exec_workers); ++i) {
      exec_threads_.emplace_back([this]() { exec_worker_loop(); });
    }
    for (int i = 0; i < std::max(2, cfg_.http_workers); ++i) {
      http_threads_.emplace_back([this]() { http_worker_loop(); });
    }
    accept_thread_ = std::thread([this]() { accept_loop(); });
    return true;
  }

  void stop() {
    running_.store(false);
    int fd = listen_fd_.exchange(-1);
    if (fd >= 0) {
      ::shutdown(fd, SHUT_RDWR);
      ::close(fd);
    }
    http_cv_.notify_all();
    task_cv_.notify_all();
    if (accept_thread_.joinable()) accept_thread_.join();
    for (auto& t : http_threads_) if (t.joinable()) t.join();
    for (auto& t : exec_threads_) if (t.joinable()) t.join();
    http_threads_.clear();
    exec_threads_.clear();
  }

 private:
  void load_catalogs() {
    std::lock_guard<std::mutex> lk(cat_mu_);
    skills_.clear();
    tools_.clear();
    if (!cfg_.skills_dir.empty() && fs::is_directory(cfg_.skills_dir)) {
      for (const auto& entry : fs::directory_iterator(cfg_.skills_dir)) {
        if (!entry.is_regular_file()) continue;
        const std::string fname = entry.path().filename().string();
        if (fname.size() < 11 || fname.compare(fname.size() - 11, 11, ".skill.json") != 0) continue;
        std::ifstream f(entry.path());
        std::string raw((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
        SkillSpec s;
        if (extract_json_string(raw, "id", s.id) && extract_json_string(raw, "version", s.version)) {
          extract_json_string(raw, "name", s.name);
          extract_json_string(raw, "tool", s.tool);
          skills_.push_back(std::move(s));
        }
      }
    }
    if (!cfg_.tools_dir.empty() && fs::is_directory(cfg_.tools_dir)) {
      for (const auto& entry : fs::directory_iterator(cfg_.tools_dir)) {
        if (!entry.is_regular_file() || entry.path().extension() != ".json") continue;
        std::ifstream f(entry.path());
        std::string raw((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
        ToolSpec t;
        JsonDoc doc(json_tokener_parse(raw.c_str()), json_object_put);
        t.id = string_field(doc.get(), "id");
        t.endpoint = string_field(doc.get(), "endpoint");
        t.version = string_field(doc.get(), "version");
        t.effect = string_field(doc.get(), "effect");
        if (!t.id.empty() && !t.endpoint.empty()) {
          tools_[t.id] = std::move(t);
        }
      }
    }
  }

  static bool contains_any(const std::string& text, const std::vector<std::string>& needles) {
    for (const auto& n : needles) {
      if (!n.empty() && text.find(n) != std::string::npos) return true;
    }
    return false;
  }

  static std::string strip_prefix(const std::string& text, const std::vector<std::string>& prefixes) {
    std::string cur = text;
    bool changed = true;
    while (changed) {
      changed = false;
      for (const auto& p : prefixes) {
        if (cur.rfind(p, 0) == 0) {
          cur = cur.substr(p.size());
          while (!cur.empty() && (cur.front() == ' ' || cur.front() == '\t')) cur.erase(cur.begin());
          changed = true;
        }
      }
    }
    return cur;
  }

  static bool strip_question_suffix(std::string& text, const std::vector<std::string>& endings) {
    size_t longest = 0;
    for (const auto& ending : endings)
      if (text.ends_with(ending)) longest = std::max(longest, ending.size());
    if (longest == 0) return false;
    text.resize(text.size() - longest);
    return true;
  }

  static std::optional<std::string> route_preview_target(const std::string& text) {
    std::string query = strip_prefix(text, {"请问", "请", "麻烦", "帮我", "我想知道", "问一下"});
    const bool marked = strip_question_suffix(query, {"?", "？"});
    if (query.starts_with("从") && query.find("出发") != std::string::npos)
      query = strip_prefix(query.substr(query.find("出发") + std::string("出发").size()), {"，", ",", " "});
    query = strip_prefix(query, {"从这里", "从当前位置", "从这儿"});
    const std::string after_question = strip_prefix(query, {
        "预览", "试算", "路线预览", "路径预览", "路线查询：", "路线查询:", "我能", "能不能", "能否", "可不可以",
        "是否可达", "是否可以", "是否能", "可以", "怎么", "如何", "怎样"});
    std::string place = strip_prefix(after_question, {"一下", "距离", "离", "前往", "导航到", "移动到", "驶向", "去", "到达", "抵达", "走到", "到"});
    bool question = query != after_question || (marked && place != after_question);
    if (strip_question_suffix(place, {"几米", "几公里", "几千米", "多少米", "多少公里", "几分钟", "几小时",
                                     "多少分钟", "多少小时", "多少时间", "多长时间", "多远", "多久"})) {
      strip_question_suffix(place, {"大概需要", "大约需要", "大概要", "大约要", "还需要", "需要", "还有",
                                    "还要", "大概", "大约", "有", "要", "需", "得"});
      question = true;
    } else if (strip_question_suffix(place, {"的路线是什么", "的路径是什么", "路线怎么走", "的路线", "的路径", "的距离", "的路程",
                      "的耗时", "的距离是多少", "距离是多少", "路线", "路径", "距离", "路程", "耗时",
                      "怎么走", "如何走", "怎么去", "如何去", "是不是很远", "是否可达", "可达吗",
                      "能不能去", "能不能到", "能到吗", "能去吗", "可以吗", "行不行", "行吗"})) {
      question = true;
    } else if (strip_question_suffix(place, {"吗", "么"})) {
      question = question || place != after_question;
    }
    if (contains_any(place, {"自主探索", "探索建图", "扫描建图", "重定位", "标定", "校准"})) {
      return std::nullopt;
    }
    return question && !place.empty() ? std::optional<std::string>(place) : std::nullopt;
  }

  std::optional<std::string> read_wgs84() {
    const auto resp = http_request_json("GET", cfg_.rtk_frame_url, "", 2);
    JsonDoc doc(json_tokener_parse(resp.body.c_str()), json_object_put);
    auto rtk = field(doc.get(), "rtk");
    const auto lat = number_field(rtk, "latitude"), lon = number_field(rtk, "longitude");
    const auto age = number_field(doc.get(), "age_s");
    auto quality = field(rtk, "fix_quality");
    const int q = json_object_get_int(quality);
    const auto fresh = field(doc.get(), "fresh");
    const auto source = string_field(doc.get(), "topic");
    if (resp.status != 200 || string_field(doc.get(), "sensor") != "rtk" || source.empty() ||
        !json_object_is_type(fresh, json_type_boolean) || !json_object_get_boolean(fresh) ||
        !json_object_is_type(quality, json_type_int) || !(q == 1 || q == 2 || q == 4 || q == 5) ||
        !lat || !lon || !age || std::abs(*lat) > 90 || std::abs(*lon) > 180 || *age < 0 || *age > 5)
      return std::nullopt;
    json_object_object_add(doc.get(), "frame", json_object_new_string("WGS84"));
    json_object_object_add(doc.get(), "source", json_object_new_string(source.c_str()));
    return std::string(json_object_to_json_string_ext(doc.get(), JSON_C_TO_STRING_PLAIN));
  }

  void enqueue_task(const std::string& id) {
    {
      std::lock_guard<std::mutex> lk(task_mu_);
      task_queue_.push(id);
    }
    task_cv_.notify_one();
  }

  void exec_worker_loop() {
    while (running_.load()) {
      std::string task_id;
      {
        std::unique_lock<std::mutex> lk(task_mu_);
        task_cv_.wait(lk, [&]() { return !running_.load() || !task_queue_.empty(); });
        if (!running_.load()) break;
        task_id = std::move(task_queue_.front());
        task_queue_.pop();
      }
      execute_task(task_id);
    }
  }

  void execute_task(const std::string& id) {
    auto opt = ledger_.find(id);
    if (!opt) return;
    std::string text = opt->text;
    // These questions need place-arrival evidence; no native read tool supplies it yet.
    std::string question = text;
    strip_question_suffix(question, {"?", "？", "。", "！", "!"});
    static const std::regex arrival_question(
        "(开到|驶到|走到|到达|抵达|去过|回到|去|到).+(了吗|了么|了没|了没有|没有)$|"
        "(是否|是不是|有没有)(已经)?(开到|驶到|走到|到达|抵达|到|停在).+|"
        "(去过|到过|抵达过).+(吗|么)$|"
        "^(have we|are we|did we|has the robot|is the robot) (at|reach(ed)?|arrive(d)? at|driven to|gotten to) .+",
        std::regex::icase);
    static const std::regex confirmation(
        "(等待|等|待)(我们|我|本人|操作员|人工)?(先)?(确认|同意|批准|下令)|"
        "(确认|同意|批准)(后|之后|以后|再)(再)?(出发|前往|去|移动|开|走|探索|建图|重定位|标定|校准|启动|开始|执行)|"
        "wait for (my |operator )?(confirmation|approval)|until I confirm", std::regex::icase);
    if (std::regex_search(question, arrival_question)) {
      ledger_.update(id, "BLOCKED", "本机缺少独立地点到达核验，结果未知，未派发运动",
                     "cpp20/navigation_intent@1.1.0", R"({"code":"planner.arrival_status_unknown"})", "blocked");
      return;
    }
    if (std::regex_search(question, confirmation)) {
      ledger_.update(id, "BLOCKED", "尚待操作员确认，未派发动作",
                     "cpp20/navigation_intent@1.1.0", R"({"code":"planner.confirmation_required"})", "blocked");
      return;
    }
    bool has_post_report = false;
    std::string clause = text;
    strip_question_suffix(clause, {"?", "？", "。"});
    const bool geographic_report = strip_question_suffix(clause, {"经纬度", "GPS坐标", "gps坐标", "WGS84坐标", "wgs84坐标",
                                                               "GPS位置", "gps位置", "GPS", "gps", "WGS84", "wgs84"});
    if (geographic_report || strip_question_suffix(clause, {"状态", "位置", "位姿"})) {
      strip_question_suffix(clause, {"当前"});
      strip_question_suffix(clause, {"一下"});
      if (strip_question_suffix(clause, {"报告", "查询", "查看", "汇报"}) &&
          strip_question_suffix(clause, {"到了以后", "到达以后", "到了之后", "到达之后", "到达后", "到了后",
                                         "然后", "之后", "接着", "并"})) {
        strip_question_suffix(clause, {"，", ",", "；", ";", " "});
        text = clause;
        has_post_report = true;
      }
    }

    // 1. Compound task barrier (SDD-074 / SDD-090): never guess on multi-domain compound instructions,
    // and never treat bare HTTP 200 without terminal witness verification as SUCCEEDED.
    const auto preview = route_preview_target(text);
    const bool is_preview = preview.has_value();
    const bool has_cal = contains_any(text, {"标定", "校准"});
    const bool has_reloc = contains_any(text, {"重定位"});
    const std::string imperative = strip_prefix(text, {"请", "麻烦", "帮我", "带我", "依次"});
    const bool has_nav = !is_preview && (contains_any(text, {"前往", "去", "导航", "巡检", "巡视"}) ||
                         imperative.starts_with("到") || imperative.starts_with("返回") || imperative.starts_with("回到") ||
                         imperative.starts_with("开到") || imperative.starts_with("驶到") || imperative.starts_with("走到"));
    const bool has_exp = contains_any(text, {"自主探索", "探索建图", "扫描建图"});
    const bool non_authorizing = !is_preview && (
        text.ends_with("?") || text.ends_with("？") ||
        question.ends_with("吗") || question.ends_with("么") || question.ends_with("呢") ||
        contains_any(question, {
            "安全不安全", "方便不方便", "去不去", "到没到", "要不要", "能不能", "可不可以",
            "好不好", "行不行", "是否", "能否", "可否",
            "禁止", "不能", "别去", "不要", "别", "请勿", "切勿", "勿", "不准", "不允许", "严禁",
            "do not", "don't", "Do not", "Don't", "never ", "Never "
        }));
    if ((has_nav || has_exp || has_cal || has_reloc) && non_authorizing) {
      ledger_.update(id, "BLOCKED", "当前指令包含否定、疑问或未授权条件，已拦截有副作用工具派发",
                     "cpp20/side_effect_admission@1.2.0", R"({"code":"planner.query_read_only"})", "blocked");
      return;
    }
    const int domains = (has_cal ? 1 : 0) + (has_nav ? 1 : 0) + (has_exp ? 1 : 0) + (has_reloc ? 1 : 0);
    if (domains >= 2) {
      if (!cfg_.fallback_planner_url.empty()) {
        ledger_.update(id, "RUNNING", "委托外部编排服务执行复合任务并核验见证", "http/fallback_planner", "{}", "delegated");
        auto resp = http_request_json("POST", cfg_.fallback_planner_url,
                                      "{\"task_id\":\"" + json_escape(id) + "\",\"text\":\"" + json_escape(text) + "\"}", 10);
        if (resp.status == 200) {
          JsonDoc reply(json_tokener_parse(resp.body.c_str()), json_object_put);
          const std::string fb_state = string_field(reply.get(), "state");
          const std::string fb_detail = string_field(reply.get(), "detail");
          const auto verified = field(reply.get(), "verified");
          const bool fb_verified = json_object_is_type(verified, json_type_boolean) && json_object_get_boolean(verified);
          if (fb_state == "SUCCEEDED" && fb_verified) {
            ledger_.update(id, "SUCCEEDED", fb_detail.empty() ? "外部编排服务已完成复合任务并通过独立核验" : fb_detail,
                           "http/fallback_planner", resp.body, "succeeded");
            return;
          }
          if (fb_state == "RECOVERY_REQUIRED") {
            ledger_.update(id, "RECOVERY_REQUIRED", fb_detail.empty() ? "复合任务物理状态待对账" : fb_detail,
                           "http/fallback_planner", resp.body, "recovery_required");
            return;
          }
          if (fb_state == "RUNNING" || fb_state == "WAITING" || fb_state == "PAUSED") {
            ledger_.update(id, fb_state, fb_detail.empty() ? "复合任务已受理，等待后续步骤核验" : fb_detail,
                           "http/fallback_planner", resp.body, "delegated_inflight");
            return;
          }
          ledger_.update(id, "BLOCKED",
                         fb_detail.empty() ? "外部规划器返回 HTTP 200 但缺少已核验完成见证（verified=true），拒绝误判为成功" : fb_detail,
                         "http/fallback_planner",
                         resp.body.empty() ? "{\"code\":\"supervisor.verification_required\"}" : resp.body,
                         "verification_required");
          return;
        }
      }
      ledger_.update(id, "BLOCKED",
                     "复合自然语言任务命中确定性屏障且外部编排器未就绪，已安全拦截（零误动作）",
                     "cpp20/compound_barrier", "{\"llm_required\":true,\"llm_used\":false}", "blocked");
      return;
    }

    // 2. Built-in 0-LLM deterministic status / GNSS / odometry read directly via C++20 CoreHttpBridge
    if (!is_preview && !has_nav && !has_cal && !has_exp &&
        contains_any(text, {"经纬度", "经度", "纬度", "gps", "GPS", "wgs84", "WGS84"})) {
      if (const auto fix = read_wgs84()) {
        ledger_.update(id, "SUCCEEDED", "已读取现场 WGS84 经纬度", "cpp20/builtin_status@2", *fix, "succeeded");
      } else {
        ledger_.update(id, "BLOCKED", "当前没有新鲜有效的 GNSS 经纬度观测，里程计 x/y 表示局部坐标", "cpp20/builtin_status@2",
                       "{\"code\":\"tool.gnss_unavailable\"}", "blocked");
      }
      return;
    }
    if (!is_preview && !has_nav && !has_cal && !has_exp &&
        contains_any(text, {"当前位置", "位姿", "状态", "坐标", "速度", "经纬度", "我在哪", "停在哪", "status", "odometry", "gps"})) {
      ledger_.update(id, "RUNNING", "经 CoreHttpBridge 读取实时里程计", "cpp20/builtin_status@1.0.0", "{}", "running");
      auto resp = http_request_json("GET", cfg_.core_bridge_url + "/v1/odometry", "", 3);
      if (resp.status == 200) {
        ledger_.update(id, "SUCCEEDED", "实时里程计读取完成 (0-LLM)", "cpp20/builtin_status@1.0.0", resp.body, "succeeded");
      } else {
        ledger_.update(id, "BLOCKED", "等待新鲜里程计或 edge_core 桥接未就绪", "cpp20/builtin_status@1.0.0",
                       resp.body.empty() ? "{\"code\":\"tool.odom_stale\"}" : resp.body, "blocked");
      }
      return;
    }

    // 3. Declarative 0-LLM Skill / Read-only Preview routing -> registered HTTP tool plugin
    std::string target_tool;
    std::string skill_provider;
    std::string tool_body;
    const std::string op_id = id + "/step/1";

    if (is_preview) {
      target_tool = "preview_survey_route";
      skill_provider = "local/route_preview@1.0.0";
      tool_body = "{\"place\":\"" + json_escape(*preview) + "\"}";
    } else if (contains_any(text, {"重定位"})) {
      target_tool = "relocalize_outdoor_pose";
      skill_provider = "skill/outdoor_relocalization@1.0.0";
      tool_body = "{\"mode\":\"auto\"}";
    } else if (has_exp) {
      target_tool = "survey_area";
      skill_provider = "skill/autonomous_exploration@1.0.0";
      tool_body = "{\"area\":\"当前区域\"}";
    } else if (has_nav) {
      target_tool = "navigate_survey_place";
      skill_provider = "cpp20/navigation_intent@1.1.0";
      std::string place = strip_prefix(text, {"请", "麻烦", "帮我", "带我", "依次", "前往", "导航到", "开到", "驶到", "走到", "去", "到", "返回", "回到"});
      if (contains_any(text, {"所有", "全部", "每个", "巡检"})) place = text;
      tool_body = "{\"place\":\"" + json_escape(place) + "\"}";
    }

    if (!target_tool.empty()) {
      std::string endpoint, version, effect;
      {
        std::lock_guard<std::mutex> lk(cat_mu_);
        auto it = tools_.find(target_tool);
        if (it != tools_.end() && (!is_preview || it->second.effect == "read")) {
          endpoint = it->second.endpoint;
          version = it->second.version;
          effect = it->second.effect;
        }
      }
      if (effect != "read" && non_authorizing) {
        ledger_.update(id, "BLOCKED", "当前指令未授权有副作用工具派发",
                       "cpp20/side_effect_admission@1.2.0", R"({"code":"planner.query_read_only"})", "blocked");
        return;
      }
      if (endpoint.empty()) {
        const std::string code = is_preview ? "planner.route_preview_only" : "tool.unregistered";
        ledger_.update(id, "BLOCKED",
                       is_preview ? "当前站点未安装只读路线试算工具，已拦截物理运动派发" : ("未注册工具端点: " + target_tool),
                       skill_provider, "{\"code\":\"" + code + "\"}", "blocked");
        return;
      }
      const std::string report = std::string(",{\"tool\":\"status\",\"version\":\"1\",\"args\":{},") +
                                 (geographic_report ? "\"status_frame\":\"WGS84\"," : "") +
                                 "\"operation_id\":\"" + json_escape(id + "/step/2") + "\"}";
      const std::string plan = "[{\"tool\":\"" + json_escape(target_tool) + "\",\"version\":\"" + json_escape(version) +
                               "\",\"operation_id\":\"" + json_escape(op_id) + "\",\"args\":" + tool_body + "}" +
                               (has_post_report && has_nav ? report : "") + "]";
      auto [event_seq, saved_plan] = ledger_.tool_plan(id, plan);
      if (!event_seq || plan != saved_plan) {
        ledger_.update(id, "RECOVERY_REQUIRED", "需按原操作核实已经保存的工具计划", skill_provider, "{}", "plan_conflict");
        return;
      }
      tool_body = "{\"operation_id\":\"" + json_escape(op_id) + "\",\"version\":\"" + json_escape(version) +
                  "\",\"trace\":{\"task_id\":\"" + json_escape(id) + "\",\"trace_id\":\"" + json_escape(id) +
                  "\",\"parent_event_id\":\"" + json_escape(id) + "/event/" + std::to_string(event_seq) +
                  "\"},\"arguments\":" + tool_body + "}";
      ledger_.update(id, "RUNNING", "0-LLM Skill 直达工具 " + target_tool, skill_provider, "{}", "running");
      for (int attempt = 0; attempt < 120 && running_.load(); ++attempt) {
        auto resp = http_request_json("POST", endpoint, tool_body, 5);
        if (resp.status != 200) {
          ledger_.update(id, "BLOCKED", "工具服务不可达: " + endpoint, skill_provider,
                         "{\"code\":\"tool.unavailable\"}", "blocked");
          return;
        }
        std::string st;
        std::string detail;
        extract_json_string(resp.body, "state", st);
        extract_json_string(resp.body, "detail", detail);
        std::string returned_op;
        if (!extract_json_string(resp.body, "operation_id", returned_op) || returned_op != op_id) {
          ledger_.update(id, "RECOVERY_REQUIRED", "提供者回执未绑定原操作", skill_provider, "{}", "receipt_mismatch");
          return;
        }
        if (st == "SUCCEEDED" && has_nav && has_post_report) {
          if (geographic_report) {
            if (const auto fix = read_wgs84())
              ledger_.update(id, "SUCCEEDED", "已到达并取得 WGS84 经纬度", skill_provider,
                             "{\"navigation\":" + resp.body + ",\"status\":" + *fix + "}", "succeeded");
            else
              ledger_.update(id, "BLOCKED", "已到达，当前没有新鲜有效 GNSS 观测，里程计 x/y 表示局部坐标", skill_provider,
                             "{\"code\":\"tool.gnss_unavailable\",\"navigation\":" + resp.body + "}", "status_unavailable");
            return;
          }
          auto status = http_request_json("GET", cfg_.core_bridge_url + "/v1/odometry", "", 3);
          if (status.status != 200) {
            ledger_.update(id, "BLOCKED", "已到达，等待新鲜状态观测", skill_provider, resp.body, "status_unavailable");
          } else {
            ledger_.update(id, "SUCCEEDED", "已到达并取得后续状态观测", skill_provider,
                           "{\"navigation\":" + resp.body + ",\"status\":" + status.body + "}", "succeeded");
          }
          return;
        }
        if (st == "SUCCEEDED") {
          ledger_.update(id, "SUCCEEDED", detail.empty() ? "任务完成 (0-LLM)" : detail, skill_provider, resp.body, "succeeded");
          return;
        }
        if (st == "RECOVERY_REQUIRED") {
          ledger_.update(id, "RECOVERY_REQUIRED", detail.empty() ? "物理执行结果待对账" : detail, skill_provider, resp.body, "recovery_required");
          return;
        }
        if (st == "BLOCKED" || st == "FAILED" || st == "CANCELED") {
          ledger_.update(id, st, detail.empty() ? "任务未通过准入或已中止" : detail, skill_provider, resp.body, "blocked");
          return;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
      }
      ledger_.update(id, "BLOCKED", "工具执行轮询超时", skill_provider, "{}", "blocked");
      return;
    }

    // 4. Unmatched open-world intent -> delegate to optional LLM planner or fail closed safely
    ledger_.update(id, "BLOCKED",
                   "未匹配确定性 Skill 且外部 LLM Planner 未配置，已安全拦截",
                   "cpp20/unmatched_intent", "{\"llm_required\":true,\"llm_used\":false}", "blocked");
  }

  void accept_loop() {
    while (running_.load()) {
      fd_set rfds;
      FD_ZERO(&rfds);
      int fd = listen_fd_.load();
      if (fd < 0) break;
      FD_SET(fd, &rfds);
      timeval tv{0, 150000};
      if (::select(fd + 1, &rfds, nullptr, nullptr, &tv) <= 0) continue;
      sockaddr_in cli{};
      socklen_t clen = sizeof(cli);
      int cfd = ::accept(fd, reinterpret_cast<sockaddr*>(&cli), &clen);
      if (cfd < 0) continue;
      {
        std::lock_guard<std::mutex> lk(http_mu_);
        if (http_queue_.size() >= static_cast<std::size_t>(cfg_.http_workers * 8)) {
          const char* busy =
              "HTTP/1.1 503 Service Unavailable\r\nContent-Type: application/json\r\n"
              "Content-Length: 27\r\nConnection: close\r\n\r\n{\"code\":\"agent.overloaded\"}";
          (void)::send(cfd, busy, std::strlen(busy), MSG_NOSIGNAL);
          ::close(cfd);
          continue;
        }
        http_queue_.push(cfd);
      }
      http_cv_.notify_one();
    }
  }

  void http_worker_loop() {
    while (running_.load()) {
      int cfd = -1;
      {
        std::unique_lock<std::mutex> lk(http_mu_);
        http_cv_.wait(lk, [&]() { return !running_.load() || !http_queue_.empty(); });
        if (!running_.load()) break;
        cfd = http_queue_.front();
        http_queue_.pop();
      }
      handle_http_client(cfd);
      ::close(cfd);
    }
  }

  static void send_json(int fd, int status, const char* reason, const std::string& body) {
    std::ostringstream oss;
    oss << "HTTP/1.1 " << status << " " << reason << "\r\n"
        << "Content-Type: application/json; charset=utf-8\r\n"
        << "Content-Length: " << body.size() << "\r\n"
        << "Connection: close\r\n\r\n"
        << body;
    const std::string raw = oss.str();
    std::size_t sent = 0;
    while (sent < raw.size()) {
      ssize_t n = ::send(fd, raw.data() + sent, raw.size() - sent, MSG_NOSIGNAL);
      if (n <= 0) break;
      sent += static_cast<std::size_t>(n);
    }
  }

  void handle_http_client(int cfd) {
    timeval tv{4, 0};
    ::setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    ::setsockopt(cfd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    std::string req;
    char buf[4096];
    std::size_t hend = std::string::npos;
    std::size_t clen = 0;
    while (req.size() < 131072) {
      ssize_t n = ::recv(cfd, buf, sizeof(buf), 0);
      if (n <= 0) break;
      req.append(buf, static_cast<std::size_t>(n));
      if (hend == std::string::npos) {
        hend = req.find("\r\n\r\n");
        if (hend != std::string::npos) {
          std::string hdrs = req.substr(0, hend);
          for (std::size_t p = 0; p < hdrs.size(); ) {
            std::size_t eol = hdrs.find("\r\n", p);
            std::string line = hdrs.substr(p, eol == std::string::npos ? std::string::npos : eol - p);
            if (line.size() >= 15 && ::strncasecmp(line.c_str(), "Content-Length:", 15) == 0) {
              clen = static_cast<std::size_t>(std::strtoul(line.c_str() + 15, nullptr, 10));
            }
            if (eol == std::string::npos) break;
            p = eol + 2;
          }
          if (clen > 80000) {
            send_json(cfd, 413, "Payload Too Large", "{\"detail\":\"payload too large\"}");
            return;
          }
        }
      }
      if (hend != std::string::npos && req.size() >= hend + 4 + clen) break;
    }
    if (hend == std::string::npos) return;

    std::size_t line_end = req.find("\r\n");
    std::string first = req.substr(0, line_end);
    std::size_t sp1 = first.find(' ');
    std::size_t sp2 = (sp1 == std::string::npos) ? std::string::npos : first.find(' ', sp1 + 1);
    if (sp1 == std::string::npos || sp2 == std::string::npos) {
      send_json(cfd, 400, "Bad Request", "{\"detail\":\"bad request\"}");
      return;
    }
    const std::string method = first.substr(0, sp1);
    const std::string full_target = first.substr(sp1 + 1, sp2 - sp1 - 1);
    std::size_t qpos = full_target.find('?');
    const std::string path = (qpos == std::string::npos) ? full_target : full_target.substr(0, qpos);
    const std::string query = (qpos == std::string::npos) ? "" : full_target.substr(qpos + 1);
    const std::string body = req.substr(hend + 4, clen);

    if (method == "GET" && path == "/agent/health") {
      auto bridge_h = http_request_json("GET", cfg_.core_bridge_url + "/v1/health", "", 1);
      std::size_t sc = 0, tc = 0;
      {
        std::lock_guard<std::mutex> lk(cat_mu_);
        sc = skills_.size();
        tc = tools_.size();
      }
      std::ostringstream out;
      out << "{\"status\":\"ok\",\"engine\":\"cpp20_agent_supervisor\",\"transport\":\"http_bridge\""
          << ",\"zero_ros_client\":true,\"zero_python\":true"
          << ",\"core_bridge_ok\":" << (bridge_h.status == 200 ? "true" : "false")
          << ",\"skills_count\":" << sc << ",\"tools_count\":" << tc
          << ",\"active_tasks\":" << ledger_.active_count()
          << ",\"http_workers\":" << cfg_.http_workers
          << ",\"exec_workers\":" << cfg_.exec_workers
          << ",\"rss_mib\":" << std::fixed << std::setprecision(2) << process_rss_mib() << "}";
      send_json(cfd, 200, "OK", out.str());
      return;
    }

    if (method == "GET" && path == "/agent/skills") {
      load_catalogs();
      std::lock_guard<std::mutex> lk(cat_mu_);
      std::ostringstream out;
      out << "{\"engine\":\"cpp20_agent_supervisor\",\"skills\":[";
      for (std::size_t i = 0; i < skills_.size(); ++i) {
        if (i > 0) out << ",";
        out << "{\"id\":\"" << json_escape(skills_[i].id)
            << "\",\"version\":\"" << json_escape(skills_[i].version)
            << "\",\"name\":\"" << json_escape(skills_[i].name)
            << "\",\"ready\":true}";
      }
      out << "]}";
      send_json(cfd, 200, "OK", out.str());
      return;
    }

    if (method == "GET" && path == "/agent/tasks") {
      std::string id;
      for (std::size_t p = 0; p < query.size(); ) {
        std::size_t amp = query.find('&', p);
        std::string kv = query.substr(p, amp == std::string::npos ? std::string::npos : amp - p);
        if (kv.rfind("id=", 0) == 0) id = url_decode(kv.substr(3));
        if (amp == std::string::npos) break;
        p = amp + 1;
      }
      auto row = ledger_.find(id);
      if (!row) {
        send_json(cfd, 404, "Not Found", "{\"detail\":\"未找到记录\"}");
        return;
      }
      std::ostringstream out;
      out << "{\"id\":\"" << json_escape(row->id)
          << "\",\"text\":\"" << json_escape(row->text)
          << "\",\"state\":\"" << json_escape(row->state)
          << "\",\"detail\":\"" << json_escape(row->detail)
          << "\",\"provider\":\"" << json_escape(row->provider)
          << "\",\"result\":" << (row->result_json.empty() ? "{}" : row->result_json)
          << ",\"steps\":" << ledger_.tool_plan(id).second
          << ",\"created\":\"" << json_escape(row->created)
          << "\",\"updated\":\"" << json_escape(row->updated)
          << "\",\"events\":" << ledger_.events_json(row->id) << "}";
      send_json(cfd, 200, "OK", out.str());
      return;
    }

    if (method == "POST" && path == "/agent/tasks") {
      JsonDoc submitted(json_tokener_parse(body.c_str()), json_object_put);
      if (field(submitted.get(), "entity_binding")) {
        send_json(cfd, 400, "Bad Request",
                  "{\"code\":\"supervisor.entity_binding_unsupported\",\"detail\":\"此原生入口尚未支持地图实体绑定，请使用站点 Python Agent\"}");
        return;
      }
      std::string id, text;
      if (!extract_json_string(body, "text", text) || text.empty() || text.size() > 4096) {
        send_json(cfd, 400, "Bad Request", "{\"detail\":\"任务文本长度应为 1–4096 字符\"}");
        return;
      }
      if (!extract_json_string(body, "id", id) || id.empty()) {
        id = "cpp-task-" + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count());
      }
      TaskRow row;
      bool created_new = false;
      if (!ledger_.create_or_existing(id, text, row, created_new)) {
        send_json(cfd, 409, "Conflict", "{\"detail\":\"任务 ID 冲突\"}");
        return;
      }
      if (created_new) enqueue_task(row.id);
      std::ostringstream out;
      out << "{\"id\":\"" << json_escape(row.id)
          << "\",\"text\":\"" << json_escape(row.text)
          << "\",\"state\":\"" << json_escape(row.state)
          << "\",\"detail\":\"" << json_escape(row.detail) << "\"}";
      send_json(cfd, 202, "Accepted", out.str());
      return;
    }

    send_json(cfd, 404, "Not Found", "{\"detail\":\"unknown endpoint\"}");
  }

  SupervisorConfig cfg_;
  TaskLedgerCpp ledger_;
  std::mutex cat_mu_;
  std::vector<SkillSpec> skills_;
  std::map<std::string, ToolSpec> tools_;

  std::atomic<bool> running_{false};
  std::atomic<int> listen_fd_{-1};
  std::thread accept_thread_;

  std::mutex http_mu_;
  std::condition_variable http_cv_;
  std::queue<int> http_queue_;
  std::vector<std::thread> http_threads_;

  std::mutex task_mu_;
  std::condition_variable task_cv_;
  std::queue<std::string> task_queue_;
  std::vector<std::thread> exec_threads_;
};

}  // namespace edge_agent
