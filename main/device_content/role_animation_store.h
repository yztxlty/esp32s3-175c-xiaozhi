#pragma once

#include <cstddef>
#include <atomic>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

struct cJSON;

class RoleAnimationStore {
public:
    struct Item {
        std::string action_code;
        std::string asset_id;
        int asset_version = 0;
        std::string path;
        std::string sha256;
        size_t bytes = 0;
    };

    static RoleAnimationStore& GetInstance();

    bool Load();
    bool Apply(const cJSON* params, const std::string& request_id,
               const std::function<void(int, const char*)>& progress = {},
               const char** failure_code = nullptr);
    bool RequestCancel(const std::string& request_id);
    bool IsApplying() const;
    bool IsCommitting() const;
    bool CancelForSystemTransition();
    bool IsApplyingRequest(const std::string& request_id) const;
    bool Show(const std::string& action_code);
    void Resume();
    void Restore();
    bool HasAnimations() const;
    void OnRoleChanged(const std::string& role_id);
    void Reset();
    bool StopForFactoryReset();
    void AddReported(cJSON* reported, const std::string& request_id = "") const;

private:
    RoleAnimationStore() = default;
    std::timed_mutex reset_write_mutex_;
    std::atomic_bool reset_requested_{false};
    bool SaveManifest(const std::string& slot, const cJSON* manifest,
                      const std::vector<Item>& items) const;
    std::string ManifestPath(const std::string& slot) const;

    std::string role_id_;
    std::string manifest_sha256_;
    std::string last_request_id_;
    int configuration_revision_ = 0;
    int revision_ = 0;
    std::string current_action_;
    std::string requested_action_ = "idle";
    std::vector<Item> items_;
    mutable std::recursive_mutex state_mutex_;
    mutable std::mutex apply_mutex_;
    std::string active_request_id_;
    bool cancel_requested_ = false;
    bool committing_ = false;
};
