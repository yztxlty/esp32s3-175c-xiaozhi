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
