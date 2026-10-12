"""执行公共双键识别及真实全局入口，验证阈值、去抖与互斥。"""
from pathlib import Path
import subprocess

ROOT=Path(__file__).parents[1]
BOARD=ROOT/'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc'


def test_shared_gestures_boundaries_and_exclusion(tmp_path):
    header=ROOT/'main/ui/ygsoul_physical_buttons.h'
    assert header.exists(), '公共按键识别尚未实现'
    code=r'''
#include <cassert>
#include <vector>
#include "ui/ygsoul_physical_buttons.h"
using A=YGSoulButtonAction;
struct Harness {
    YGSoulPhysicalButtons input;
    int64_t now=0;bool b=false,p=false,busy=false;
    std::vector<A> events;
    void tick(int64_t t){now=t;input.Poll(now,b,p,[&](A a){events.push_back(a);},busy);}
    void start(bool boot){tick(0);b=boot;p=!boot;tick(100000);tick(140000);}
    void release(int64_t t){b=p=false;tick(t);tick(t+40000);}
    int count(A a){int n=0;for(auto e:events)if(e==a)++n;return n;}
};
int main(){
    Harness single;single.start(true);single.release(200000);single.tick(539999);
    assert(single.count(A::BootClick)==0);single.tick(540000);assert(single.count(A::BootClick)==1);
    Harness twice;twice.start(true);twice.release(200000);twice.b=true;twice.tick(300000);twice.tick(340000);
    twice.release(400000);twice.tick(800000);assert(twice.count(A::BootDouble)==1 && twice.count(A::BootClick)==0);
    Harness long_boot;long_boot.start(true);long_boot.tick(3100000);
    assert(long_boot.count(A::Pairing)==0);long_boot.release(3200000);long_boot.tick(4000000);
    assert(long_boot.count(A::Pairing)==1 && long_boot.count(A::BootClick)==0);
    Harness off;off.start(false);off.tick(7099999);assert(off.count(A::PowerOff)==0);
    off.tick(7100000);off.tick(7200000);assert(off.count(A::PowerOff)==1);
    off.release(7300000);off.tick(8000000);assert(off.count(A::Standby)==0 && off.count(A::PowerClick)==0);
    Harness early;early.start(false);early.p=false;early.tick(7080000);early.tick(7100000);early.tick(7120000);
    assert(early.count(A::PowerOff)==0 && early.count(A::Standby)==1);
    Harness repress;repress.start(true);repress.p=true;repress.tick(200000);repress.tick(240000);
    repress.b=false;repress.tick(1000000);repress.tick(1040000);repress.b=true;repress.tick(1100000);repress.tick(1140000);
    repress.tick(5000000);repress.release(5100000);assert(repress.count(A::Restart)==0);
    Harness sleep;sleep.start(false);sleep.release(3200000);sleep.tick(8000000);
    assert(sleep.count(A::Standby)==1 && sleep.count(A::PowerOff)==0 && sleep.count(A::PowerClick)==0);
    Harness combo;combo.start(true);combo.p=true;combo.tick(200000);combo.tick(240000);
    combo.tick(3240000);assert(combo.count(A::Restart)==0);
    combo.b=false;combo.tick(3300000);combo.tick(3340000);assert(combo.count(A::Restart)==0);
    combo.p=false;combo.tick(3400000);combo.tick(3440000);combo.tick(8000000);
    assert(combo.count(A::Restart)==1 && combo.count(A::Pairing)==0 && combo.count(A::Standby)==0);
    Harness cancel;cancel.start(true);cancel.p=true;cancel.tick(200000);cancel.tick(240000);
    cancel.release(400000);cancel.tick(8000000);assert(cancel.events.empty());
    Harness held;held.b=true;held.tick(0);held.tick(40000);held.tick(9000000);assert(held.events.empty());
    held.release(10000000);held.b=true;held.tick(10100000);held.tick(10140000);
    held.release(10200000);held.tick(10600000);assert(held.count(A::BootClick)==1);
    Harness bounce;bounce.tick(0);bounce.b=true;bounce.tick(100000);bounce.b=false;bounce.tick(120000);bounce.tick(8000000);
    assert(bounce.events.empty());
    Harness locked;locked.busy=true;locked.start(true);locked.release(200000);locked.busy=false;locked.tick(540000);
    assert(locked.count(A::BootClick)==0 && locked.count(A::Blocked)==1);
    Harness locked_power;locked_power.busy=true;locked_power.start(false);locked_power.release(200000);locked_power.busy=false;locked_power.tick(540000);
    assert(locked_power.count(A::PowerClick)==0 && locked_power.count(A::BlockedPowerClick)==1);
    Harness noisy;noisy.start(true);noisy.p=true;noisy.tick(200000);noisy.tick(240000);
    noisy.b=false;noisy.tick(1000000);noisy.b=true;noisy.tick(1020000);noisy.tick(1060000);noisy.tick(3240000);noisy.release(3300000);
    assert(noisy.count(A::Restart)==1);
    Harness pdouble;pdouble.start(false);pdouble.release(200000);pdouble.p=true;pdouble.tick(300000);pdouble.tick(340000);
    pdouble.release(400000);pdouble.tick(8000000);assert(pdouble.count(A::PowerDouble)==1 && pdouble.count(A::PowerClick)==0);
}
'''
    source=tmp_path/'keys.cc';source.write_text(code);binary=tmp_path/'keys'
    subprocess.run(['c++','-std=c++17','-I',str(ROOT/'main'),str(source),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True,timeout=5)


def test_one_global_dispatch_and_pmic_fallback():
    board=BOARD.read_text();app=(ROOT/'main/application.cc').read_text()
    assert 'physical_buttons_.Poll' in board
    assert 'app.HandlePhysicalButton(action)' in board
    assert 'void Application::HandlePhysicalButton(' in app
    assert 'boot_button_.OnClick' not in board
    assert 'WriteReg(0x27, 0x18)' in board
    assert 'WriteReg(0x22, 0b110)' in board


def test_global_dispatch_covers_state_and_navigation(tmp_path):
    source=(ROOT/'main/application.cc').read_text()
    assert 'void Application::DispatchPhysicalButton(' in source
    method=source.split('void Application::DispatchPhysicalButton(YGSoulButtonAction action) {',1)[1].split('\nvoid Application::HandleToggleChatEvent()',1)[0]
    code=r'''
#include <cassert>
#include <atomic>
#include <cstdint>
#include "ui/ygsoul_physical_buttons.h"
#define ESP_LOGI(...) ((void)0)
enum State {kDeviceStateUnknown,kDeviceStateStarting,kDeviceStateActivating,kDeviceStateWifiConfiguring,kDeviceStateIdle,kDeviceStateConnecting,kDeviceStateListening,kDeviceStateSpeaking,kDeviceStateUpgrading,kDeviceStateFatalError};
enum class YGSoulNavigation {Back, Menu, Chat};
enum class PowerSaveLevel {LOW_POWER};
constexpr int kAbortReasonNone=0;
struct FactoryReset {static bool pending;static bool Pending(){return pending;}};bool FactoryReset::pending=false;
struct RoleAnimationStore {
 static RoleAnimationStore& GetInstance(){static RoleAnimationStore a;return a;}
 bool saving=false,applying=false;bool IsCommitting(){return saving;}
 bool CancelForSystemTransition(){applying=false;return !saving;}
};
struct ContentStorage {static ContentStorage& GetInstance(){static ContentStorage s;return s;}bool TransferCommitting(){return false;}bool CancelTransfer(){return true;}};
struct Display {
 bool popup=false,menu=false,player=false;int back=0,menus=0,chats=0,hints=0;
 bool ClosePhysicalPopup(){if(!popup)return false;popup=false;return true;}
 bool IsMusicPlayerPage(){return player;}bool IsPhysicalMenuPage(){return menu;}
 void ShowNotification(const char*){++hints;}
 void NavigatePhysical(YGSoulNavigation n){player=false;if(n==YGSoulNavigation::Back){++back;menu=false;}else if(n==YGSoulNavigation::Menu){++menus;menu=true;}else{++chats;menu=false;}}
};
struct Board {
 Display display;bool dark=false,pair=false;int screens=0,offs=0,sleeps=0,pairs=0,cancels=0;
 static Board& GetInstance(){static Board b;return b;}
 Display* GetDisplay(){return &display;}bool IsScreenOff(){return dark;}
 void WakeScreen(){dark=false;++screens;}void ToggleScreen(){dark=!dark;++screens;}
 void StandbyScreen(){dark=true;++sleeps;}void PowerOffForButton(){++offs;}
 void EnterWifiConfigMode(){pair=true;++pairs;}void ExitWifiConfigMode(){pair=false;++cancels;}
 bool IsInWifiConfigMode(){return pair;}
 bool ArePhysicalButtonsReleased(){return true;}
};
struct Audio {int resets=0;void ResetDecoder(){++resets;}};
struct App {
 State state=kDeviceStateIdle;Audio audio_service_;bool awaiting_reply_=false;std::atomic_bool physical_reply_blocked_{false};std::atomic<unsigned> physical_reply_generation_{0};
 std::atomic<unsigned> physical_reply_fences_{0};
 void FencePhysicalReply(){}
 int aborts=0,standbys=0,listens=0,reboots=0;
 State GetDeviceState(){return state;}void AbortSpeaking(int){++aborts;}
 void EnterStandby(){++standbys;state=kDeviceStateIdle;awaiting_reply_=false;}
 void EnterConversationListening(const char*){++listens;state=kDeviceStateListening;}
 void Reboot(){++reboots;}
 void DispatchPhysicalButton(YGSoulButtonAction action){
'''+method+r'''
};
int main(){
 using A=YGSoulButtonAction;App app;auto& b=Board::GetInstance();
 app.DispatchPhysicalButton(A::BootClick);assert(app.listens==1);
 app.DispatchPhysicalButton(A::BootClick);assert(app.standbys==1);
 app.state=kDeviceStateSpeaking;app.DispatchPhysicalButton(A::BootClick);assert(app.listens==2 && app.aborts==2 && app.audio_service_.resets==2);
 app.awaiting_reply_=true;app.DispatchPhysicalButton(A::BootClick);assert(app.listens==3 && app.aborts==3 && app.physical_reply_blocked_);
 app.state=kDeviceStateConnecting;app.DispatchPhysicalButton(A::BootClick);assert(app.state==kDeviceStateIdle);
 b.display.menu=true;b.display.player=true;b.dark=true;int before=app.listens;
 app.DispatchPhysicalButton(A::BootClick);assert(!b.dark && b.display.player && app.listens==before);
 app.DispatchPhysicalButton(A::BootClick);assert(!b.display.menu && !b.display.player && app.listens==before+1);
 app.DispatchPhysicalButton(A::BootDouble);assert(b.display.menu && b.display.menus==1 && app.state==kDeviceStateIdle);
 b.display.popup=true;app.DispatchPhysicalButton(A::PowerClick);assert(!b.display.popup && b.display.menu && b.display.back==0);
 app.DispatchPhysicalButton(A::PowerClick);assert(!b.display.menu && b.display.back==1);
 app.state=kDeviceStateListening;app.DispatchPhysicalButton(A::PowerClick);assert(b.dark && app.state==kDeviceStateListening);
 app.DispatchPhysicalButton(A::PowerDouble);assert(!b.dark && app.state==kDeviceStateListening); // 熄屏首次只唤屏。
 app.DispatchPhysicalButton(A::PowerDouble);assert(app.state==kDeviceStateIdle);
 app.DispatchPhysicalButton(A::Standby);assert(b.dark && b.sleeps==1);
 app.DispatchPhysicalButton(A::PowerOff);assert(b.offs==1);
 app.DispatchPhysicalButton(A::Restart);assert(app.reboots==1);
 b.pair=true;app.DispatchPhysicalButton(A::BootDouble);assert(b.display.menus==1);
 app.DispatchPhysicalButton(A::Pairing);assert(b.pairs==0);
 app.DispatchPhysicalButton(A::PowerDouble); // dark: wake first
 app.DispatchPhysicalButton(A::PowerDouble);assert(!b.pair && b.cancels==1);
 FactoryReset::pending=true;app.DispatchPhysicalButton(A::Restart);app.DispatchPhysicalButton(A::Pairing);app.DispatchPhysicalButton(A::PowerOff);assert(app.reboots==1 && b.pairs==0 && b.offs==1);
 FactoryReset::pending=false;app.state=kDeviceStateUpgrading;app.DispatchPhysicalButton(A::PowerOff);assert(b.offs==1);
 app.state=kDeviceStateStarting;app.DispatchPhysicalButton(A::BootClick);assert(app.state==kDeviceStateStarting);
 app.state=kDeviceStateFatalError;app.DispatchPhysicalButton(A::BootDouble);assert(b.display.menus==1);
 app.DispatchPhysicalButton(A::Restart);assert(app.reboots==2);
}
'''
    cpp=tmp_path/'dispatch.cc';cpp.write_text(code);binary=tmp_path/'dispatch'
    subprocess.run(['c++','-std=c++17','-I',str(ROOT/'main'),str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True,timeout=5)


def test_actual_reply_fence_needs_all_pongs_and_drops_old_final(tmp_path):
    source=(ROOT/'main/application.cc').read_text()
    methods=source[source.index('void Application::FencePhysicalReply()'):source.index('bool Application::IsPhysicalInputBlocked()')]
    code=r'''#include <cassert>
#include <atomic>
#include <string>
struct Protocol {bool opened=true,ok=true;int sent=0;bool IsAudioChannelOpened(){return opened;}bool SendDeviceMessage(const std::string& value){assert(value=="{\"type\":\"ping\"}");++sent;return ok;}};
struct Application {
 Protocol storage;Protocol* protocol_=&storage;
 std::atomic<unsigned> physical_reply_fences_{0};
 std::atomic_bool voice_session_active_{true},physical_reply_blocked_{true};
 void FencePhysicalReply();void AcceptPhysicalReplyFence();
};
'''+methods+r'''
int main(){Application app;app.FencePhysicalReply();app.FencePhysicalReply();assert(app.physical_reply_fences_==2);
 app.AcceptPhysicalReplyFence();assert(app.physical_reply_blocked_ && app.physical_reply_fences_==1);
 app.AcceptPhysicalReplyFence();assert(!app.physical_reply_blocked_ && app.physical_reply_fences_==0);
 app.AcceptPhysicalReplyFence();assert(app.physical_reply_fences_==0);
 app.physical_reply_blocked_=true;app.voice_session_active_=false;app.FencePhysicalReply();app.AcceptPhysicalReplyFence();assert(!app.physical_reply_blocked_);
 app.voice_session_active_=true;assert(!app.physical_reply_blocked_); // 回包早于新聆听也解除旧轮屏障。
 app.physical_reply_blocked_=true;
 app.storage.ok=false;app.FencePhysicalReply();assert(app.physical_reply_fences_==0 && app.physical_reply_blocked_);
}'''
    cpp=tmp_path/'fence.cc';cpp.write_text(code);binary=tmp_path/'fence'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
    stt=source[source.index('strcmp(type->valuestring, "stt")'):source.index('strcmp(type->valuestring, "opening")')]
    assert 'physical_reply_blocked_ = false' not in stt
    assert 'if (physical_reply_blocked_.load()) return;' in stt
    assert 'generation != physical_reply_generation_.load()' in stt


def test_actual_sampling_drops_busy_events_and_cancels_connect_immediately(tmp_path):
    source=(ROOT/'main/application.cc').read_text()
    method=source[source.index('void Application::HandlePhysicalButton('):source.index('void Application::DispatchPhysicalButton(')]
    code=r'''#include <cassert>
#include <atomic>
#include <functional>
#include <vector>
#include "ui/ygsoul_physical_buttons.h"
enum State{kDeviceStateIdle,kDeviceStateUpgrading,kDeviceStateStarting,kDeviceStateActivating,kDeviceStateConnecting,kDeviceStateListening};
int64_t clock_value=0;int64_t esp_timer_get_time(){return clock_value;}
struct FactoryReset{static bool Pending(){return false;}};
struct RoleAnimationStore{bool committing=false;static RoleAnimationStore& GetInstance(){static RoleAnimationStore store;return store;}bool IsCommitting(){return committing;}};
struct Display{void ShowNotification(const char*){}};
struct Board{Display display;int wakes=0;bool dark=true;static Board& GetInstance(){static Board b;return b;}Display* GetDisplay(){return &display;}bool IsScreenOff(){return dark;}void WakeScreen(){dark=false;++wakes;}};
struct Application{
 State state=kDeviceStateIdle;std::atomic_bool physical_buttons_blocked_{false},physical_connect_cancelled_{false},voice_session_active_{true};
 std::vector<std::function<void()>> queued;int dispatches=0,standbys=0;
 bool IsPhysicalInputBlocked(){return physical_buttons_blocked_ || state==kDeviceStateUpgrading || RoleAnimationStore::GetInstance().IsCommitting();}
 State GetDeviceState(){return state;}void Schedule(std::function<void()> f){queued.push_back(f);}
 void DispatchPhysicalButton(YGSoulButtonAction){++dispatches;}void EnterStandby(){++standbys;state=kDeviceStateIdle;}
 void HandlePhysicalButton(YGSoulButtonAction);
 void Drain(){auto tasks=std::move(queued);queued.clear();for(auto& f:tasks)f();}
};
'''+method+r'''
int main(){using A=YGSoulButtonAction;Application app;
 auto& store=RoleAnimationStore::GetInstance();store.committing=true;app.HandlePhysicalButton(A::Restart);store.committing=false;clock_value=20000;app.Drain();assert(app.dispatches==0);
 app.state=kDeviceStateConnecting;app.HandlePhysicalButton(A::BootClick);assert(app.physical_connect_cancelled_ && !app.voice_session_active_);
 clock_value=2000000;app.state=kDeviceStateListening; // 不存在此状态的同名值：仅证明延迟后不反向切新会话。
 app.Drain();assert(app.standbys==1 && app.dispatches==0);
 app.state=kDeviceStateIdle;app.HandlePhysicalButton(A::BootDouble);clock_value=3000000;app.Drain();assert(app.dispatches==0);
 Board::GetInstance().dark=true;app.HandlePhysicalButton(A::PowerClick);clock_value=3600000;app.Drain();assert(Board::GetInstance().wakes==1 && !Board::GetInstance().dark && app.dispatches==0);
 app.physical_buttons_blocked_=true;app.HandlePhysicalButton(A::BlockedPowerClick);app.physical_buttons_blocked_=false;app.Drain();assert(Board::GetInstance().wakes==2 && app.dispatches==0);
}'''
    cpp=tmp_path/'sample.cc';cpp.write_text(code);binary=tmp_path/'sample'
    subprocess.run(['c++','-std=c++17','-I',str(ROOT/'main'),str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_shared_download_cancel_cannot_cross_commit(tmp_path):
    header=(ROOT/'main/storage/content_storage.h').read_text()
    assert 'BeginTransferCommit' in header
    code=r'''#include <cassert>
#include "storage/content_storage.h"
ContentStorage& ContentStorage::GetInstance(){static ContentStorage store;return store;}
ContentStorage::~ContentStorage(){}
int main(){auto& store=ContentStorage::GetInstance();
 store.BeginTransfer();assert(store.TransferActive() && !store.TransferCancelled());
 assert(!store.CancelTransfer());assert(store.TransferCancelled() && !store.BeginTransferCommit());
 store.EndTransfer();assert(store.CancelTransfer());
 store.BeginTransfer();assert(store.BeginTransferCommit());assert(store.TransferCommitting() && !store.CancelTransfer() && !store.TransferCancelled());
 store.EndTransfer();assert(!store.TransferActive());
}'''
    cpp=tmp_path/'transfer.cc';cpp.write_text(code);binary=tmp_path/'transfer'
    subprocess.run(['c++','-std=c++17','-I',str(ROOT/'main'),str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_resource_mutations_do_not_race_download_writer():
    source=(ROOT/'main/application.cc').read_text()
    assert 'Schedule([this]() { AcceptPhysicalReplyFence(); });' in source
    handler=source[source.index('void Application::HandleCustomMessage('):]
    assert 'animation_worker_active_.load() && content_mutation' in handler
    guard=handler[:handler.index('auto& board = Board::GetInstance();')]
    for command in ('deleteGalleryItem','clearStorage','clearGallery','commitActiveRole','setActiveRole','unbind'):
        assert f'button_command == "{command}"' in guard
    gallery=(ROOT/'main/device_content/gallery_store.cc').read_text()
    deletion=gallery[gallery.index('bool GalleryStore::DeleteItem('):]
    assert deletion.index('TransferActive()') < deletion.index('SaveManifest(')
    reset=(ROOT/'main/device_content/factory_reset.cc').read_text()
    cleanup=reset[reset.index('bool FactoryReset::Cleanup()'): ]
    assert cleanup.index('CancelTransfer()') < cleanup.index('StopForFactoryReset()')
    assert 'content_stopped && RoleAnimationStore' in cleanup


def test_actual_board_pin_mask_does_not_latch_power_pressed(tmp_path):
    source=(ROOT/'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc').read_text()
    mask=next(line for line in source.splitlines() if line.startswith('static constexpr uint32_t PWR_BUTTON_INPUT_MASK'))
    method=source[source.index('    void HandlePwrButton() {'):source.index('    void InitializePwrButton() {')]
    code=r'''#include <cassert>
#include <cstdint>
#include <vector>
#include "ui/ygsoul_physical_buttons.h"
constexpr uint32_t IO_EXPANDER_PIN_NUM_4=1ULL<<4; // 实际 ESP-IDF 引脚常量已是位掩码。
constexpr int BOOT_BUTTON_GPIO=0,ESP_OK=0;
int64_t now=0;bool boot_down=false,power_down=false;
int64_t esp_timer_get_time(){return now;}
int gpio_get_level(int){return !boot_down;}
int esp_io_expander_get_level(void*,uint32_t mask,uint32_t* levels){*levels=(power_down?0u:16u)&mask;return ESP_OK;}
struct Application{std::vector<YGSoulButtonAction> events;static Application& GetInstance(){static Application a;return a;}bool IsPhysicalInputBlocked(){return false;}void HandlePhysicalButton(YGSoulButtonAction a){events.push_back(a);}};
'''+mask+r'''
struct Board{void* io_expander=this;YGSoulPhysicalButtons physical_buttons_;
'''+method+r'''};
int main(){Board board;auto sample=[&](int64_t t,bool b,bool p){now=t;boot_down=b;power_down=p;board.HandlePwrButton();};
 sample(0,false,false);sample(100000,true,false);sample(150000,true,false);sample(200000,false,false);sample(250000,false,false);sample(560000,false,false);
 auto& events=Application::GetInstance().events;assert(events.size()==1 && events[0]==YGSoulButtonAction::BootClick);
 sample(600000,false,true);sample(650000,false,true);sample(700000,false,false);sample(750000,false,false);sample(1060000,false,false);
 assert(events.size()==2 && events[1]==YGSoulButtonAction::PowerClick);
}'''
    cpp=tmp_path/'board.cc';cpp.write_text(code);binary=tmp_path/'board'
    subprocess.run(['c++','-std=c++17','-I',str(ROOT/'main'),str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_175c_buttons_use_gpio_without_expander(tmp_path):
    source=(ROOT/'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc').read_text()
    method=source[source.index('    void HandlePwrButton() {'):source.index('    void InitializePwrButton() {')]
    initialize=source[source.index('    void InitializeButtons() {'):source.index('    void InitializeDisplay() {')]
    released=source[source.index('    bool ArePhysicalButtonsReleased() override {'):source.index('    bool IsScreenOff() const override')].replace(' override','')
    mask=next(line for line in source.splitlines() if line.startswith('static constexpr uint32_t PWR_BUTTON_INPUT_MASK'))
    code=r'''#include <cassert>
#include <cstdint>
#include <vector>
#include "ui/ygsoul_physical_buttons.h"
constexpr uint32_t IO_EXPANDER_PIN_NUM_4=16;
constexpr int BOOT_BUTTON_GPIO=0,PWR_BUTTON_GPIO=3,ESP_OK=0,GPIO_MODE_INPUT=1,GPIO_PULLUP_ENABLE=1,GPIO_PULLUP_DISABLE=0;
struct gpio_config_t{uint64_t pin_bit_mask=0;int mode=0,pull_up_en=0,pull_down_en=0;};
std::vector<gpio_config_t> configs;int gpio_config(gpio_config_t* c){configs.push_back(*c);return ESP_OK;}
#define ESP_ERROR_CHECK(x) assert((x)==ESP_OK)
int64_t now=0;bool boot_down=false,power_down=false;
int64_t esp_timer_get_time(){return now;}
int gpio_get_level(int pin){return pin==0?!boot_down:power_down;}
int esp_io_expander_get_level(void*,uint32_t,uint32_t*){assert(false);return -1;}
struct Application{std::vector<YGSoulButtonAction> events;static Application& GetInstance(){static Application a;return a;}bool IsPhysicalInputBlocked(){return false;}void HandlePhysicalButton(YGSoulButtonAction a){events.push_back(a);}};
'''+mask+r'''
struct Board{void* io_expander=nullptr;YGSoulPhysicalButtons physical_buttons_;
'''+method+initialize+released+r'''};
int main(){Board board;board.InitializeButtons();assert(configs.size()==2 && configs[0].pin_bit_mask==1 && configs[0].pull_up_en==1 && configs[1].pin_bit_mask==8 && configs[1].pull_up_en==0);assert(board.ArePhysicalButtonsReleased());power_down=true;assert(!board.ArePhysicalButtonsReleased());power_down=false;boot_down=true;assert(!board.ArePhysicalButtonsReleased());boot_down=false;auto sample=[&](int64_t t,bool b,bool p){now=t;boot_down=b;power_down=p;board.HandlePwrButton();};
 sample(0,false,false);sample(100000,true,false);sample(150000,true,false);sample(200000,false,false);sample(250000,false,false);sample(560000,false,false);
 auto& events=Application::GetInstance().events;assert(events.size()==1 && events[0]==YGSoulButtonAction::BootClick);
 sample(600000,false,true);sample(650000,false,true);sample(700000,false,false);sample(750000,false,false);sample(1060000,false,false);
 assert(events.size()==2 && events[1]==YGSoulButtonAction::PowerClick);
}'''
    cpp=tmp_path/'gpio.cc';cpp.write_text(code);binary=tmp_path/'gpio'
    subprocess.run(['c++','-std=c++17','-DCONFIG_BOARD_TYPE_WAVESHARE_ESP32_S3_TOUCH_AMOLED_1_75C=1','-I',str(ROOT/'main'),str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
