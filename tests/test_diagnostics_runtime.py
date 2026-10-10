"""编译设备实际缓存和gzip代码，验证边界及线上可解码的原始字节。"""
import gzip
import pathlib
import re
import subprocess
ROOT = pathlib.Path(__file__).resolve().parents[1]

def test_real_runtime_window_capacity_gzip_and_retry(tmp_path):
    source = tmp_path / 'check.cc'
    source.write_text(r'''
#include "diagnostics/runtime.h"
#include <cassert>
#include <iostream>
int main() {
 using namespace ygsoul::diagnostics;
 assert(HasUploadMemory(17823,2*1024*1024));
 assert(!HasUploadMemory(7000,2*1024*1024));
 assert(!HasUploadMemory(17823,500*1024));
 Ring ring;
 ring.Add(1, "old\n"); ring.Add(300002, "new\n");
 assert(ring.Snapshot(300002) == "new\n");
 ring.Add(300002,"\n"); assert(ring.Count()==1);
 for(int i=0;i<600;i++) ring.Add(300003+i, std::string(500,'x')+"\n");
 auto data=ring.Snapshot(301000);
 assert(data.size()<=65536 && ring.Count()<=256);
 assert(data.back()=='\n');
 assert(RetrySeconds(0)==5 && RetrySeconds(1)==15 && RetrySeconds(2)==60);
 assert(RetrySeconds(5)==300);
 assert(TerminalStatus(403) && TerminalStatus(410) && !TerminalStatus(401));
 auto gz=Gzip(std::string(70000,'a')+"\n");
 std::cout.write(gz.data(),gz.size());
}
''')
    executable = tmp_path / 'check'
    subprocess.run(['c++','-std=c++17','-I',str(ROOT/'main'),str(source),'-o',str(executable)],check=True)
    result=subprocess.run([str(executable)],check=True,capture_output=True)
    assert gzip.decompress(result.stdout)==b'a'*70000+b'\n'
    assert result.stdout[:10] == b'\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff'

def test_actual_client_authorization_freeze_confirmation_and_binding(tmp_path):
    json_root=pathlib.Path('/Users/yuezhenting/esp/esp-idf/components/json/cJSON')
    common=r'''
#pragma once
#include <cJSON.h>
#include <memory>
#include <string>
#include <vector>
#include <cstring>
#include <ctime>
#include <functional>
#include "device_state.h"
inline long long ticks=1000000;
inline long long esp_timer_get_time(){return ticks;}
inline unsigned esp_random(){return 123;}
inline unsigned esp_get_free_heap_size(){return 100000;}
inline unsigned heap_caps_get_free_size(int){return 100000;}
constexpr int MALLOC_CAP_INTERNAL=1;
enum {ESP_RST_PANIC=4,ESP_RST_INT_WDT,ESP_RST_TASK_WDT,ESP_RST_WDT,ESP_RST_BROWNOUT=9};
inline int esp_reset_reason(){return 1;}
struct AppDesc{const char* version="1.0.67";};
inline const AppDesc* esp_app_get_description(){static AppDesc d;return &d;}
inline int mbedtls_sha256(const unsigned char*,size_t,unsigned char* result,int){memset(result,42,32);return 0;}
#define ESP_LOGI(...)
#define ESP_LOGE(...)
#define pdMS_TO_TICKS(x) (x)
constexpr int pdPASS=1;
inline int xTaskCreate(void(*)(void*),const char*,int,void*,int,void*){return pdPASS;}
inline void vTaskDelay(int){}
struct Reply{int code;std::string body;};
inline std::vector<Reply> replies;
inline std::vector<std::string> paths,bodies;
struct Http {
 Reply reply;size_t offset=0;std::string body;
 void SetTimeout(int){} void SetHeader(const std::string&,const std::string&){}
 void SetContent(std::string&& v){body=std::move(v);}
 bool Open(const char*,const std::string& path){paths.push_back(path);bodies.push_back(body);if(replies.empty())return false;reply=replies.front();replies.erase(replies.begin());return true;}
 int GetStatusCode(){return reply.code;} std::string GetResponseHeader(const char*){return "";}
 int Read(char* buffer,size_t length){auto count=std::min(length,reply.body.size()-offset);memcpy(buffer,reply.body.data()+offset,count);offset+=count;return count;}
 void Close(){}
};
struct Network{std::unique_ptr<Http> CreateHttp(int){return std::make_unique<Http>();}};
struct Board{static Board& GetInstance(){static Board b;return b;} Network* GetNetwork(){static Network n;return &n;}};
struct Application{static Application& GetInstance(){static Application a;return a;} DeviceState GetDeviceState(){return kDeviceStateIdle;}};
struct WifiManager{static WifiManager& GetInstance(){static WifiManager w;return w;} bool IsConnected(){return true;}int GetRssi(){return -60;}};
namespace ygsoul::ydp { struct YdpBootstrap {static YdpBootstrap& GetInstance(){static YdpBootstrap b;return b;}template<class C>void Refresh(const std::string&,C){}}; }
'''
    (tmp_path/'stubs.h').write_text(common)
    for header in ['board.h','application.h','protocols/ydp_bootstrap.h','wifi_manager.h','esp_app_desc.h','esp_heap_caps.h','esp_log.h','esp_random.h','esp_system.h','esp_timer.h','mbedtls/sha256.h','freertos/FreeRTOS.h','freertos/task.h']:
        p=tmp_path/header;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('#include "stubs.h"\n')
    host=r'''
#include "stubs.h"
#include <mutex>
#include <deque>
#define private public
#include "diagnostics/client.h"
#undef private
#include <cassert>
int main(){
 using namespace ygsoul::diagnostics;
 Client c;c.Initialize();
 auto* config=cJSON_Parse("{\"enabled\":true,\"schemaVersion\":1,\"baseUrl\":\"https://test/ydp/v1/diagnostics\",\"token\":\"private-token\",\"expiresAt\":9999999999}");
 c.Configure("DEVICE-1","https://test",config,"binding-1");
 assert(c.started_&&!c.config_.token.empty());
 c.Record("network","CONNECT_TIMEOUT",true);
 Client::Job job=c.automatic_;
 assert(job.raw.find("private-token")==std::string::npos);
 assert(job.raw.find("CONNECT_TIMEOUT")!=std::string::npos);
 c.Freeze(job);auto bytes=job.gzip, summary=job.summary;
 c.Record("network","NEW_EVENT");c.Freeze(job);
 assert(bytes==job.gzip&&summary==job.summary&&job.sha.size()==64);
 int retry=0;
 replies={{200,"{\"data\":{\"reportId\":\"report-1\",\"uploadAllowed\":true}}"},{200,"{}"},{200,"{\"data\":{\"evidenceStatus\":\"WAITING\",\"hasFile\":false}}"}};
 assert(c.Upload(job,c.config_,retry)==503); // HTTP200不能冒充已收到。
 assert(bodies[bodies.size()-2]==bytes);
 job.attempts=1;
 replies={{200,"{\"data\":{\"evidenceStatus\":\"RECEIVED\",\"hasFile\":true}}"}};
 auto requests=paths.size();assert(c.Upload(job,c.config_,retry)==200);
 assert(paths.size()==requests+1); // 超时先查，已收到不重复PUT。
 c.Configure("DEVICE-1","https://test",config,"binding-2");
 assert(c.automatic_.event_id.empty()&&c.ring_.Count()==0);
 cJSON_SetNumberValue(cJSON_GetObjectItem(config,"expiresAt"),1700003600);
 c.Configure("DEVICE-1","https://test",config,"binding-2",1700000000);
 assert(c.config_.valid_until==3601000); // 凭证时钟必须使用认证服务器时间，不受显示时区影响。
 cJSON_Delete(config);
}
'''
    bootstrap=(ROOT/'main/protocols/ydp_bootstrap.cc').read_text()
    clock=re.search(r'std::stoll\(timestamp\)(?:\s*/\s*\d+)?',bootstrap).group()
    host=host.replace('config,"binding-2",1700000000);',
        'config,"binding-2",'+clock+');').replace('Client c;c.Initialize();',
        'const std::string timestamp="1700000000";Client c;c.Initialize();')
    (tmp_path/'host.cc').write_text(host)
    subprocess.run(['cc','-c',str(json_root/'cJSON.c'),'-o',str(tmp_path/'json.o')],check=True)
    binary=tmp_path/'client'
    subprocess.run(['c++','-std=c++17','-pthread','-I',str(tmp_path),'-I',str(json_root),'-I',str(ROOT/'main'),str(tmp_path/'host.cc'),str(ROOT/'main/diagnostics/client.cc'),str(tmp_path/'json.o'),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True,timeout=5)
