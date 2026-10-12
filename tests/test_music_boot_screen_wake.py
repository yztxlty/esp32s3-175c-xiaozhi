"""编译运行实际 BOOT 回调，保护播放器熄屏后的首次按键语义。"""
from pathlib import Path
import subprocess


ROOT = Path(__file__).parents[1]
BOARD = ROOT / 'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc'


def test_boot_callback_uses_shared_state_dispatch():
    # 实际分发行为由 test_physical_buttons 的编译执行覆盖，板级只提交输入。
    source=BOARD.read_text()
    sampling=source[source.index('    void HandlePwrButton() {'):source.index('    void InitializePwrButton()')]
    assert 'gpio_get_level(BOOT_BUTTON_GPIO)' in sampling
    assert 'physical_buttons_.Poll' in sampling
    assert 'app.HandlePhysicalButton(action)' in sampling
    assert 'boot_button_.OnClick' not in source


def test_player_query_reads_actual_launcher_page_under_display_lock():
    source = BOARD.read_text()
    start = source.index('    bool IsMusicPlayerPage() override {')
    query = source[start:source.index('\n    }', start)]
    assert 'DisplayLockGuard lock(this)' in query
    assert 'launcher_state_.page() == YGSoulPage::kMusicPlayer' in query


def test_actual_role_image_updates_preserve_music_player(tmp_path):
    source = BOARD.read_text()
    method = source[source.index('    virtual bool SetRoleImage('):source.index('    virtual void SetStatus(')]
    method = method.replace(' override', '')
    helper = ''
    if '    void ShowUpdatedRoleImage() {' in source:
        start = source.index('    void ShowUpdatedRoleImage() {')
        helper = source[start:source.index('\n    }', start) + 6]
    program = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>

#define ESP_LOGW(...)
inline unsigned heap_caps_get_free_size(int){return 1000000;}
inline unsigned heap_caps_get_largest_free_block(int){return 1000000;}
constexpr int MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2, ESP_OK=0;
constexpr int DISPLAY_WIDTH=466, DISPLAY_HEIGHT=466, LV_COLOR_FORMAT_RGB565=1, LV_OBJ_FLAG_HIDDEN=1;
using esp_err_t=int;
struct lv_img_dsc_t { struct { int w=1, h=1, stride=2, cf=1; } header; const uint8_t* data=nullptr; unsigned data_size=2; };
inline int decoders=0, decoder_limit=1;
inline bool frozen_visible=false;
inline bool paused=false, foreground=false;
inline bool fragmented=false;
inline void* heap_caps_malloc(size_t size,int) { return fragmented && decoders>0 && size>2 ? nullptr : std::malloc(size); }
inline void heap_caps_free(void* p) { std::free(p); }
inline void lv_image_set_src(void*, const void*) {}
inline void lv_obj_clear_flag(void*,int) {}
inline void lv_obj_add_flag(void*,int) {}
inline void lv_obj_remove_flag(void*,int) {frozen_visible=true;}
inline void lv_obj_center(void*) {}
inline void lv_image_set_scale(void*,unsigned) {}
inline unsigned lv_image_get_scale(void*) {return 256;}
inline void* lv_screen_active() { return nullptr; }
inline void* lv_eaf_create(void*) { ++decoders; return reinterpret_cast<void*>(4); }
inline void lv_eaf_set_src(void*,const void*) {}
inline void lv_eaf_set_loop_count(void*,int) {}
inline bool eaf_loaded=true;
inline bool lv_eaf_is_loaded(void*) { return eaf_loaded && decoders<=decoder_limit; }
inline void lv_obj_delete(void*) {--decoders;}
inline const void* lv_image_get_src(void*) { static uint8_t pixels[]={0x55,0xaa};static lv_img_dsc_t image;image.data=pixels;return &image; }
inline void lv_eaf_pause(void*) { paused=true; }
inline void lv_obj_move_foreground(void*) { foreground=true; }
inline int jpeg_to_image(const uint8_t*,size_t,uint8_t** data,size_t* size,size_t* width,size_t* height,size_t* stride) {
    *data=static_cast<uint8_t*>(std::malloc(2)); *size=2; *width=*height=1; *stride=2; return ESP_OK;
}
struct LvglAllocatedImage {
    void* data=nullptr;
    LvglAllocatedImage()=default;
    LvglAllocatedImage(void* p,size_t,size_t,size_t,size_t,int):data(p) {}
    ~LvglAllocatedImage() { std::free(data); }
    const void* image_dsc() { return nullptr; }
};
struct LvglRawImage {
    LvglRawImage(void*,size_t) {}
    const void* image_dsc() { return nullptr; }
};
struct DisplayLockGuard {
    template<class T> DisplayLockGuard(T*) {}
    operator bool() const { return true; }
};
    enum class YGSoulPage { kMusicPlayer, kDesktop, kGallery, kWatch };
struct Launcher {
    YGSoulPage current=YGSoulPage::kMusicPlayer;
    YGSoulPage page() const { return current; }
    void Home() { current=YGSoulPage::kDesktop; }
};
enum { kDeviceStateStarting, kDeviceStateWifiConfiguring, kDeviceStateActivating, kDeviceStateIdle };
struct Application { int state=kDeviceStateStarting; static Application& GetInstance(){static Application app;return app;} int GetDeviceState(){return state;} };
struct TestDisplay {
    Launcher launcher_state_;
    void* ygsoul_image_=reinterpret_cast<void*>(1);
    void* ygsoul_mouth_image_=reinterpret_cast<void*>(2);
    void* launcher_panel_=reinterpret_cast<void*>(3);
    void* ygsoul_role_animation_=nullptr;
    void* ygsoul_role_animation_bytes_=nullptr;
    std::unique_ptr<LvglRawImage> ygsoul_role_animation_asset_;
    std::unique_ptr<LvglAllocatedImage> ygsoul_companion_;
    bool custom_role_image_=false;
    bool showing_boot_logo_=false;
    int hidden=0, companion_shown=0, stopped=0;
    ~TestDisplay() { std::free(ygsoul_role_animation_bytes_); }
    bool IsSetupUICalled() { return true; }
    std::unique_ptr<LvglAllocatedImage> LoadYGSoulAsset(const char*) { return std::make_unique<LvglAllocatedImage>(); }
    void StopRoleAnimation() { ++stopped; if(ygsoul_role_animation_)lv_obj_delete(ygsoul_role_animation_); ygsoul_role_animation_=nullptr;std::free(ygsoul_role_animation_bytes_);ygsoul_role_animation_bytes_=nullptr; }
    void StopYGSoulSpeakingAnimation() {}
    void ShowYGSoulCompanion() { ++companion_shown; }
    void HideLauncher() { ++hidden; ShowYGSoulCompanion(); }
''' + helper + method + r'''
};
int main(int argc,char** argv) {
    TestDisplay starting;
    starting.showing_boot_logo_=true;
    starting.launcher_state_.current=YGSoulPage::kDesktop;
    assert(starting.SetRoleImage(argv[1],"jpg"));
    assert(starting.showing_boot_logo_ && starting.companion_shown==0 && starting.hidden==0);
    assert(!starting.SetRoleImage(argv[1],"eaf"));
    Application::GetInstance().state=kDeviceStateIdle;
    assert(starting.SetRoleImage(argv[1],"eaf"));
    assert(starting.ygsoul_role_animation_!=nullptr);
    fragmented=true;
    assert(starting.SetRoleImage(argv[1],"eaf"));
    assert(decoders==1 && !starting.ygsoul_companion_);
    for (int i=0;i<32;++i) assert(starting.SetRoleImage(argv[1],"eaf"));
    assert(decoders==1 && !starting.ygsoul_companion_);
    const int stops=starting.stopped;
    eaf_loaded=false;
    assert(!starting.SetRoleImage(argv[1],"eaf"));
    assert(starting.ygsoul_role_animation_==nullptr && starting.stopped>stops && frozen_visible);
    assert(starting.ygsoul_companion_ && static_cast<uint8_t*>(starting.ygsoul_companion_->data)[0]==0x55);
    fragmented=false;
    decoder_limit=100;
    eaf_loaded=true;
    for (const char* format : {"default", "jpg", "eaf"}) {
        TestDisplay display;
        paused=foreground=false;
        const char* path=std::strcmp(format,"default")==0 ? "" : argv[1];
        assert(display.SetRoleImage(path,format));
        assert(display.launcher_state_.page()==YGSoulPage::kMusicPlayer);
            assert(display.hidden==0 && display.companion_shown==0);
            assert(foreground);
            if (std::strcmp(format,"eaf")==0) assert(paused);
            TestDisplay watch;
            watch.launcher_state_.current=YGSoulPage::kWatch;
            foreground=false;
            assert(watch.SetRoleImage(path,format));
            assert(watch.launcher_state_.page()==YGSoulPage::kWatch);
            assert(watch.hidden==0 && watch.companion_shown==0 && foreground);
            TestDisplay other;
        other.launcher_state_.current=YGSoulPage::kGallery;
        assert(other.SetRoleImage(path,format));
        assert(other.companion_shown>0); // 非音乐页面保留原角色展示。
    }
}
'''
    cpp = tmp_path / 'role.cc'
    cpp.write_text(program)
    fixture = tmp_path / 'image.bin'
    fixture.write_bytes(b'jpeg-or-eaf-hardware-fixture')
    binary = tmp_path / 'role'
    subprocess.run(['c++', '-std=c++17', str(cpp), '-o', str(binary)], check=True)
    subprocess.run([str(binary), str(fixture)], check=True)


def test_actual_sleep_and_wake_never_restart_player_wake_model(tmp_path):
    source = BOARD.read_text()
    methods = source[source.index('    void EnterSuperPowerSave() {'):source.index('    void HandlePwrButton() {')]
    program = r'''
#include <cassert>
#define ESP_LOGI(...)
struct Audio {
    bool wake=false;
    void EnableVoiceProcessing(bool) {}
    void EnableWakeWordDetection(bool enabled) { wake=enabled; }
};
struct Application {
    Audio audio;
    static Application& GetInstance() { static Application app; return app; }
    Audio& GetAudioService() { return audio; }
};
struct Display {
    bool music=true;
    bool IsMusicPlayerPage() { return music; }
    void SetPowerSaveMode(bool) {}
};
struct Backlight { void SetBrightness(int) {} void RestoreBrightness() {} };
struct Timer { void WakeUp() {} };
struct TestBoard {
    bool super_power_save_=false;
    Display display_storage_;
    Display* display_=&display_storage_;
    Backlight light;
    Timer timer;
    Timer* power_save_timer_=&timer;
    Display* GetDisplay() { return display_; }
    Backlight* GetBacklight() { return &light; }
''' + methods + r'''
};
int main() {
    TestBoard board;
    auto& audio=Application::GetInstance().audio;
    board.EnterSuperPowerSave();
    assert(board.super_power_save_ && !audio.wake);
    board.ExitSuperPowerSave();
    assert(!board.super_power_save_ && !audio.wake);
    board.display_storage_.music=false;
    board.EnterSuperPowerSave();
    assert(board.super_power_save_ && audio.wake);
    board.ExitSuperPowerSave();
    assert(!board.super_power_save_ && audio.wake);
}
'''
    cpp = tmp_path / 'power.cc'
    cpp.write_text(program)
    binary = tmp_path / 'power'
    subprocess.run(['c++', '-std=c++17', str(cpp), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
