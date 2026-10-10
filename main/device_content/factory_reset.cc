#include "factory_reset.h"

#include "cJSON.h"
#include "nvs.h"
#include "board.h"
#include "display.h"
#include "role_animation_store.h"
#include "gallery_store.h"
#include "storage/content_storage.h"
#include "protocols/ydp_bootstrap.h"

namespace {
constexpr const char* kJournal = "ygsoul_reset";
constexpr const char* kBinding = "reset_binding";

bool Write(const char* ns, const char* key, const std::string& value) {
    nvs_handle_t handle = 0;
    if (nvs_open(ns, NVS_READWRITE, &handle) != ESP_OK) return false;
    bool ok = nvs_set_str(handle, key, value.c_str()) == ESP_OK && nvs_commit(handle) == ESP_OK;
    nvs_close(handle);
    return ok;
}

std::string Read(const char* ns, const char* key) {
    nvs_handle_t handle = 0;
    if (nvs_open(ns, NVS_READONLY, &handle) != ESP_OK) return {};
    size_t size = 0;
    std::string value;
    if (nvs_get_str(handle, key, nullptr, &size) == ESP_OK && size > 0) {
        value.resize(size);
        if (nvs_get_str(handle, key, value.data(), &size) != ESP_OK) value.clear();
        else value.resize(size - 1);
    }
    nvs_close(handle);
    return value;
}

bool Save(cJSON* report) {
    char* text = cJSON_PrintUnformatted(report);
    bool ok = text && Write(kJournal, "report", text);
    cJSON_free(text);
    return ok;
}

bool EraseUserNamespace(const char* ns) {
    nvs_handle_t handle = 0;
    if (nvs_open(ns, NVS_READWRITE, &handle) != ESP_OK) return false;
    bool ok = nvs_erase_all(handle) == ESP_OK && nvs_commit(handle) == ESP_OK;
    nvs_close(handle);
    return ok;
}
}  // namespace

bool FactoryReset::Pending() {
    // Fail closed on unreadable NVS; do not admit new commands/ownership.
    nvs_handle_t handle = 0;
    const auto opened = nvs_open(kJournal, NVS_READONLY, &handle);
    if (opened == ESP_ERR_NVS_NOT_FOUND) return false;
    if (opened != ESP_OK) return true;
    size_t size = 0;
    auto found = nvs_get_str(handle, "report", nullptr, &size);
    if (found == ESP_ERR_NVS_NOT_FOUND) found = nvs_get_str(handle, "network_done", nullptr, &size);
    if (found == ESP_ERR_NVS_NOT_FOUND) found = nvs_get_str(handle, "sync_status", nullptr, &size);
    nvs_close(handle);
    return found != ESP_ERR_NVS_NOT_FOUND;
}

bool FactoryReset::SaveBindingVersion(const std::string& version) {
    return !version.empty() && Write(kBinding, "version", version);
}

cJSON* FactoryReset::Report() {
    const std::string saved = Read(kJournal, "report");
    cJSON* report = saved.empty() ? nullptr : cJSON_ParseWithOpts(saved.c_str(), nullptr, true);
    auto* id = cJSON_GetObjectItemCaseSensitive(report, "resetId");
    auto* version = cJSON_GetObjectItemCaseSensitive(report, "bindingVersion");
    auto* source = cJSON_GetObjectItemCaseSensitive(report, "source");
    auto* operation = cJSON_GetObjectItemCaseSensitive(report, "operation");
    auto* stage = cJSON_GetObjectItemCaseSensitive(report, "stage");
    auto* cleanup = cJSON_GetObjectItemCaseSensitive(report, "cleanup");
    auto* resources = cJSON_GetObjectItemCaseSensitive(cleanup, "resources");
    auto* settings = cJSON_GetObjectItemCaseSensitive(cleanup, "settings");
    const bool valid = cJSON_IsObject(report) && cJSON_GetArraySize(report) == 6 && cJSON_IsString(id) && id->valuestring[0] &&
        std::string(id->valuestring).size() <= 128 && cJSON_IsString(version) && version->valuestring[0] &&
        cJSON_IsString(source) && (std::string(source->valuestring) == "APP" || std::string(source->valuestring) == "DEVICE") &&
        cJSON_IsString(operation) && std::string(operation->valuestring) == "FACTORY_RESET" &&
        cJSON_IsString(stage) && (std::string(stage->valuestring) == "STARTED" ||
            std::string(stage->valuestring) == "FAILED" || std::string(stage->valuestring) == "COMPLETED") &&
        cJSON_IsObject(cleanup) && cJSON_GetArraySize(cleanup) == 2 && cJSON_IsBool(resources) && cJSON_IsBool(settings) &&
        (std::string(stage->valuestring) != "COMPLETED" || (cJSON_IsTrue(resources) && cJSON_IsTrue(settings)));
    if (!valid) {
        cJSON_Delete(report);
        return nullptr;
    }
    return report;
}

bool FactoryReset::Begin(const std::string& reset_id, const std::string& source,
                          const std::string& binding_version) {
    if (reset_id.empty() || reset_id.size() > 128 || (source != "APP" && source != "DEVICE")) return false;
    if (Pending()) {
        cJSON* existing = Report();
        auto* id = existing ? cJSON_GetObjectItem(existing, "resetId") : nullptr;
        auto* saved_source = existing ? cJSON_GetObjectItem(existing, "source") : nullptr;
        auto* saved_version = existing ? cJSON_GetObjectItem(existing, "bindingVersion") : nullptr;
        const bool same = cJSON_IsString(id) && reset_id == id->valuestring &&
            cJSON_IsString(saved_source) && source == saved_source->valuestring &&
            cJSON_IsString(saved_version) && (binding_version.empty() || binding_version == saved_version->valuestring);
        cJSON_Delete(existing);
        return same;
    }
    const std::string version = binding_version.empty() ? Read(kBinding, "version") : binding_version;
    if (version.empty()) return false;
    cJSON* report = cJSON_CreateObject();
    cJSON_AddStringToObject(report, "resetId", reset_id.c_str());
    cJSON_AddStringToObject(report, "bindingVersion", version.c_str());
    cJSON_AddStringToObject(report, "source", source.c_str());
    cJSON_AddStringToObject(report, "operation", "FACTORY_RESET");
    cJSON_AddStringToObject(report, "stage", "STARTED");
    cJSON* cleanup = cJSON_AddObjectToObject(report, "cleanup");
    cJSON_AddBoolToObject(cleanup, "resources", false);
    cJSON_AddBoolToObject(cleanup, "settings", false);
    const bool saved = Save(report);
    cJSON_Delete(report);
    return saved;
}

bool FactoryReset::Cleanup() {
    cJSON* report = Report();
    if (!report) return false;
    auto* stage = cJSON_GetObjectItem(report, "stage");
    if (cJSON_IsString(stage) && std::string(stage->valuestring) == "COMPLETED") {
        cJSON_Delete(report);
        return true;
    }
    // Pending cancels downloads; the lease covers the entire writer, including rollback/Resume.
    const bool stopped = RoleAnimationStore::GetInstance().StopForFactoryReset();
    bool resources = stopped && Board::GetInstance().GetDisplay()->PrepareFactoryReset();
    resources = resources && ContentStorage::GetInstance().ResetUserContent();
    bool settings = stopped;
    // User preferences only; never factory, vendor, board/calibration or reset journal.
    if (stopped) {
        for (const char* ns : {"companion", "watch_face", "audio", "display", "power"}) {
            if (!EraseUserNamespace(ns)) settings = false;
        }
    }
    if (resources && settings) {
        GalleryStore::GetInstance().Reset();
        RoleAnimationStore::GetInstance().Reset();
        Board::GetInstance().GetDisplay()->SetRoleImage("");
        Board::GetInstance().GetDisplay()->RefreshWatchFace();
    }
    cJSON* cleanup = cJSON_GetObjectItem(report, "cleanup");
    if (!cJSON_IsObject(cleanup)) { cJSON_Delete(report); return false; }
    cJSON_ReplaceItemInObject(cleanup, "resources", cJSON_CreateBool(resources));
    cJSON_ReplaceItemInObject(cleanup, "settings", cJSON_CreateBool(settings));
    cJSON_ReplaceItemInObject(report, "stage", cJSON_CreateString(resources && settings ? "COMPLETED" : "FAILED"));
    bool saved = Save(report);
    cJSON_Delete(report);
    return saved && resources && settings;
}

bool FactoryReset::Acknowledge(const std::string& status) {
    if (status != "APPLIED" && status != "SUPERSEDED") return false;
    cJSON* report = Report();
    auto* stage = report ? cJSON_GetObjectItem(report, "stage") : nullptr;
    const bool completed = cJSON_IsString(stage) && std::string(stage->valuestring) == "COMPLETED";
    cJSON_Delete(report);
    // STARTED/FAILED APPLIED does not acknowledge completed cleanup.
    if (!completed) return false;
    if (!Write(kJournal, "sync_status", status)) return false;
    // Keep the recovery marker through the final Wi-Fi wipe, including a power loss here.
    if (!NetworkCleared()) return true;
    nvs_handle_t handle = 0;
    if (nvs_open(kJournal, NVS_READWRITE, &handle) != ESP_OK) return false;
    const bool ok = nvs_erase_all(handle) == ESP_OK && nvs_commit(handle) == ESP_OK;
    nvs_close(handle);
    return ok;
}

bool FactoryReset::NetworkCleared() {
    cJSON* report = Report();
    auto* stage = report ? cJSON_GetObjectItem(report, "stage") : nullptr;
    const bool completed = cJSON_IsString(stage) && std::string(stage->valuestring) == "COMPLETED";
    cJSON_Delete(report);
    return completed && Read(kJournal, "network_done") == "1";
}

bool FactoryReset::EraseNamespacesAndPairing() {
    cJSON* report = Report();
    auto* stage = report ? cJSON_GetObjectItem(report, "stage") : nullptr;
    const bool completed = cJSON_IsString(stage) && std::string(stage->valuestring) == "COMPLETED";
    cJSON_Delete(report);
    if (!completed) return false;
    // SsidManager stores every SSID/password and pairing receipt in the wifi namespace.
    nvs_handle_t handle = 0;
    if (nvs_open("wifi", NVS_READWRITE, &handle) != ESP_OK) return false;
    const bool wifi_cleared = nvs_erase_all(handle) == ESP_OK &&
        nvs_set_u8(handle, "pair_pending", 1) == ESP_OK && nvs_commit(handle) == ESP_OK;
    nvs_close(handle);
    if (!wifi_cleared) return false;
    for (const char* ns : {"management", "websocket", "mqtt"}) {
        if (!EraseUserNamespace(ns)) return false;
    }
    return true;
}

bool FactoryReset::MarkNetworkCleared() {
    cJSON* report = Report();
    auto* stage = report ? cJSON_GetObjectItem(report, "stage") : nullptr;
    const bool completed = cJSON_IsString(stage) && std::string(stage->valuestring) == "COMPLETED";
    cJSON_Delete(report);
    if (!completed) return false;
    if (!Write(kJournal, "network_done", "1")) return false;
    const std::string status = Read(kJournal, "sync_status");
    return status.empty() || Acknowledge(status);
}

bool FactoryReset::Sync(const std::string& endpoint) {
    cJSON* report = Report();
    if (!report) return false;
    bool synced = false;
    ygsoul::ydp::YdpBootstrap::GetInstance().ResetSync(endpoint, report,
        [&](bool success, const ygsoul::ydp::ActivateCredentials& credentials, const std::string&) {
            synced = success && Acknowledge(credentials.reset_status);
        });
    cJSON_Delete(report);
    return synced;
}
