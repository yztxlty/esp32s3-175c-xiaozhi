"""定位预滚只在独立音乐 PCM 上裁剪，并保持流代次。"""
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_sample_trim_zero_fractional_cross_frame_and_epoch(tmp_path):
    cpp = tmp_path / 'trim.cc'
    cpp.write_text(r'''
#include "music/music_seek_trim.h"
#include <cassert>
#include <limits>
int main() {
 MusicSeekTrim trim;
 assert(trim.Reset(1, 0));assert(trim.Drop(1, 24000, 480)==0);
 assert(trim.Reset(2, 25.5));assert(trim.Drop(2, 24000, 480)==480);
 assert(trim.Drop(1, 24000, 480)==480); // 旧代次不能消耗新定位剩余量。
 assert(trim.Drop(2, 24000, 480)==132);assert(trim.Drop(2, 24000, 480)==0);
 assert(trim.Reset(3, 0.0625));assert(trim.Drop(3, 24000, 480)==2);
 assert(trim.Reset(4, 6.5));assert(trim.Drop(4, 48000, 960)==312);
 assert(!trim.Reset(5, -1));assert(!trim.Reset(5, std::numeric_limits<double>::infinity()));
 assert(!trim.Reset(5, std::numeric_limits<double>::quiet_NaN()));
}
''', encoding='utf-8')
    binary = tmp_path / 'trim'
    subprocess.run(['c++', '-std=c++17', '-I', str(ROOT / 'main'), str(cpp), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_started_and_state_messages_bind_epoch_and_discard():
    source = (ROOT / 'main/music/music_client.cc').read_text(encoding='utf-8')
    assert '"seekDiscardMs"' in source
    assert '"startPaused"' in source
    state = source[source.index('void MusicClient::ReportPlaybackState('):source.index('void MusicClient::Run(')]
    assert '\\"streamEpoch\\"' in state
    assert 'if (epoch == 0)' in state
    assert 'GetActiveEpoch()' in state
    assert 'GetPlayedSamples()' in state
    assert 'player_.FeedEnd(frame.epoch)' in source
    assert 'player_.Feed(frame.payload, frame.payload_size, frame.epoch)' in source


def test_real_state_report_rejects_stale_epoch_and_requires_audio(tmp_path):
    source = (ROOT / 'main/music/music_client.cc').read_text(encoding='utf-8')
    method = source[source.index('void MusicClient::ReportPlaybackState('):source.index('void MusicClient::Run(')]
    cpp = tmp_path / 'state.cc'
    cpp.write_text(r'''
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstring>
#include <functional>
#include <mutex>
#include <string>
#include <vector>
#define ESP_LOGI(...) ((void)0)
enum class MusicUiState { kReady,kBuffering,kPlaying,kPaused,kFailed };
struct Player {
 uint32_t epoch=0, played_epoch=0, samples=0, ms=0;
 uint32_t GetActiveEpoch(){return epoch;} uint32_t GetPlayedEpoch(){return played_epoch;}
 uint32_t GetPlayedSamples(){return samples;} uint32_t GetPlayedMs(){return ms;}
};
struct Socket {std::vector<std::string> sent; void Send(const std::string& message){sent.push_back(message);}};
struct MusicClient {
 std::mutex mutex_; std::atomic_uint32_t stream_epoch_{0},expected_sequence_{0},position_ms_{0};
 std::atomic<MusicUiState> ui_state_{MusicUiState::kReady};
 std::string playback_id_; bool connected_=true; Socket socket; Socket* websocket_=&socket;
 Player player_; std::function<void()> on_changed_;
 uint32_t GetPositionMs(){return position_ms_+player_.ms;}
 void ReportPlaybackState(const char*,uint32_t);
};
''' + method + r'''
int main(){
 MusicClient c; c.stream_epoch_=0x80000002; c.playback_id_="new"; c.position_ms_=1500;
 c.player_={0x80000002,0x80000002,0,0};
 c.ReportPlaybackState("COMPLETED",1);
 assert(c.stream_epoch_==0x80000002 && c.playback_id_=="new" && c.socket.sent.empty());
 c.ReportPlaybackState("PLAYING",0x80000002); assert(c.socket.sent.empty());
 c.player_.samples=480; c.player_.ms=20; c.ui_state_=MusicUiState::kPaused;
 c.ReportPlaybackState("PLAYING",0x80000002); assert(c.socket.sent.empty());
 c.ui_state_=MusicUiState::kBuffering; c.ReportPlaybackState("PLAYING",0x80000002);
 assert(c.socket.sent.size()==1);
 assert(c.socket.sent.back().find("\"streamEpoch\":2147483650")!=std::string::npos);
 assert(c.socket.sent.back().find("\"positionMs\":1520")!=std::string::npos);
 c.player_.epoch=0; c.ReportPlaybackState("COMPLETED",0x80000002);
 assert(c.socket.sent.size()==2 && c.stream_epoch_==0 && c.playback_id_.empty());
 c.ReportPlaybackState("PLAYING",0); assert(c.socket.sent.size()==2);
 // 新 started 尚未重建播放器时，不得叠加旧流时间或报告首帧。
 c.stream_epoch_=0x80000003;c.playback_id_="next";c.position_ms_=3000;
 c.ReportPlaybackState("PLAYING",0x80000003);assert(c.socket.sent.size()==2);
 c.ReportPlaybackState("STOPPED",0x80000003);
 assert(c.socket.sent.back().find("\"positionMs\":3000")!=std::string::npos);
}
''', encoding='utf-8')
    binary = tmp_path / 'state'
    subprocess.run(['c++', '-std=c++17', str(cpp), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
