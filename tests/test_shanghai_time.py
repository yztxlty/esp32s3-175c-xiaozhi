"""执行实际 OTA 校时片段，系统纪元保持 UTC、展示北京时间。"""
from pathlib import Path
import subprocess
ROOT=Path(__file__).parents[1]

def test_actual_ota_utc_epoch_and_shanghai_render(tmp_path):
    source=(ROOT/'main/ota.cc').read_text()
    start=source.index('    has_server_time_ = false;')
    end=source.index('    } else {\n        ESP_LOGW(TAG, "No server_time',start)
    method=source[start:end]+'    }\n'
    program=r'''#include <cassert>
#include <cstdlib>
#include <ctime>
#include <cstring>
#include <sys/time.h>
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGW(...) ((void)0)
struct cJSON { double valuedouble=0; int valueint=0; bool number=false; };
cJSON root_value,time_value,timestamp_value,offset_value;
cJSON* root=&root_value;
cJSON* cJSON_GetObjectItem(cJSON*,const char* key){if(!std::strcmp(key,"server_time"))return &time_value;if(!std::strcmp(key,"timestamp"))return &timestamp_value;return &offset_value;}
bool cJSON_IsObject(cJSON* p){return p==&time_value;}
bool cJSON_IsNumber(cJSON* p){return p->number;}
timeval recorded{};
int fake_settimeofday(const timeval* tv,void*){recorded=*tv;return 0;}
#define settimeofday fake_settimeofday
int main(){bool has_server_time_=true;
// 2026-10-11 18:59:01.234 UTC => 2026-10-12 02:59:01 Asia/Shanghai。
timestamp_value={1791745141234.0,0,true};offset_value={480.0,480,true};
'''+method+r'''
assert(has_server_time_ && recorded.tv_sec==1791745141 && recorded.tv_usec==234000);
setenv("TZ","CST-8",1);tzset();tm local{};localtime_r(&recorded.tv_sec,&local);
char text[40];strftime(text,sizeof(text),"%Y-%m-%d %H:%M:%S",&local);
assert(!strcmp(text,"2026-10-12 02:59:01"));
}'''
    cpp=tmp_path/'time.cc';cpp.write_text(program);binary=tmp_path/'time'
    subprocess.run(['c++','-std=c++17',str(cpp),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)

def test_timezone_set_before_board_and_network_sync():
    app=(ROOT/'main/application.cc').read_text()
    init=app[app.index('void Application::Initialize()'):app.index('void Application::Run()')]
    assert init.index('setenv("TZ", "CST-8", 1);') < init.index('auto& board = Board::GetInstance();')
    ota=(ROOT/'main/ota.cc').read_text()
    assert 'ts += (timezone_offset' not in ota
