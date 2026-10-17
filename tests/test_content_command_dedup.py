"""执行真实管理回调：同请求重复到达不得将正在处理的下载判成失败。"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).parents[1]


def test_inflight_content_duplicate_waits_for_original_terminal(tmp_path):
    source = (ROOT / 'main/application.cc').read_text()
    callback = source.split('management_client_->OnMessage([this](const std::string& message) {', 1)[1]
    callback = callback.split('management_client_->OnHeartbeat(', 1)[0].rsplit('});', 1)[0]
    json_root = Path('/Users/yuezhenting/esp/esp-idf/components/json/cJSON')
    host = r'''
#include <atomic>
#include <cassert>
#include <cstring>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <vector>
#include "cJSON.h"
#define ESP_LOGI(...) ((void)0)
#define ESP_LOGW(...) ((void)0)
#define ESP_LOGE(...) ((void)0)
#define MALLOC_CAP_INTERNAL 1
#define MALLOC_CAP_8BIT 2
#define pdPASS 1
void (*pending)(void*)=nullptr; void* pending_arg=nullptr;
bool allocate=true; int tasks=0,handled=0; int max_stack=12288;
int xTaskCreateWithCaps(void(*fn)(void*),const char*,int stack_size,void* arg,int,void*,int) {
 if(!allocate || stack_size > max_stack)return 0; pending=fn;pending_arg=arg;++tasks;return pdPASS;
}
void vTaskDeleteWithCaps(void*) {}
struct ContentStorage {
 static ContentStorage& GetInstance(){static ContentStorage s;return s;}
 void BeginTransfer(){} void EndTransfer(){}
};
struct RoleAnimationStore {
 static RoleAnimationStore& GetInstance(){static RoleAnimationStore s;return s;}
 bool IsApplyingRequest(const std::string&){return false;}
};
struct Client {std::vector<std::string> replies;void Send(const char* s){replies.emplace_back(s);}};
struct Application {
 std::mutex mutex_;std::atomic_bool animation_worker_active_{false};
 std::string animation_worker_request_id_;
 std::unique_ptr<Client> management_client_=std::make_unique<Client>();
 void Schedule(std::function<void()> fn){fn();}
 void HandleCustomMessage(cJSON*){++handled;}
 void Receive(const std::string& message){
'''+callback+r'''
 }
};
std::string message(const std::string& id,const std::string& command) {
 return "{\"type\":\"custom\",\"payload\":{\"requestId\":\""+id+
 "\",\"command\":\""+command+"\"}}";
}
int main(){
 for(const auto& cmd:{"prepareRoleVisual","applyRoleAnimations","applyGallery","applyWatchFace"}) {
  Application a;int before=tasks;
  a.Receive(message("original",cmd));assert(tasks==before+1);
  a.Receive(message("original",cmd));
  assert(a.management_client_->replies.empty());assert(tasks==before+1);
  a.Receive(message("other",cmd));assert(a.management_client_->replies.size()==1);
  assert(a.management_client_->replies[0].find("FAILED")!=std::string::npos);
  pending(pending_arg);assert(!a.animation_worker_active_);
  a.Receive(message("other",cmd));assert(tasks==before+2);pending(pending_arg);
 }
 Application b;allocate=false;b.Receive(message("allocation","prepareRoleVisual"));
 assert(!b.animation_worker_active_ && b.management_client_->replies.size()==1);
 allocate=true;b.Receive(message("allocation","prepareRoleVisual"));
 assert(b.animation_worker_active_);pending(pending_arg);
 assert(!b.animation_worker_active_ && handled==9);
 // 连续内部内存仅剩8KB时，头像下载仍须启动；无需重启腾出12KB。
 max_stack=8192;Application constrained;int before=tasks;
 constrained.Receive(message("fragmented","prepareRoleVisual"));
 assert(tasks==before+1 && constrained.management_client_->replies.empty());
 pending(pending_arg);assert(!constrained.animation_worker_active_);
}
'''
    (tmp_path / 'host.cc').write_text(host)
    subprocess.run(['cc', '-c', str(json_root / 'cJSON.c'), '-o', str(tmp_path / 'json.o')], check=True)
    subprocess.run(['c++', '-std=c++17', '-pthread', '-I', str(json_root),
                    str(tmp_path / 'host.cc'), str(tmp_path / 'json.o'),
                    '-o', str(tmp_path / 'host')], check=True)
    subprocess.run([str(tmp_path / 'host')], check=True, timeout=5)
