from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_reset_success_requires_durable_marker_and_actual_cleanup():
    app = (ROOT / 'main/application.cc').read_text()
    branch = app.split('} else if (strcmp(command->valuestring, "factoryReset") == 0) {', 1)[1].split('} else {', 1)[0]
    assert 'FactoryReset::Begin' in branch
    assert 'FactoryReset::Cleanup' in branch
    assert 'FactoryReset::SaveBindingVersion' not in branch
    assert 'succeeded = true' not in branch
    assert branch.index('FactoryReset::Begin') < branch.index('FactoryReset::Cleanup')
    assert 'succeeded = FactoryReset::Pending() && FactoryReset::Cleanup()' in branch


def test_pending_reset_blocks_new_management_connection_and_content():
    app = (ROOT / 'main/application.cc').read_text()
    activation = app.split('void Application::ActivationTask()', 1)[1].split('void Application::CheckAssetsVersion()', 1)[0]
    assert activation.index('FactoryReset::Sync') < activation.index('InitializeManagementClient()')
    assert activation.index('FactoryReset::Sync') < activation.index('FactoryReset::Cleanup')
    assert 'if (!FactoryReset::Pending()) break;' in activation
    assert 'reset_in_progress' in app


def test_reset_sync_uses_fresh_v2_proof_and_opaque_binding():
    source = (ROOT / 'main/protocols/ydp_bootstrap.cc').read_text()
    assert '"/ydp/v1/device/reset-sync"' in source
    assert '"resetContext"' in source
    assert '"bindingVersion"' in source
    assert 'FactoryReset::SaveBindingVersion' in source
    assert 'cJSON_AddItemToObject(proof_request, "reset"' in source


def test_storage_reset_preserves_factory_partitions_and_checks_both_user_partitions():
    source = (ROOT / 'main/storage/content_storage.cc').read_text()
    assert 'bool ContentStorage::ResetUserContent()' in source
    reset = source.split('bool ContentStorage::ResetUserContent()', 1)[1].split('bool ContentStorage::CanReserve', 1)[0]
    assert 'kMountPoint, kPartitionLabel' in reset
    assert 'FormatGallery()' in reset
    assert 'EnsureDirectories()' in reset
    assert 'assets' not in reset and 'factory' not in reset


def test_actual_cpp_journal_survives_faults_and_reuses_original_generation(tmp_path, stale_binding=False):
    import subprocess
    import shutil

    compiler = shutil.which('clang++') or shutil.which('g++')
    assert compiler, 'C++ host compiler is required'
    json_root = Path('/Users/yuezhenting/esp/esp-idf/components/json/cJSON')
    assert (json_root / 'cJSON.c').is_file()
    common = r'''
#pragma once
#include <string>
#include <map>
#include <cstring>
#include <cstdlib>
#include <cstddef>
#include <cJSON.h>
using nvs_handle_t = unsigned;
constexpr int ESP_OK=0, ESP_ERR_NVS_NOT_FOUND=1, NVS_READWRITE=1, NVS_READONLY=0;
extern std::map<std::string, std::map<std::string, std::string>> durable;
extern std::map<unsigned, std::string> handles;
extern bool commit_ok, cleanup_ok, display_ok, read_error, binding_read_error, cloud_ok;
extern std::string status, captured, fail_commit_ns;
extern bool pairing_error, worker_stopped, transfer_stopped;
extern int format_calls;
inline int nvs_open(const char* ns, int mode, unsigned* h) {
    if (!mode && read_error) return 2;
    if (!mode && !durable.count(ns)) return ESP_ERR_NVS_NOT_FOUND;
    *h=handles.size()+1; handles[*h]=ns; return ESP_OK;
}
extern std::map<unsigned, std::map<std::string, std::string>> writes;
inline int nvs_get_str(unsigned h,const char* key,char* value,size_t* size) {
    if (binding_read_error && handles[h]=="reset_binding") return 2;
    auto& items=durable[handles[h]];
    if (!items.count(key)) return ESP_ERR_NVS_NOT_FOUND;
    const auto& s=items[key];
    if (value) std::memcpy(value,s.c_str(),s.size()+1);
    *size=s.size()+1; return ESP_OK;
}
inline int nvs_set_str(unsigned h,const char* key,const char* value) {
    if (!writes.count(h)) writes[h]=durable[handles[h]];
    writes[h][key]=value; return ESP_OK;
}
inline int nvs_set_u8(unsigned h,const char* key,unsigned char value) {
    if (pairing_error) return 2;
    return nvs_set_str(h,key,value ? "1" : "0");
}
inline int nvs_commit(unsigned h) {
    if (!commit_ok || handles[h]==fail_commit_ns) return 2;
    if (writes.count(h)) durable[handles[h]]=writes[h];
    return ESP_OK;
}
inline void nvs_close(unsigned h) { writes.erase(h); handles.erase(h); }
inline int nvs_erase_all(unsigned h) { writes[h].clear(); return ESP_OK; }
inline int nvs_erase_key(unsigned h,const char* key) {
    writes[h]=durable[handles[h]]; return writes[h].erase(key)?ESP_OK:ESP_ERR_NVS_NOT_FOUND;
}
class Display {
public:
    bool PrepareFactoryReset() { return display_ok; }
    void SetRoleImage(const char*) {}
    void RefreshWatchFace() {}
};
class Board {
public:
    static Board& GetInstance() { static Board b; return b; }
    Display* GetDisplay() { static Display d; return &d; }
};
class ContentStorage {
public:
    static ContentStorage& GetInstance() { static ContentStorage s; return s; }
    bool CancelTransfer() { return transfer_stopped; }
    bool ResetUserContent() { ++format_calls; return cleanup_ok; }
};
class GalleryStore {
public:
    static GalleryStore& GetInstance() { static GalleryStore s; return s; }
    void Reset() {}
};
class RoleAnimationStore {
public:
    static RoleAnimationStore& GetInstance() { static RoleAnimationStore s; return s; }
    bool StopForFactoryReset() { return worker_stopped; }
    void Reset() {}
};
namespace ygsoul::ydp {
struct ActivateCredentials { std::string reset_status; };
class YdpBootstrap {
public:
    static YdpBootstrap& GetInstance() { static YdpBootstrap s; return s; }
    template<typename Callback> void ResetSync(const std::string&,const cJSON* report,Callback callback) {
        char* json=cJSON_PrintUnformatted(report); captured=json; cJSON_free(json);
        callback(cloud_ok, ActivateCredentials{status}, std::string());
    }
};
}
'''
    (tmp_path / 'mock.h').write_text(common)
    for name in ('nvs.h', 'board.h', 'display.h', 'role_animation_store.h', 'gallery_store.h',
                 'watch/watch_face_store.h', 'storage/content_storage.h', 'protocols/ydp_bootstrap.h'):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('#include "mock.h"\n')
    shutil.copyfile(ROOT / 'main/device_content/factory_reset.cc', tmp_path / 'factory_reset.cc')
    shutil.copyfile(ROOT / 'main/device_content/factory_reset.h', tmp_path / 'factory_reset.h')
    (tmp_path / 'host.cc').write_text(r'''
#include "mock.h"
#include "factory_reset.h"
#include <cassert>
std::map<std::string, std::map<std::string, std::string>> durable;
std::map<unsigned, std::string> handles;
std::map<unsigned, std::map<std::string, std::string>> writes;
bool commit_ok=true, cleanup_ok=true, display_ok=true, read_error=false, binding_read_error=false, cloud_ok=true;
std::string status="APPLIED", captured, fail_commit_ns;
bool pairing_error=false, worker_stopped=true, transfer_stopped=true;
int format_calls=0;
int main() {
    assert(!FactoryReset::Pending());
    assert(!FactoryReset::Begin("missing", "DEVICE"));
    assert(FactoryReset::SaveBindingVersion("2026-10-10T01:02:03.004Z"));
    commit_ok=false;
    assert(!FactoryReset::Begin("reset-1", "DEVICE"));
    assert(!FactoryReset::Pending());
    commit_ok=true;
    assert(FactoryReset::Begin("reset-1", "DEVICE"));
    assert(FactoryReset::Pending());
    assert(!FactoryReset::Begin("another-reset", "APP", "new-owner"));
    assert(!FactoryReset::Acknowledge("APPLIED"));
    assert(FactoryReset::Pending());
    transfer_stopped=false;
    assert(!FactoryReset::Cleanup());
    assert(format_calls==0);
    assert(FactoryReset::Pending());
    transfer_stopped=true;
    cleanup_ok=false;
    assert(!FactoryReset::Cleanup());
    assert(!FactoryReset::Sync("https://device.example"));
    assert(captured.find("FAILED")!=std::string::npos);
    assert(captured.find("2026-10-10T01:02:03.004Z")!=std::string::npos);
    assert(captured.find("2026-10-11") == std::string::npos);
    assert(FactoryReset::Pending());
    cleanup_ok=true;
    commit_ok=false;
    assert(!FactoryReset::Cleanup());
    commit_ok=true;
    assert(FactoryReset::Cleanup());
    status="RETRY";
    assert(!FactoryReset::Sync("https://device.example"));
    assert(FactoryReset::Pending());
    assert(FactoryReset::MarkNetworkCleared());
    assert(FactoryReset::SaveBindingVersion("2026-10-11T09:08:07.006Z"));
    assert(FactoryReset::Pending());
    status="SUPERSEDED";
    commit_ok=false;
    assert(!FactoryReset::Sync("https://device.example"));
    assert(FactoryReset::Pending());
    commit_ok=true;
    assert(FactoryReset::Sync("https://device.example"));
    assert(!FactoryReset::Pending());
    assert(captured.find("reset-1")!=std::string::npos);
    assert(captured.find("COMPLETED")!=std::string::npos);
    assert(durable["reset_binding"]["version"]=="2026-10-11T09:08:07.006Z");
    assert(FactoryReset::Begin("power-loss-window", "DEVICE"));
    assert(FactoryReset::Cleanup());
    status="APPLIED";
    assert(FactoryReset::Sync("https://device.example"));
    assert(FactoryReset::Pending());
    assert(!FactoryReset::NetworkCleared());
    assert(FactoryReset::Begin("power-loss-window", "DEVICE"));
    assert(FactoryReset::MarkNetworkCleared());
    assert(!FactoryReset::Pending());
    assert(FactoryReset::Begin("worker-inflight", "DEVICE"));
    durable["companion"]["user-setting"]="preserve";
    worker_stopped=false; format_calls=0;
    assert(!FactoryReset::Cleanup());
    assert(format_calls==0);
    assert(durable["companion"]["user-setting"]=="preserve");
    assert(durable["ygsoul_reset"]["report"].find("FAILED")!=std::string::npos);
    assert(!FactoryReset::Acknowledge("SUPERSEDED"));
    assert(FactoryReset::Pending());
    worker_stopped=true;
    assert(FactoryReset::Cleanup());
    assert(format_calls==1);
    assert(FactoryReset::MarkNetworkCleared());
    assert(FactoryReset::Sync("https://device.example"));
    assert(FactoryReset::Begin("corrupt-test", "DEVICE"));
    assert(FactoryReset::Cleanup());
    const std::string valid=durable["ygsoul_reset"]["report"];
    for (int corruption=0; corruption<8; ++corruption) {
        cJSON* report=cJSON_Parse(valid.c_str());
        cJSON* cleanup=cJSON_GetObjectItem(report, "cleanup");
        if (corruption==0) cJSON_ReplaceItemInObject(cleanup, "resources", cJSON_CreateBool(false));
        if (corruption==1) cJSON_ReplaceItemInObject(cleanup, "settings", cJSON_CreateString("true"));
        if (corruption==2) cJSON_DeleteItemFromObject(report, "cleanup");
        if (corruption==3) cJSON_ReplaceItemInObject(report, "bindingVersion", cJSON_CreateString(""));
        if (corruption==4) cJSON_ReplaceItemInObject(report, "source", cJSON_CreateString("OTHER"));
        if (corruption==5) cJSON_ReplaceItemInObject(report, "operation", cJSON_CreateString("REBOOT"));
        if (corruption==6) cJSON_ReplaceItemInObject(report, "stage", cJSON_CreateString("OTHER"));
        if (corruption==7) cJSON_DeleteItemFromObject(report, "bindingVersion");
        char* text=cJSON_PrintUnformatted(report);
        durable["ygsoul_reset"]["report"]=text; cJSON_free(text); cJSON_Delete(report);
        const std::string corrupt=durable["ygsoul_reset"]["report"];
        durable["ygsoul_reset"]["network_done"]="1";
        assert(FactoryReset::Pending());
        assert(!FactoryReset::Cleanup());
        assert(!FactoryReset::Sync("https://device.example"));
        assert(!FactoryReset::Acknowledge("APPLIED"));
        assert(!FactoryReset::Acknowledge("SUPERSEDED"));
        assert(!FactoryReset::NetworkCleared());
        assert(!FactoryReset::MarkNetworkCleared());
        assert(!FactoryReset::Begin("corrupt-test", "DEVICE"));
        assert(durable["ygsoul_reset"]["report"]==corrupt);
    }
    durable["ygsoul_reset"].erase("report");
    durable["ygsoul_reset"]["network_done"]="1";
    assert(FactoryReset::Pending());
    assert(!FactoryReset::Begin("new-task", "DEVICE"));
    assert(!FactoryReset::NetworkCleared());
    durable["ygsoul_reset"]["report"]=valid;
    read_error=true;
    assert(FactoryReset::Pending());
    assert(!FactoryReset::Begin("new-task", "DEVICE"));
    assert(!FactoryReset::Cleanup());
    assert(!FactoryReset::Sync("https://device.example"));
    assert(!FactoryReset::MarkNetworkCleared());
    read_error=false;
    durable["ygsoul_reset"].erase("network_done");
    for (const char* ns : {"wifi", "management", "websocket", "mqtt"}) {
        durable[ns]["old"]="public-test-value";
        fail_commit_ns=ns;
        assert(!FactoryReset::EraseNamespacesAndPairing());
        assert(!durable["ygsoul_reset"].count("network_done"));
        assert(FactoryReset::Pending());
    }
    fail_commit_ns.clear();
    pairing_error=true;
    assert(!FactoryReset::EraseNamespacesAndPairing());
    assert(!durable["ygsoul_reset"].count("network_done"));
    pairing_error=false;
    assert(FactoryReset::EraseNamespacesAndPairing());
    assert(durable["wifi"].size()==1 && durable["wifi"]["pair_pending"]=="1");
    assert(durable["management"].empty() && durable["websocket"].empty() && durable["mqtt"].empty());
    assert(!durable["ygsoul_reset"].count("network_done"));
}
''')
    if stale_binding:
        # Follow the actual APP caller sequence, including ignored STARTED result.
        host = tmp_path / 'host.cc'
        scenario = r'''
    assert(FactoryReset::SaveBindingVersion("2026-10-11T09:08:07.006Z"));
    assert(!FactoryReset::Begin("late-old-owner-task", "APP", "2026-10-10T01:02:03.004Z"));
    assert(!FactoryReset::Pending() && format_calls==0);
    assert(durable["reset_binding"]["version"]=="2026-10-11T09:08:07.006Z");
    binding_read_error=true;
    assert(!FactoryReset::Begin("unreadable-current-binding", "APP", "2026-10-11T09:08:07.006Z"));
    binding_read_error=false;
    assert(FactoryReset::Begin("superseded-before-cleanup", "DEVICE"));
    durable["wifi"]["ssid"]="new-owner-wifi";
    durable["companion"]["user-setting"]="preserve";
    status="SUPERSEDED";
    commit_ok=false;
    assert(!FactoryReset::Sync("https://device.example"));
    assert(FactoryReset::Pending());
    assert(durable["ygsoul_reset"]["report"].find("STARTED")!=std::string::npos);
    commit_ok=true;
    for (const char* marker : {"1", ""}) {
        durable["ygsoul_reset"]["network_done"]=marker;
        assert(!FactoryReset::Sync("https://device.example"));
        assert(FactoryReset::Pending());
    }
    durable["ygsoul_reset"].erase("network_done");
    assert(FactoryReset::Sync("https://device.example"));
    assert(!FactoryReset::Pending());
    assert(!FactoryReset::Cleanup());
    assert(!FactoryReset::EraseNamespacesAndPairing());
    assert(format_calls==0);
    assert(durable["wifi"]["ssid"]=="new-owner-wifi");
    assert(durable["companion"]["user-setting"]=="preserve");
    return 0;
'''
        if stale_binding == 'completed':
            scenario = r'''
    assert(FactoryReset::SaveBindingVersion("2026-10-10T01:02:03.004Z"));
    assert(FactoryReset::Begin("completed-old-owner-task", "DEVICE"));
    assert(FactoryReset::Cleanup());
    assert(FactoryReset::SaveBindingVersion("2026-10-11T09:08:07.006Z"));
    durable["wifi"]["ssid"]="new-owner-wifi";
    assert(!FactoryReset::EraseNamespacesAndPairing());
    assert(!FactoryReset::MarkNetworkCleared());
    binding_read_error=true;
    assert(!FactoryReset::EraseNamespacesAndPairing());
    assert(!FactoryReset::Acknowledge("SUPERSEDED"));
    binding_read_error=false;
    status="SUPERSEDED";
    assert(FactoryReset::Sync("https://device.example"));
    if (!FactoryReset::NetworkCleared()) FactoryReset::EraseNamespacesAndPairing();
    assert(durable["wifi"]["ssid"]=="new-owner-wifi");
    assert(!FactoryReset::Pending());
    assert(!durable["ygsoul_reset"].count("network_done"));
    return 0;
'''
        if stale_binding == 'boot':
            scenario = r'''
    assert(FactoryReset::SaveBindingVersion("2026-10-10T01:02:03.004Z"));
    assert(FactoryReset::Begin("power-loss-before-cleanup", "DEVICE"));
    assert(FactoryReset::SaveBindingVersion("2026-10-11T09:08:07.006Z"));
    durable["wifi"]["ssid"]="new-owner-wifi";
    durable["companion"]["user-setting"]="preserve";
    cloud_ok=false; // Transport failure cannot authorize old cleanup.
    assert(!FactoryReset::Sync("https://device.example"));
    assert(!FactoryReset::Cleanup());
    assert(!FactoryReset::EraseNamespacesAndPairing());
    assert(format_calls==0 && FactoryReset::Pending());
    assert(durable["wifi"]["ssid"]=="new-owner-wifi");
    assert(durable["companion"]["user-setting"]=="preserve");
    assert(durable["ygsoul_reset"]["report"].find("STARTED")!=std::string::npos);
    return 0;
'''
        host.write_text(host.read_text().replace('int main() {', 'int main() {' + scenario, 1))
    subprocess.run([compiler.replace('++', ''), '-c', str(json_root / 'cJSON.c'), '-o', str(tmp_path / 'json.o')], check=True)
    subprocess.run([compiler, '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', str(tmp_path),
                    '-I', str(json_root), str(tmp_path / 'factory_reset.cc'), str(tmp_path / 'host.cc'),
                    str(tmp_path / 'json.o'), '-o', str(tmp_path / 'host')], check=True)
    subprocess.run([str(tmp_path / 'host')], check=True)


def test_physical_settings_restore_entry_uses_device_source_and_preserves_reboot():
    board = (ROOT / 'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc').read_text()
    app = (ROOT / 'main/application.cc').read_text()
    assert '长按还原系统' in board
    assert 'RequestFactoryReset();' in board
    assert 'LV_EVENT_LONG_PRESSED' in board
    local = app.split('void Application::RequestFactoryReset()', 1)[1].split('void Application::RefreshVoiceSessionAfterRoleChange()', 1)[0]
    assert 'FactoryReset::Begin(reset_id, "DEVICE")' in local
    assert local.index('FactoryReset::Begin') < local.index('FactoryReset::Cleanup')
    assert local.index('if (!FactoryReset::Pending())') < local.index('FactoryReset::Cleanup')
    assert local.index('device.offline') < local.index('CompleteFactoryResetNetwork()')
    assert '"syncStatus"' in (ROOT / 'main/protocols/ydp_bootstrap.cc').read_text()


def test_success_ack_has_two_verified_cleanup_results_before_network_wipe():
    app = (ROOT / 'main/application.cc').read_text()
    report = app.split('cJSON_AddBoolToObject(reported, "factoryReset", true);', 1)[1].split('\n        }', 1)[0]
    assert 'cJSON_AddBoolToObject(cleanup, "resources", true)' in report
    assert 'cJSON_AddBoolToObject(cleanup, "settings", true)' in report
    tail = app.split('factoryReset ACK sent, wiping wifi after flush', 1)[1].split('\n}\n', 1)[0]
    assert tail.index('device.offline') < tail.index('FactoryReset::Sync') < tail.index('CompleteFactoryResetNetwork()')


def test_network_completion_requires_checked_nvs_wipe_before_marker_confirmation():
    app = (ROOT / 'main/application.cc').read_text()
    network = app.split('void Application::CompleteFactoryResetNetwork()', 1)[1].split('void Application::RequestFactoryReset()', 1)[0]
    assert 'ReplaceSsidList({}, false)' in network
    assert 'Settings' not in network
    assert network.index('if (!FactoryReset::EraseNamespacesAndPairing())') < network.index('FactoryReset::MarkNetworkCleared()')
    assert 'Reboot();\n        return;' in network
    assert network.index('if (!FactoryReset::Pending()) return;') < network.index('EraseNamespacesAndPairing')
    assert network.index('EraseNamespacesAndPairing') < network.index('ReplaceSsidList({}, false)')


def test_actual_writer_lease_waits_for_exit_and_times_out_without_formatting(tmp_path):
    import subprocess
    import shutil
    source = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    method = source.split('bool RoleAnimationStore::StopForFactoryReset()', 1)[1].split('\n}', 1)[0]
    apply = source.split('bool RoleAnimationStore::Apply(', 1)[1].split('auto cancelled', 1)[0]
    assert 'std::lock_guard<std::timed_mutex> write_lock(reset_write_mutex_)' in apply
    assert 'reset_requested_.load() || FactoryReset::Pending()' in apply
    assert ('return cancel_requested_ || FactoryReset::Pending();' in source or
            'if (FactoryReset::Pending()) { ok = false; break; }' in source)
    host = '#include <chrono>\n#include <atomic>\n#include <functional>\n#include <mutex>\n#include <string>\n#include <vector>\n#include <thread>\n#include <cassert>\n#define private public\n'
    host += f'#include "{ROOT / "main/device_content/role_animation_store.h"}"\n#undef private\n'
    host += 'bool RoleAnimationStore::StopForFactoryReset()' + method + '\n}\n'
    host += r'''
int main() {
    RoleAnimationStore store;
    std::atomic_bool started{false}, exited{false};
    std::thread worker([&] {
        std::lock_guard<std::timed_mutex> lease(store.reset_write_mutex_);
        started=true;
        std::this_thread::sleep_for(std::chrono::milliseconds(40));
        exited=true;
    });
    while (!started) std::this_thread::yield();
    assert(store.StopForFactoryReset());
    assert(exited && store.reset_requested_.load());
    worker.join();
    store.reset_write_mutex_.lock();
    assert(!store.StopForFactoryReset());
    store.reset_write_mutex_.unlock();
}
'''
    (tmp_path / 'host.cc').write_text(host)
    compiler = shutil.which('clang++') or shutil.which('g++')
    subprocess.run([compiler, '-std=c++17', '-pthread', str(tmp_path / 'host.cc'), '-o', str(tmp_path / 'host')], check=True)
    subprocess.run([str(tmp_path / 'host')], check=True, timeout=25)


def test_superseded_app_reset_preserves_current_binding_resources(tmp_path):
    test_actual_cpp_journal_survives_faults_and_reuses_original_generation(tmp_path, stale_binding=True)


def test_boot_old_journal_new_binding_and_cloud_failure_preserves_resources(tmp_path):
    test_actual_cpp_journal_survives_faults_and_reuses_original_generation(tmp_path, stale_binding='boot')


def test_completed_old_reset_superseded_preserves_new_binding_network(tmp_path):
    test_actual_cpp_journal_survives_faults_and_reuses_original_generation(tmp_path, stale_binding='completed')
