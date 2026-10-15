"""真实 Wi-Fi 功耗仲裁方法：音乐与下载结束不能互相覆盖。"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_music_performance_keeps_other_callers_requested_level(tmp_path):
    source = (ROOT / 'main/boards/common/wifi_board.cc').read_text()
    methods = source[source.index('void WifiBoard::SetPowerSaveLevel('):source.index('std::string WifiBoard::GetDeviceStatusJson(')]
    assert 'void WifiBoard::SetMusicPerformanceMode(' in methods, '缺少独立音乐性能请求，音乐与下载会覆盖同一功耗状态'
    program = r'''
#include <cassert>
#include <mutex>
enum class PowerSaveLevel {LOW_POWER, BALANCED, PERFORMANCE};
using WifiPowerSaveLevel=PowerSaveLevel;
struct WifiManager {
 PowerSaveLevel level=PowerSaveLevel::LOW_POWER;
 static WifiManager& GetInstance(){static WifiManager w;return w;}
 void SetPowerSaveLevel(PowerSaveLevel l){level=l;}
};
struct WifiBoard {
 std::mutex power_save_mutex_;
 PowerSaveLevel requested_power_save_level_=PowerSaveLevel::LOW_POWER;
 bool music_performance_mode_=false;
 void SetPowerSaveLevel(PowerSaveLevel);
 void SetMusicPerformanceMode(bool);
 void ApplyPowerSaveLevelLocked();
};
''' + methods + r'''
int main(){WifiBoard b;auto& w=WifiManager::GetInstance();
 b.SetMusicPerformanceMode(true);assert(w.level==PowerSaveLevel::PERFORMANCE);
 b.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
 b.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);assert(w.level==PowerSaveLevel::PERFORMANCE);
 b.SetMusicPerformanceMode(false);assert(w.level==PowerSaveLevel::LOW_POWER);
 b.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);b.SetMusicPerformanceMode(true);
 b.SetMusicPerformanceMode(false);assert(w.level==PowerSaveLevel::PERFORMANCE);
 b.SetPowerSaveLevel(PowerSaveLevel::BALANCED);assert(w.level==PowerSaveLevel::BALANCED);
 b.SetMusicPerformanceMode(true);b.SetMusicPerformanceMode(false);assert(w.level==PowerSaveLevel::BALANCED);
}
'''
    cpp=tmp_path/'music_power.cc';cpp.write_text(program)
    binary=tmp_path/'music_power'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
