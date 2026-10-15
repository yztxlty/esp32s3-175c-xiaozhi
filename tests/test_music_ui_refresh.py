"""在设备拖动进度条时，状态通知不得销毁触控目标。"""
import subprocess
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / 'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc'

def test_status_refresh_keeps_pressed_slider_alive(tmp_path):
    source = BOARD.read_text()
    method = source[source.index('    void StartMusicClient() {'):source.index('    static void FormatMusicTime(')]
    cpp = tmp_path / 'refresh.cc'
    cpp.write_text(r'''
#include <cassert>
#include <memory>
#include <functional>
#include <vector>
#include <cstdint>
constexpr int LV_STATE_PRESSED=1;
struct Slider {bool pressed=true;};
bool lv_obj_has_state(Slider* s,int){return s->pressed;}
enum class YGSoulPage{kMusicPlaylist,kMusicPlayer};
struct State {YGSoulPage page(){return YGSoulPage::kMusicPlayer;}void SetMusicCount(int){}void SetMusicIndex(int){}int music_index(){return 0;}};
struct Application{static Application& GetInstance(){static Application a;return a;}void Schedule(std::function<void()> f){f();}};
struct DisplayLockGuard {DisplayLockGuard(void*){}operator bool(){return true;}};
struct MusicClient{std::function<void()> changed;void OnPlaylist(std::function<void()> f){}void OnChanged(std::function<void()> f){changed=f;}void Start(){}std::vector<int> GetTracks(){return {1};}int GetSelectedIndex(){return 0;}};
struct Display {
 std::unique_ptr<MusicClient> music_client_;State launcher_state_;uint8_t music_index_=0;
 Slider slider;Slider* music_progress_slider_=&slider;bool music_redraw_pending_=false;int renders=0;
 void RenderLauncher(){++renders;}
''' + method + r'''
};
int main(){Display d;d.StartMusicClient();d.music_client_->changed();assert(d.renders==0);assert(d.music_redraw_pending_);
 d.slider.pressed=false;d.music_client_->changed();assert(d.renders==1);}
''')
    binary=tmp_path/'refresh'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_page_exit_releases_cache_on_navigation_and_forced_close():
    source=BOARD.read_text()
    render=source[source.index('    void RenderLauncher() {'):source.index('    void HideLauncher() {')]
    hide=source[source.index('    void HideLauncher() {'):source.index('    static void GestureCallback(')]
    for method in (render, hide):
        assert 'music_playback_page_active_' in method
        assert 'music_client_->StopPlayback()' in method
    client=(ROOT/'main/music/music_client.cc').read_text()
    stop=client[client.index('bool MusicClient::StopPlayback()'):client.index('void MusicClient::SetUiState')]
    assert 'RequestStop("user")' in stop
    request=client[client.index('bool MusicClient::RequestStop('):client.index('bool MusicClient::HandleStopAcknowledgement(')]
    assert 'player_.Release();' in request


def test_delayed_progress_refresh_rechecks_touch_before_rebuild():
    source=BOARD.read_text()
    timer=source[source.index('    static void MusicProgressTimerCallback('):source.index('    void RenderFeatures(')]
    closure=timer[timer.index('Application::GetInstance().Schedule([self]() {'):]
    assert 'lv_obj_has_state(self->music_progress_slider_, LV_STATE_PRESSED)' in closure
    assert 'self->music_redraw_pending_ = true;' in closure



def test_stop_ack_preserves_new_app_stream_and_repeated_exit(tmp_path):
    source=(ROOT/'main/music/music_client.cc').read_text()
    method=source[source.index('bool MusicClient::HandleStopAcknowledgement('):source.index('bool MusicClient::StopPlayback()')]
    cpp=tmp_path/'stop_ack.cc'
    cpp.write_text(r'''
#include <atomic>
#include <cassert>
#include <cstdint>
enum class MusicUiState{kReady,kPaused,kBuffering};
struct MusicClient {
 std::atomic_uint32_t stop_pending_{0},stream_epoch_{0},expected_sequence_{0};
 std::atomic_bool requested_paused_{false};MusicUiState state=MusicUiState::kReady;
 struct Player {int releases=0,resumes=0;void Release(){++releases;}void Resume(){++resumes;}} player_;
 void SetUiState(MusicUiState s){state=s;}
 bool HandleStopAcknowledgement(uint32_t);
};
''' + method + r'''
int main(){
 MusicClient old;old.stop_pending_=1;old.stream_epoch_=7;assert(old.HandleStopAcknowledgement(7));
 assert(old.stream_epoch_==0 && old.player_.releases==1 && old.stop_pending_==0);
 MusicClient app;app.stop_pending_=1;app.stream_epoch_=9;assert(app.HandleStopAcknowledgement(7));
 assert(app.stream_epoch_==9 && app.player_.releases==0 && app.player_.resumes==1);
 MusicClient rapid;rapid.stop_pending_=2;rapid.stream_epoch_=9;
 assert(rapid.HandleStopAcknowledgement(7));assert(rapid.stop_pending_==1 && rapid.player_.resumes==0);
 assert(rapid.HandleStopAcknowledgement(9));assert(rapid.stream_epoch_==0 && rapid.stop_pending_==0);
 MusicClient paused;paused.stop_pending_=1;paused.stream_epoch_=9;paused.requested_paused_=true;
 assert(paused.HandleStopAcknowledgement(7));assert(paused.state==MusicUiState::kPaused && paused.player_.resumes==0);
 assert(!paused.HandleStopAcknowledgement(7));assert(paused.stop_pending_==0);
}
''')
    binary=tmp_path/'stop_ack'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_stopped_client_rejects_started_before_and_after_buffer_creation():
    source=(ROOT/'main/music/music_client.cc').read_text()
    started=source[source.index('} else if (strcmp(type->valuestring, "music.playback.started")'):source.index('} else if (strcmp(type->valuestring, "music.playback.stopped")')]
    assert '!running_' in started[:started.index('player_.Begin(')]
    assert '!running_' in started[started.index('player_.Begin('):]
    assert 'player_.Release();' in started


def test_seek_after_resume_completion_keeps_active_playback(tmp_path):
    source=(ROOT/'main/music/music_client.cc').read_text()
    start=source.index('} else if (strcmp(type->valuestring, "music.playback.started")')
    code=source[source.index('        auto* request =',start):source.index('        auto* epoch =',start)]
    seek=source[source.index('bool MusicClient::Seek('):source.index('bool MusicClient::RequestStop(')]
    cancel=source[source.index('void MusicClient::CancelResume('):source.index('bool MusicClient::TogglePlayback(')]
    cpp=tmp_path/'resume_seek.cc'
    cpp.write_text(r'''
#include <cassert>
#include <atomic>
#include <mutex>
#include <string>
#include <cstring>
struct cJSON {const char* valuestring;};
struct Root {cJSON request,playback;};
cJSON* cJSON_GetObjectItem(Root* r,const char* key){return std::strcmp(key,"requestId")==0?&r->request:&r->playback;}
bool cJSON_IsString(cJSON* p){return p&&p->valuestring;}
void cJSON_Delete(Root*){}
enum class MusicUiState{kPlaying,kPaused,kBuffering,kFailed};
struct MusicClient {
 std::mutex mutex_;std::string resume_request_id_,playback_id_="active";std::atomic_uint32_t stream_epoch_{7},stop_pending_{0};std::atomic_uint32_t seek_pending_{0},seek_position_ms_{0};bool accepted=false;bool resume_sent_=false;std::atomic_uint32_t resume_epoch_{0};
 std::atomic<MusicUiState> ui_state_{MusicUiState::kPlaying};
 struct Player {void Stop(){}} player_;
 void SetUiState(MusicUiState state){ui_state_=state;}
 bool Send(const std::string&){return true;}
 bool Seek(uint32_t);void CancelResume();
 void Receive(Root* root){
''' + code + r'''
 accepted=true;}
};
''' + seek + cancel + r'''
int main(){
 Root seek{{"completed-resume"},{"active"}};MusicClient active;active.Receive(&seek);assert(active.accepted);
 Root stale{{"old-request"},{"other"}};MusicClient cancelled;cancelled.Receive(&stale);assert(!cancelled.accepted);
 MusicClient touch;touch.resume_request_id_="completed-resume";touch.CancelResume();assert(touch.Seek(5000));touch.Receive(&seek);assert(touch.accepted);
 MusicClient stopped;stopped.stream_epoch_=0;stopped.Receive(&seek);assert(!stopped.accepted);
 MusicClient exiting;exiting.stop_pending_=1;exiting.Receive(&seek);assert(!exiting.accepted);
 MusicClient fresh;fresh.resume_request_id_="old-request";fresh.Receive(&stale);assert(fresh.accepted);
 Root app{{nullptr},{"other"}};MusicClient remote;remote.Receive(&app);assert(remote.accepted);
}
''')
    binary=tmp_path/'resume_seek'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_seek_errors_keep_generation_and_resume_correlation(tmp_path):
    source=(ROOT/'main/music/music_client.cc').read_text()
    control=source[source.index('    const bool stream_control ='):source.index('    if (strcmp(type->valuestring, "music.hello")')]
    start=source.index('} else if (strcmp(type->valuestring, "music.error")')
    correlation=source[source.index('        auto* request =',start):source.index('        auto* code =',start)]
    started_pos=source.index('        if (cJSON_IsNumber(epoch))')
    gate=source[started_pos+len('        if (cJSON_IsNumber(epoch)) {'):source.index('                if (cJSON_IsString(playback)) playback_id_',started_pos)]
    cpp=tmp_path/'seek_error.cc'
    cpp.write_text(r'''
#include <atomic>
#include <cassert>
#include <mutex>
#include <string>
#include <cstring>
struct cJSON {const char* valuestring=nullptr;double valuedouble=0;bool number=false;};
struct Root {cJSON request{"completed"},playback{"active"},epoch{nullptr,2147483656.0,true};};
cJSON* cJSON_GetObjectItem(Root* r,const char* key){if(!strcmp(key,"requestId"))return &r->request;if(!strcmp(key,"playbackId"))return &r->playback;return &r->epoch;}
bool cJSON_IsString(cJSON* p){return p&&p->valuestring;}bool cJSON_IsNumber(cJSON* p){return p&&p->number;}
void cJSON_Delete(Root*){}
struct Client {std::mutex mutex_;std::string resume_request_id_,playback_id_="active";
 std::atomic_uint32_t stream_epoch_{2147483656u},seek_pending_{0},stop_pending_{0};bool accepted=false;
 void Receive(Root* root){cJSON t{"music.error"};auto* type=&t;
''' + control + correlation + r'''
 accepted=true;}
 void Started(Root* root){auto* epoch=&root->epoch;auto* playback=&root->playback;
''' + gate + r'''
 accepted=true;}}
};
int main(){Root error;Client active;active.Receive(&error);assert(active.accepted);
 Client pending;pending.stream_epoch_=0;pending.seek_pending_=2147483656u;pending.Receive(&error);assert(pending.accepted);
 Client stale;stale.stream_epoch_=0;stale.seek_pending_=2147483657u;stale.Receive(&error);assert(!stale.accepted);
 Client rapid;rapid.stream_epoch_=0;rapid.seek_pending_=2147483657u;rapid.Started(&error);assert(!rapid.accepted&&rapid.seek_pending_==2147483657u);error.epoch.valuedouble=2147483657.0;rapid.Receive(&error);assert(rapid.accepted);
 Client other;error.playback.valuestring="other";other.Receive(&error);assert(!other.accepted);
}
''')
    binary=tmp_path/'seek_error'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_older_begin_completion_cannot_clear_new_seek_target(tmp_path):
    source=(ROOT/'main/music/music_client.cc').read_text()
    start=source.index('requested_paused_ || stop_pending_ != 0);')+len('requested_paused_ || stop_pending_ != 0);')
    completion=source[start:source.index('                if (!running_)',start)]
    cpp=tmp_path/'begin_completion.cc'
    cpp.write_text(r'''
#include <atomic>
#include <cassert>
#include <cstdint>
struct Client {std::atomic_uint32_t seek_pending_{0};
 void FinishBegin(uint32_t pending_for_started){
''' + completion + r'''
 }
};
int main(){Client c;c.seek_pending_=42;c.FinishBegin(41);assert(c.seek_pending_==42);
 c.FinishBegin(42);assert(c.seek_pending_==0);
 c.seek_pending_=43;c.FinishBegin(0);assert(c.seek_pending_==43);}
''')
    binary=tmp_path/'begin_completion'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
