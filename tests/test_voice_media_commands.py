"""主机执行实际菜单与续播逻辑；成功必须由真实播放器状态确认。"""
from pathlib import Path
import subprocess
ROOT = Path(__file__).parents[1]
BOARD = ROOT/'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc'


def method(source, signature):
    start = source.index(signature)
    return source[start:source.index('\n}', start)+2]


def test_resume_waits_for_playlist_and_real_pcm_playing(tmp_path):
    source = (ROOT/'main/music/music_client.cc').read_text()
    body = method(source, 'const char* MusicClient::ResumeLast(')
    program = r'''
#include <cassert>
#include <string>
#include <vector>
#include <mutex>
#include <atomic>
#include <cstdint>
#include <cstring>
#include "cJSON.h"
enum class MusicUiState { kConnecting, kReady, kBuffering, kPlaying, kPaused, kDisconnected, kFailed };
struct Player { unsigned played=0; unsigned GetPlayedMs(){return played;} };
struct MusicClient {
 std::mutex mutex_;std::string resume_request_id_; bool resume_sent_=false,playlist_received_=false;
 std::atomic_uint32_t resume_epoch_{0},stream_epoch_{7};std::vector<int> tracks_{1};
 std::atomic<MusicUiState> ui_state_{MusicUiState::kConnecting};bool connected_=true;
 std::vector<std::string> messages; Player player_;
 bool Send(const std::string& msg){messages.push_back(msg);return connected_;}
 void SetUiState(MusicUiState s){ui_state_=s;}
 const char* ResumeLast(const std::string& request_id);
};
'''+body+r'''
int main(){MusicClient c;assert(c.ResumeLast("r1")==nullptr);assert(c.messages.empty());
 c.ui_state_=MusicUiState::kReady;assert(c.ResumeLast("r1")==nullptr);assert(c.messages.empty());
 c.playlist_received_=true;assert(c.ResumeLast("r1")==nullptr);assert(c.messages.size()==1);
 auto j=cJSON_Parse(c.messages[0].c_str());assert(cJSON_IsTrue(cJSON_GetObjectItem(j,"resume")));
 assert(std::string(cJSON_GetObjectItem(j,"requestId")->valuestring)=="r1");assert(!cJSON_GetObjectItem(j,"trackId"));cJSON_Delete(j);
 assert(c.ResumeLast("r1")==nullptr);assert(c.messages.size()==1);
 c.ui_state_=MusicUiState::kPlaying;assert(c.ResumeLast("r1")==nullptr);
 c.resume_epoch_=7;assert(std::string(c.ResumeLast("r1")).empty());
 MusicClient playing;playing.ui_state_=MusicUiState::kPlaying;assert(std::string(playing.ResumeLast("p")).empty());assert(playing.messages.empty());
 MusicClient paused;paused.ui_state_=MusicUiState::kPaused;assert(paused.ResumeLast("p")==nullptr);
 assert(paused.messages.size()==1 && paused.messages[0].find("music.playback.resume")!=std::string::npos);
 assert(paused.ResumeLast("p")==nullptr);assert(paused.messages.size()==1);
 paused.ui_state_=MusicUiState::kPlaying;assert(std::string(paused.ResumeLast("p")).empty());
 MusicClient empty;empty.ui_state_=MusicUiState::kReady;empty.playlist_received_=true;empty.tracks_.clear();
 assert(std::string(empty.ResumeLast("e"))=="music_playlist_empty");assert(empty.messages.empty());
 MusicClient failed;failed.ui_state_=MusicUiState::kFailed;assert(std::string(failed.ResumeLast("f"))=="music_playback_failed");
 MusicClient offline;offline.ui_state_=MusicUiState::kDisconnected;assert(std::string(offline.ResumeLast("d"))=="music_disconnected");}
'''
    cjson=ROOT.parent/'esp-idf/components/json/cJSON'
    p=tmp_path/'resume.cc';p.write_text(program);obj=tmp_path/'json.o';exe=tmp_path/'resume'
    subprocess.run(['cc','-c',str(cjson/'cJSON.c'),'-o',str(obj)],check=True)
    subprocess.run(['c++','-std=c++17','-I'+str(cjson),str(p),str(obj),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True)


def compile_run(tmp_path, code, json=False, launcher=False):
    p=tmp_path/'media.cc';p.write_text(code);exe=tmp_path/'media'
    args=['c++','-std=c++17','-I'+str(ROOT/'main'),str(p)]
    if json:
        cjson=ROOT.parent/'esp-idf/components/json/cJSON';obj=tmp_path/'json.o'
        subprocess.run(['cc','-c',str(cjson/'cJSON.c'),'-o',str(obj)],check=True)
        args += ['-I'+str(cjson),str(obj)]
    if launcher: args += [str(ROOT/'main/ui/ygsoul_launcher_state.cc')]
    subprocess.run(args+['-o',str(exe)],check=True);subprocess.run([str(exe)],check=True)


def test_actual_existing_menu_navigation_requires_visible_page(tmp_path):
    source=BOARD.read_text();start=source.index('    bool OpenMediaMenu(')
    body=source[start:source.index('\n    const char* ResumeMusic(',start)].replace(' override','')
    code=r'''
#include <cassert>
#include <cstring>
#include <memory>
#include "ui/ygsoul_launcher_state.h"
constexpr int LV_OBJ_FLAG_HIDDEN=1;
struct Panel {bool hidden=true;}; bool lv_obj_has_flag(Panel* p,int){return p->hidden;}
struct GalleryStore {static GalleryStore& GetInstance(){static GalleryStore g;return g;}size_t Count(){return 3;}};
struct Board {static Board& GetInstance(){static Board b;return b;}void WakeScreen(){}};
struct MusicClient {int stops=0;void StopPlayback(){++stops;}void SetBusy(bool){}};
struct DisplayLockGuard {bool locked;template<class T> DisplayLockGuard(T* t):locked(t->lock_ok){}explicit operator bool(){return locked;}};
struct Display {bool lock_ok=true,render_ok=true; Panel panel;Panel* launcher_panel_=&panel;Panel* launcher_content_=&panel;
 YGSoulLauncherState launcher_state_;std::unique_ptr<MusicClient> music_client_;int starts=0,renders=0;
 void ClosePhysicalPopup(){}void StartMusicClient(){++starts;if(!music_client_)music_client_=std::make_unique<MusicClient>();}
 void RenderLauncher(){++renders;if(render_ok)panel.hidden=false;}
'''+body+r'''};
int main(){Display d;assert(!d.OpenMediaMenu("bad"));assert(d.renders==0);
 assert(d.OpenMediaMenu("music"));assert(d.launcher_state_.page()==YGSoulPage::kMusicPlaylist);
 assert(d.OpenMediaMenu("music",true));assert(d.launcher_state_.page()==YGSoulPage::kMusicPlayer);
 assert(d.OpenMediaMenu("gallery"));assert(d.launcher_state_.page()==YGSoulPage::kGallery && d.music_client_->stops==1);
 d.lock_ok=false;assert(!d.OpenMediaMenu("music"));
 Display hidden;hidden.render_ok=false;assert(!hidden.OpenMediaMenu("music"));}
'''
    compile_run(tmp_path,code,launcher=True)


def test_actual_application_poll_and_parameter_dispatch(tmp_path):
    source=(ROOT/'main/application.cc').read_text()
    poll=method(source,'void Application::PollMusicResume()')
    start=source.index('    } else if (strcmp(command->valuestring, "openMenu")')
    end=source.index('    } else if (strcmp(command->valuestring, "setVolume")',start)
    dispatch=source[start:end].replace('    } else if (','    if (',1)+'    }\n'
    code=r'''
#include <cassert>
#include <cstring>
#include <string>
#include <deque>
#include <utility>
#include "cJSON.h"
long long now=1;long long esp_timer_get_time(){return now;}
struct Display {int opens=0,cancels=0;const char* result=nullptr;bool menu_ok=true;
 bool OpenMediaMenu(const char*,bool){++opens;return menu_ok;}
 const char* ResumeMusic(const std::string&){return result;}
 void CancelMusicResume(){++cancels;}};
struct Board {Display display;static Board& GetInstance(){static Board b;return b;}Display* GetDisplay(){return &display;}};
struct Application {std::string music_resume_request_id_;long long music_resume_started_at_=0;
 std::deque<std::pair<std::string,std::string>> music_resume_results_;int fences=0,replies=0;std::string error;bool standby=true;
 bool EnterVoiceStandby(){++fences;return standby;}
 void ReportMusicResumeResult(const std::string&,const char* e){++replies;error=e;}
 void PollMusicResume();
 void Apply(const char* cmd,const char* params,const char* id){
 auto root=cJSON_Parse(params);auto payload=cJSON_CreateObject();cJSON_AddItemToObject(payload,"params",root);
 auto command=cJSON_CreateString(cmd);auto request_id=cJSON_CreateString(id);auto& board=Board::GetInstance();
 bool succeeded=false;const char* error_code=nullptr;
'''+dispatch+r'''
 error=error_code?error_code:(succeeded?"":"pending");
 cJSON_Delete(payload);cJSON_Delete(command);cJSON_Delete(request_id);}
};
'''+poll+r'''
int main(){Application a;auto& d=Board::GetInstance().display;
 a.Apply("openMenu",R"({"menu":"gallery","bindingVersion":"v1"})","g");assert(a.error.empty()&&d.opens==1&&a.fences==1);
 a.Apply("openMenu",R"({"menu":"bad"})","x");assert(a.error=="invalid_params"&&d.opens==1);
 a.Apply("resumeMusic",R"({"mode":"last","extra":1})","x");assert(a.error=="invalid_params");
 a.Apply("resumeMusic",R"({"mode":"first"})","x");assert(a.error=="invalid_params");
 a.Apply("resumeMusic",R"({"mode":"last","bindingVersion":1})","x");assert(a.error=="invalid_params");
 a.Apply("resumeMusic","null","x");assert(a.error=="invalid_params");
 a.Apply("resumeMusic",R"({"mode":"last"})","r1");assert(a.music_resume_request_id_=="r1"&&a.replies==0);
 int opens=d.opens,fences=a.fences;
 a.Apply("resumeMusic",R"({"mode":"last"})","r1");assert(d.opens==opens&&a.fences==fences);
 a.Apply("resumeMusic",R"({"mode":"last"})","r2");assert(a.error=="music_resume_busy"&&d.opens==opens);
 now=19999999;a.PollMusicResume();assert(a.replies==0);
 now=20000001;a.PollMusicResume();assert(a.error=="music_resume_timeout"&&a.replies==1&&a.music_resume_request_id_.empty()&&d.cancels==1);
 a.Apply("resumeMusic",R"({"mode":"last"})","r1");assert(a.replies==2&&d.opens==opens);
 d.result="";a.Apply("resumeMusic",R"({"mode":"last"})","r2");assert(a.error.empty()&&a.replies==3&&a.music_resume_request_id_.empty());
 d.result="music_disconnected";a.Apply("resumeMusic",R"({"mode":"last"})","r3");assert(a.error=="music_disconnected"&&a.replies==4);}
'''
    compile_run(tmp_path,code,json=True)


def test_actual_playback_checkpoint_reports_output_position_and_ignores_old_epoch(tmp_path):
    source=(ROOT/'main/music/music_client.cc').read_text();body=method(source,'void MusicClient::ReportPlaybackState(')
    code=r'''
#include <cassert>
#include <atomic>
#include <memory>
#include <mutex>
#include <string>
#include <vector>
#include <functional>
#include <cstring>
#include <cstdint>
#include "cJSON.h"
#define ESP_LOGI(...)
enum class MusicUiState {kPlaying,kPaused,kReady,kBuffering,kFailed};
struct WebSocket {std::vector<std::string> sent;void Send(std::string s){sent.push_back(s);}};
struct Player {uint32_t active_epoch=9,played_epoch=9,played_samples=1,played_ms=6012;
 uint32_t GetActiveEpoch(){return active_epoch;} uint32_t GetPlayedEpoch(){return played_epoch;}
 uint32_t GetPlayedSamples(){return played_samples;} uint32_t GetPlayedMs(){return played_ms;}};
struct MusicClient {std::mutex mutex_;std::atomic_uint32_t stream_epoch_{9},expected_sequence_{2};
 std::atomic_uint32_t position_ms_{34000};Player player_;
 std::atomic<MusicUiState> ui_state_{MusicUiState::kPlaying};std::string playback_id_="p1";bool connected_=true;
 std::unique_ptr<WebSocket> websocket_=std::make_unique<WebSocket>();std::function<void()> on_changed_;
 unsigned GetPositionMs(){return 34000+6012;}
 void ReportPlaybackState(const char*,uint32_t expected_epoch=0);};
'''+body+r'''
int main(){MusicClient c;c.ReportPlaybackState("PLAYING",8);assert(c.websocket_->sent.empty());
 c.player_.active_epoch=8;c.ReportPlaybackState("PLAYING",9);assert(c.websocket_->sent.empty());
 c.player_.active_epoch=9;c.player_.played_samples=0;c.ReportPlaybackState("PLAYING",9);assert(c.websocket_->sent.empty());
 c.player_.played_samples=1;
 c.ReportPlaybackState("PLAYING",9);assert(c.websocket_->sent.size()==1);
 auto j=cJSON_Parse(c.websocket_->sent.back().c_str());assert(cJSON_GetObjectItem(j,"positionMs")->valueint==40012);cJSON_Delete(j);
 c.ui_state_=MusicUiState::kPaused;c.ReportPlaybackState("PAUSED");assert(c.websocket_->sent.size()==2);
 c.ReportPlaybackState("STOPPED");assert(c.websocket_->sent.size()==3&&c.stream_epoch_==0&&c.playback_id_.empty());
 j=cJSON_Parse(c.websocket_->sent.back().c_str());assert(cJSON_GetObjectItem(j,"positionMs")->valueint==40012);cJSON_Delete(j);}
'''
    compile_run(tmp_path,code,json=True)
