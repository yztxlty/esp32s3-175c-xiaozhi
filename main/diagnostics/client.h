#pragma once
#include "runtime.h"
#include <mutex>
#include <esp_timer.h>
#include <string>
struct cJSON;

namespace ygsoul::diagnostics {
class Client {
public:
    static Client& GetInstance();
    void Initialize();
    void Configure(const std::string& device_id, const std::string& endpoint, const cJSON* config, const std::string& binding_version = "", int64_t server_time = 0);
    void Record(const char* module, const char* event, bool abnormal = false);
private:
    struct Config {
        std::string id, base, token, endpoint;
        uint64_t renew_at = 0, valid_until = 0;
        int poll_seconds = 60;
        uint64_t generation = 1;
    };
    struct Job {
        std::string event_id, report_id, module, error, raw, gzip, sha, summary;
        uint64_t sequence = 0, occurred_ms = 0, collect_until = 0, due = 0, deadline = 0;
        unsigned attempts = 0;
        bool user = false;
    };
    void Tick();
    void RefreshCredentials();
    void Run();
    int Request(const Config& config, const char* method, const std::string& path,
                const std::string& body, std::string& response, int& retry_after, bool gzip = false,
                const std::string& sha = "");
    int Upload(Job& job, const Config& config, int& retry_after);
    void Freeze(Job& job);
    std::mutex mutex_;
    Ring ring_;
    Config config_;
    Job automatic_;
    std::string boot_id_;
    std::string binding_version_;
    uint64_t generation_ = 1;
    uint64_t sequence_ = 0, last_automatic_ = 0;
    esp_timer_handle_t timer_ = nullptr;
    uint64_t next_poll_ = 0;
    std::deque<std::string> finished_;
    bool started_ = false, capturing_ = false, refreshing_ = false;
};
}
