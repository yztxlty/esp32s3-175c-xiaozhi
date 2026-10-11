from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).parents[1]


def test_role_animation_install_is_atomic_and_rejects_unsafe_or_non_eaf_items():
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    assert 'format->valuestring, "eaf"' in source
    assert "ContentStorage::IsSafeFileName" in source
    assert "incoming_actions" in source
    assert "if (!was_active)" in source
    assert "std::remove(path.c_str())" in source
    assert "ValidateRoleImage(path.c_str(), \"eaf\")" in source
    assert 'SaveManifest(inactive_slot' in source
    assert 'SetString("role_anim_slot", inactive_slot)' in source
    assert source.index('SaveManifest(inactive_slot') < source.index('SetString("role_anim_slot", inactive_slot)')
    assert "if (!retained)" in source
    assert "std::remove(previous.path.c_str())" in source
    assert '"role_anim_slot"' in source
    assert '"role_animation_slot"' not in source


def test_boot_rejects_incomplete_or_missing_role_animation_package():
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    assert "loaded.size() != static_cast<size_t>(cJSON_GetArraySize(actions))" in source
    assert 'FILE* asset_file = fopen(path.c_str(), "rb")' in source


def test_role_animation_download_identifies_the_physical_device():
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    assert '#include "system_info.h"' in source
    assert 'http->SetHeader("Device-Id", SystemInfo::GetDeviceId().c_str())' in source
    assert "http->SetTimeout(10000)" in source


def test_role_animation_commands_report_exact_manifest_and_query_same_snapshot():
    application = (ROOT / "main/application.cc").read_text()
    assert 'strcmp(command->valuestring, "applyRoleAnimations")' in application
    assert 'strcmp(command->valuestring, "getRoleAnimations")' in application
    assert 'RoleAnimationStore::GetInstance().AddReported(reported, request_id->valuestring)' in application


def test_animation_worker_stack_is_internal_for_flash_writes():
    application = (ROOT / 'main/application.cc').read_text()
    worker = application[application.index('"role_anim_apply"'):].split(') != pdPASS', 1)[0]
    assert 'MALLOC_CAP_INTERNAL' in worker
    assert 'MALLOC_CAP_SPIRAM' not in worker


def test_role_animation_failure_reports_specific_code_and_safe_context():
    source = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    application = (ROOT / 'main/application.cc').read_text()
    for code in ('role_animation_manifest_invalid', 'role_animation_revision_conflict',
                 'role_animation_storage_insufficient', 'role_animation_download_failed',
                 'role_animation_file_invalid', 'role_animation_display_invalid',
                 'role_animation_storage_write_failed', 'role_animation_manifest_mismatch'):
        assert code in source
    assert 'failure_code' in application
    assert 'error_code = failure_code' in application
    assert 'request=%s stage=%s action=%s' in source


def test_role_animation_reports_verified_file_progress_before_final_receipt():
    source = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    application = (ROOT / 'main/application.cc').read_text()
    assert 'progress(5, "DOWNLOADING")' in source
    assert 'latest_progress = 5 + 75 * incoming_actions.size() / count' in source
    assert 'if (progress) progress(value, "DOWNLOADING")' in source
    assert 'progress(90, "VERIFYING")' in source
    assert 'cJSON_AddStringToObject(result, "status", "RUNNING")' in application
    assert 'cJSON_AddNumberToObject(result, "progress", percent)' in application


def test_animation_report_exposes_gallery_space_for_set_replacement_check():
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    reported = source[source.index("void RoleAnimationStore::AddReported"):].split("\n}", 1)[0]
    assert '"roleAnimationGalleryUsedBytes"' in reported
    assert '"roleAnimationGalleryFreeBytes"' in reported


def test_gallery_reservation_can_stage_second_set_then_release_old_one():
    code = r'''
#include "main/storage/content_storage.h"
#include <cassert>
int main() {
    ContentStorage::Stats stats{};
    stats.gallery_total_bytes = 6291456;
    stats.gallery_bytes = 3781462;
    stats.gallery_free_bytes = 2367488;
    for (size_t bytes : {324065U, 362608U, 353713U, 313378U, 318411U}) {
        assert(ContentStorage::CanReserve(stats, ContentStorage::Category::Gallery, bytes));
        stats.gallery_bytes += bytes;
        stats.gallery_free_bytes -= bytes;
    }
    assert(stats.gallery_free_bytes > 512 * 1024);
}
'''
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "gallery.cpp"
        binary = Path(directory) / "gallery"
        source.write_text(code)
        subprocess.run(["c++", "-std=c++17", "-I", str(ROOT), str(source), "-o", str(binary)], check=True)
        subprocess.run([str(binary)], check=True)


def test_failed_set_switch_restarts_previous_animation_instead_of_leaving_screen_blank():
    application = (ROOT / "main/application.cc").read_text()
    apply = application[application.index('strcmp(command->valuestring, "applyRoleAnimations")'):]
    apply = apply.split('strcmp(command->valuestring, "getRoleAnimations")', 1)[0]
    assert 'if (!succeeded) RoleAnimationStore::GetInstance().Resume()' in apply
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    resume = source[source.index('void RoleAnimationStore::Resume()'):].split('\n}', 1)[0]
    assert 'current_action_.clear()' in resume
    assert 'Show(requested_action_)' in resume


def test_animation_delivery_refuses_active_voice_before_allocating_decoder_memory():
    application = (ROOT / "main/application.cc").read_text()
    apply = application[application.index('strcmp(command->valuestring, "applyRoleAnimations")'):]
    apply = apply.split('strcmp(command->valuestring, "getRoleAnimations")', 1)[0]
    assert 'GetDeviceState() != kDeviceStateIdle || !audio_service_.IsIdle()' in apply
    assert 'role_animation_device_busy' in apply
    assert apply.index('role_animation_device_busy') < apply.index('PrepareGalleryDownload()')


def test_animation_download_does_not_block_application_event_loop_and_accepts_cancel():
    application = (ROOT / 'main/application.cc').read_text()
    store = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    callback = application[application.index('management_client_->OnMessage('):application.index('management_client_->OnHeartbeat(')]
    assert 'applyRoleAnimations' in callback
    assert 'xTaskCreateWithCaps' in callback
    assert 'cancelRoleAnimations' in application
    assert 'RequestCancel' in store
    assert 'role_animation_cancelled' in store


def test_animation_reuses_only_fully_verified_staged_files():
    store = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    assert 'VerifyExisting' in store
    assert 'expected_bytes' in store and 'sha256' in store
    assert 'skipped verified file' in store


def test_animation_download_reports_received_bytes_and_can_cancel_a_stalled_read():
    store = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    download = store[store.index('bool Download('):store.index('\n}', store.index('bool Download('))]
    assert 'http->SetTimeout(10000)' in download
    assert 'received(total)' in download
    assert 'if (cancelled())' in download[download.index('http->Read('):]
    apply = store[store.index('bool RoleAnimationStore::Apply('):store.index('\n}', store.index('bool RoleAnimationStore::Apply('))]
    assert 'received_bytes' in apply
    assert 'latest_progress' in apply


def test_animation_recovers_a_partial_transfer_without_a_new_app_task():
    source = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    apply = source[source.index('bool RoleAnimationStore::Apply('):]
    assert 'for (int attempt = 1; attempt <= 3; ++attempt)' in apply
    assert 'download attempt failed' in apply.lower()
    assert 'http->GetLastError()' in source
    assert 'heap_caps_get_free_size(MALLOC_CAP_INTERNAL)' in source


def test_animation_receipt_keeps_companion_role_and_configuration_fields():
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    reported = source[source.index("void RoleAnimationStore::AddReported"):].split("\n}", 1)[0]
    assert 'cJSON_AddStringToObject(reported, "activeRoleId"' not in reported
    assert 'cJSON_AddNumberToObject(reported, "configurationRevision"' not in reported


def test_role_animation_accepts_cloud_only_revision_bump_but_rejects_stale_revision():
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    assert 'config->valueint < companion.GetInt("cfg_rev", 0)' in source
    assert 'config->valueint != companion.GetInt("cfg_rev", 0)' not in source


def test_five_actions_are_advertised_and_dialogue_events_are_routed():
    board = (ROOT / "main/boards/common/wifi_board.cc").read_text()
    application = (ROOT / "main/application.cc").read_text()
    assert 'cJSON_AddItemToArray(actions, cJSON_CreateString("listening"))' in board
    assert 'cJSON_AddItemToArray(actions, cJSON_CreateString("speaking"))' in board
    assert 'cJSON_AddItemToArray(actions, cJSON_CreateString("thinking"))' in board
    assert 'cJSON_AddItemToArray(actions, cJSON_CreateString("idle"))' in board
    assert 'cJSON_AddItemToArray(actions, cJSON_CreateString("faint"))' in board
    assert 'cJSON_AddNumberToObject(capability, "maxActions", 5)' in board
    assert 'cJSON_AddNumberToObject(capability, "maxFileBytes", 1024 * 1024)' in board
    assert 'RoleAnimationStore::GetInstance().Show("idle")' in application
    assert 'RoleAnimationStore::GetInstance().Show("listening")' in application
    assert 'RoleAnimationStore::GetInstance().Show("thinking")' in application
    assert 'RoleAnimationStore::GetInstance().Show("speaking")' in application
    assert 'RoleAnimationStore::GetInstance().Show("faint")' in application
    assert 'is_final' in application


def test_five_action_package_fits_reported_limit_and_survives_restart():
    source = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    assert 'action == "thinking"' in source
    assert 'kMaxTotalBytes = 5 * kMaxFileBytes' in source
    assert 'kMaxFileBytes = 1024 * 1024' in source
    assert 'count > 5' in source
    assert 'cJSON_GetArraySize(actions) <= 5' in source


def test_role_switch_invalidates_old_action_package_without_touching_audio_state_machine():
    application = (ROOT / "main/application.cc").read_text()
    commit = application[application.index('strcmp(command->valuestring, "commitActiveRole")'):]
    assert 'RoleAnimationStore::GetInstance().ClearForRoleChange' in commit
    store = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    assert 'RoleVisualStore::GetInstance().LoadActive()' in store


def test_role_switch_releases_invalidated_animation_files_for_the_next_set():
    store = (ROOT / "main/device_content/role_animation_store.cc").read_text()
    clear = store[store.index("void RoleAnimationStore::ClearForRoleChange"):]
    clear = clear.split("\n}", 1)[0]
    assert "opendir(\"/gallery\")" in clear
    assert 'name.rfind("ra_", 0) == 0' in clear
    assert 'name.size() > 7' in clear
    assert 'name.substr(name.size() - 4) == ".eaf"' in clear
    assert "role_id_.empty() || role_id_ == role_id" not in clear


def test_asset_download_keeps_the_current_screen_visible_until_commit():
    board = (ROOT / "main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc").read_text()
    prepare = board[board.index("void PrepareGalleryDownload() override {"):]
    prepare = prepare.split("\n    }", 1)[0]
    assert "StopGalleryAnimation()" not in prepare
    assert "StopRoleAnimation()" not in prepare
    assert "if (launcher_transition_image_ != nullptr)" in prepare
    assert "lv_anim_delete(launcher_transition_image_, SetPanelY)" in prepare
    assert "ReleaseLauncherTransition(launcher_state_.page() != YGSoulPage::kDesktop)" in prepare


def test_actual_animation_writer_cannot_commit_after_role_clear_or_reset(tmp_path):
    """实际 Apply 下载暂停时切换角色/重置，清理必须等旧写入退出。"""
    import shutil
    compiler = shutil.which('clang++') or shutil.which('g++')
    assert compiler
    json_root = Path('/Users/yuezhenting/esp/esp-idf/components/json/cJSON')
    source = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    methods = []
    for signature in ('bool RoleAnimationStore::Apply(', 'bool RoleAnimationStore::RequestCancel(',
                      'bool RoleAnimationStore::IsApplying(', 'bool RoleAnimationStore::IsApplyingRequest(',
                      'void RoleAnimationStore::ClearForRoleChange(', 'void RoleAnimationStore::Reset(',
                      'bool RoleAnimationStore::Show(', 'void RoleAnimationStore::Resume(',
                      'void RoleAnimationStore::Restore(', 'void RoleAnimationStore::AddReported('):
        start = source.index(signature)
        methods.append(source[start:source.index('\n}', start) + 2])
    host = r'''
#include <algorithm>
#include <atomic>
#include <cassert>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <dirent.h>
#include <future>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
#include <cJSON.h>
#define private public
'''
    host += f'#include "{ROOT / "main/device_content/role_animation_store.h"}"\n#undef private\n'
    host += r'''
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGW(...) ((void)0)
#define pdMS_TO_TICKS(x) (x)
void vTaskDelay(int) {}
constexpr size_t kMaxFileBytes=1024*1024, kMaxTotalBytes=5*kMaxFileBytes;
const std::string digest(64, 'a');
std::promise<void> downloading, release_download;
std::shared_future<void> release_signal=release_download.get_future().share();
class Settings {
public:
    Settings(const char*,bool) {}
    std::string GetString(const char* key, const std::string& fallback="") {
        return std::string(key)=="active_role"?"old-role":fallback;
    }
    int GetInt(const char*,int fallback) {return fallback;}
    void SetString(const char*,const std::string&) {}
    void EraseKey(const char*) {}
};
class FactoryReset {public: static bool Pending() {return false;}};
class Display {public:
    bool ValidateRoleImage(const char*,const char*) {return true;}
    bool SetRoleImage(const char*,const char* = "") {return true;}
};
class RoleVisualStore {public:
    static RoleVisualStore& GetInstance() {static RoleVisualStore s;return s;}
    bool LoadActive() {return true;}
};
class Board {public:
    static Board& GetInstance() {static Board b;return b;}
    Display* GetDisplay() {static Display d;return &d;}
};
class ContentStorage {public:
    enum class Category {Gallery};
    struct Stats {size_t gallery_free_bytes=6291456, gallery_bytes=0;};
    static ContentStorage& GetInstance() {static ContentStorage s;return s;}
    Stats GetStats() {return {};}
    bool CanReserve(Category,size_t) {return true;}
    static bool IsSafeFileName(const char*) {return true;}
    std::string GetPath(Category,const std::string& name) {return name;}
};
bool SafeId(const std::string&) {return true;}
bool SupportedAction(const std::string&) {return true;}
bool VerifyExisting(const std::string&,const std::string&,size_t) {return false;}
std::string CanonicalManifestSha256(const cJSON*) {return digest;}
bool Download(const std::string&,const std::string& path,const std::string&,size_t,
              const char** failure,const std::function<bool()>& cancelled,
              const std::function<void(size_t)>&) {
    downloading.set_value();
    release_signal.wait();
    if (cancelled()) {*failure="role_animation_cancelled";return false;}
    FILE* f=fopen(path.c_str(),"wb");assert(f);fclose(f);return true;
}
bool RoleAnimationStore::SaveManifest(const std::string&,const cJSON*,const std::vector<Item>&) const {return true;}
'''
    host += '\n'.join(methods)
    host += r'''
int main(int argc,char**) {
    RoleAnimationStore store;
    store.role_id_="old-role";
    store.current_action_="idle";
    store.items_.push_back({"idle","old-asset",1,"old.eaf",digest,4});
    const char* json=R"({"protocolVersion":1,"roleId":"old-role","expectedConfigurationRevision":0,
    "baseRevision":0,"revision":1,"actions":[{"actionCode":"idle","assetId":"asset",
    "assetVersion":1,"fileName":"idle.eaf","format":"eaf","url":"https://example.test",
    "sizeBytes":4,"width":466,"height":466,"fps":1,"playMode":"LOOP"}]})";
    cJSON* manifest=cJSON_Parse(json);
    cJSON_AddStringToObject(manifest,"manifestSha256",digest.c_str());
    cJSON_AddStringToObject(cJSON_GetArrayItem(cJSON_GetObjectItem(manifest,"actions"),0),"sha256",digest.c_str());
    bool applied=false;
    const char* failure=nullptr;
    std::thread writer([&]{applied=store.Apply(manifest,"old-request",{},&failure);});
    downloading.get_future().wait();
    cJSON* report=cJSON_CreateObject();
    store.AddReported(report);
    assert(cJSON_GetObjectItem(report,"roleAnimationRevision")->valueint==0);
    assert(cJSON_GetArraySize(cJSON_GetObjectItem(report,"actions"))==1);
    cJSON_Delete(report);
    assert(!store.Show("idle"));
    std::promise<void> cleanup_started;
    auto cleanup=std::async(std::launch::async,[&]{
        cleanup_started.set_value();
        if(argc==1) store.ClearForRoleChange("new-role");
        else if(argc==2) store.Reset();
        else if(argc==3) assert(store.RequestCancel("old-request"));
        else store.ClearForRoleChange("old-role");
    });
    cleanup_started.get_future().wait();
    const bool cleared_during_write=cleanup.wait_for(std::chrono::milliseconds(80))==std::future_status::ready;
    release_download.set_value();
    writer.join();
    assert(cleanup.wait_for(std::chrono::seconds(2))==std::future_status::ready);
    cleanup.get();
    cJSON_Delete(manifest);
    assert(argc>=3 || !cleared_during_write);
    if(argc==4) {assert(applied && failure==nullptr && store.revision_==1);return 0;}
    assert(!applied && failure && std::string(failure)=="role_animation_cancelled");
    assert(store.revision_==0 && store.last_request_id_.empty());
    assert(store.items_.size()==(argc==3?1U:0U));
    store.Resume();
}
'''
    (tmp_path / 'host.cc').write_text(host)
    subprocess.run([compiler.replace('++', ''), '-c', str(json_root / 'cJSON.c'), '-o', str(tmp_path / 'json.o')], check=True)
    binary = tmp_path / 'host'
    subprocess.run([compiler, '-std=c++17', '-pthread', '-I', str(json_root),
                    str(tmp_path / 'host.cc'), str(tmp_path / 'json.o'), '-o', str(binary)], check=True)
    for scenario in ([], ['reset'], ['cancel', 'only'], ['same', 'role', 'preserve']):
        subprocess.run([str(binary), *scenario], cwd=tmp_path, timeout=5, check=True)


def test_actual_clear_gallery_never_formats_while_animation_worker_is_active(tmp_path):
    app = (ROOT / 'main/application.cc').read_text()
    branch = app.split('} else if (strcmp(command->valuestring, "clearGallery") == 0) {', 1)[1]
    branch = branch.split('} else if (strcmp(command->valuestring, "unbind") == 0)', 1)[0]
    code = r'''
#include <atomic>
#include <cassert>
#include <cstring>
int format_calls=0;
class Display {public: void PrepareGalleryDownload() {} void RefreshGallery() {}};
class Board {public: Display* GetDisplay() {static Display d;return &d;}};
class ContentStorage {public:
    static ContentStorage& GetInstance() {static ContentStorage s;return s;}
    bool FormatGallery() {++format_calls;return true;}
};
class GalleryStore {public:
    static GalleryStore& GetInstance() {static GalleryStore s;return s;} void Reset() {}
};
class RoleAnimationStore {public:
    static RoleAnimationStore& GetInstance() {static RoleAnimationStore s;return s;}
    void Reset() {} void Resume() {}
};
void clear(bool worker_active) {
    Board board;
    std::atomic_bool animation_worker_active_{worker_active};
    bool succeeded=false,command_changes_telemetry=false;
    const char* error_code=nullptr;
'''
    code += branch
    code += r'''
    if(worker_active) {
        assert(format_calls==0 && !succeeded && error_code);
        assert(strcmp(error_code,"role_animation_device_busy")==0);
        assert(animation_worker_active_);
    } else {
        assert(format_calls==1 && succeeded && command_changes_telemetry);
        assert(!animation_worker_active_);
    }
}
int main() {clear(true);clear(false);}
'''
    source = tmp_path / 'clear.cc'
    binary = tmp_path / 'clear'
    source.write_text(code)
    subprocess.run(['c++', '-std=c++17', str(source), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], timeout=5, check=True)


def test_actual_action_display_priority_and_download_state(tmp_path):
    """运行真实存储方法，验证图片回退与下载期间的状态没有覆盖实际动作。"""
    source = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    methods = []
    for signature in ('bool RoleAnimationStore::Show(', 'void RoleAnimationStore::Resume(',
                      'void RoleAnimationStore::Restore('):
        start = source.index(signature)
        methods.append(source[start:source.index('\n}', start) + 2])
    host = r'''
#include <algorithm>
#include <cassert>
#include <string>
#include <vector>
#include <mutex>
#include <atomic>
#include <functional>
#define private public
'''
    host += f'#include "{ROOT / "main/device_content/role_animation_store.h"}"\n#undef private\n'
    host += r'''
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGW(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
std::string visible;
int calls=0;
bool applying=false;
class FactoryReset {public: static bool Pending() {return false;}};
class Settings {public: Settings(const char*,bool) {} std::string GetString(const char*) {return "photo";}};
class Display {public:
    bool SetRoleImage(const char* path,const char* = "jpg") {
        ++calls;
        if(std::string(path)=="broken.eaf") {visible.clear();return false;}
        visible=path;return true;
    }
};
class Board {public: static Board& GetInstance() {static Board b;return b;}
    Display* GetDisplay() {static Display d;return &d;}};
class RoleVisualStore {public: static RoleVisualStore& GetInstance() {static RoleVisualStore s;return s;}
    void LoadActive() {visible="photo.jpg";}};
bool RoleAnimationStore::IsApplying() const {return applying;}
'''
    host += '\n'.join(methods)
    host += r'''
int main(int argc,char**) {
    RoleAnimationStore store;
    store.items_={{"idle","",1,"idle.eaf","",1}, {"listening","",1,"listen.eaf","",1},
                  {"speaking","",1,"speak.eaf","",1}, {"thinking","",1,"think.eaf","",1}};
    if(argc==1) {
        store.Resume(); assert(visible=="idle.eaf");
        for(const char* state : {"listening","thinking","speaking","idle"}) assert(store.Show(state));
        assert(visible=="idle.eaf");
        store.Show("speaking");visible="photo.jpg";store.Resume();assert(visible=="speak.eaf");
        store.Restore();assert(visible=="idle.eaf");
        store.Show("faint");assert(visible=="idle.eaf");
        store.items_.clear();store.Resume();assert(visible=="photo.jpg");
    } else if(argc==2) {
        store.Show("idle");applying=true;
        assert(!store.Show("speaking"));applying=false;
        store.Resume();assert(visible=="speak.eaf");
    } else {
        store.Show("idle");
        store.items_[1].path="broken.eaf";
        store.Show("listening");assert(visible=="idle.eaf");
    }
}
'''
    program = tmp_path / 'actions.cc'
    binary = tmp_path / 'actions'
    program.write_text(host)
    subprocess.run(['c++', '-std=c++17', str(program), '-o', str(binary)], check=True)
    for args in ([], ['download'], ['broken', 'action']):
        subprocess.run([str(binary), *args], check=True, timeout=5)


def test_same_role_visual_commit_restores_animation_after_photo_display():
    source = (ROOT / 'main/device_content/role_animation_store.cc').read_text()
    clear = source.split('void RoleAnimationStore::ClearForRoleChange(', 1)[1]
    same_role = clear.split('if (!role_id_.empty() && role_id_ == role_id) {', 1)[1].split('}', 1)[0]
    assert 'Resume();' in same_role
