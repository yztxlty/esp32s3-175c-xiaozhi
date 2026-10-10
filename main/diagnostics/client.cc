#include "client.h"
#include "board.h"
#include "application.h"
#include "protocols/ydp_bootstrap.h"
#include "wifi_manager.h"
#include "cJSON.h"
#include "esp_app_desc.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "mbedtls/sha256.h"
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <algorithm>
#include <ctime>
#include <deque>

namespace ygsoul::diagnostics {
namespace {
uint64_t Now() { return esp_timer_get_time()/1000; }
std::string Text(const cJSON* json, const char* key) {
    auto* item=cJSON_GetObjectItemCaseSensitive(json,key);
    return cJSON_IsString(item) ? item->valuestring : "";
}
std::string Json(cJSON* json) {
    char* data=cJSON_PrintUnformatted(json);
    std::string result=data ? data : ""; cJSON_free(data); return result;
}
bool Identifier(const std::string& value) {
    return !value.empty() && value.size()<=64 && std::all_of(value.begin(),value.end(),[](unsigned char c) {
        return (c>='a'&&c<='z')||(c>='A'&&c<='Z')||(c>='0'&&c<='9')||c=='_'||c=='.'||c=='-';
    });
}
bool Received(const cJSON* data) {
    return Text(data,"evidenceStatus")=="RECEIVED" && cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(data,"hasFile"));
}
}
Client& Client::GetInstance() { static Client instance; return instance; }
void Client::Initialize() {
    { std::lock_guard<std::mutex> guard(mutex_);
      if (!boot_id_.empty()) return;
      char id[33]; snprintf(id,sizeof(id),"%08lx%08lx%08lx%08lx",(unsigned long)esp_random(),(unsigned long)esp_random(),(unsigned long)esp_random(),(unsigned long)esp_random());
      boot_id_=id;
    }
    auto reason=esp_reset_reason();
    const char* names[]={"UNKNOWN","POWERON","EXTERNAL","SOFTWARE","PANIC","INT_WDT","TASK_WDT","WDT","DEEPSLEEP","BROWNOUT","SDIO"};
    const char* name=reason>=0 && reason<=10 ? names[reason] : "OTHER";
    Record("system",name,reason==ESP_RST_PANIC||reason==ESP_RST_INT_WDT||reason==ESP_RST_TASK_WDT||reason==ESP_RST_WDT||reason==ESP_RST_BROWNOUT);
}
void Client::Configure(const std::string& id, const std::string& endpoint, const cJSON* config, const std::string& binding_version, int64_t server_time) {
    std::lock_guard<std::mutex> guard(mutex_);
    if (!cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(config,"enabled"))) {
        ESP_LOGI("Diagnostics","Configuration disabled"); config_={}; return;
    }
    auto* schema=cJSON_GetObjectItemCaseSensitive(config,"schemaVersion");
    auto* expiry=cJSON_GetObjectItemCaseSensitive(config,"expiresAt");
    const auto base=Text(config,"baseUrl"), token=Text(config,"token");
    // 现有OTA显示时钟含时区偏移，凭证寿命使用认证挑战的UTC秒。
    const int64_t now=server_time ? server_time : time(nullptr);
    if (!cJSON_IsNumber(schema)||schema->valueint!=1||!cJSON_IsNumber(expiry)||
        base!=endpoint+"/ydp/v1/diagnostics"||base.rfind("https://",0)!=0||token.empty()||id.empty()||
        token.find_first_of("\r\n")!=std::string::npos||id.find_first_of("\r\n")!=std::string::npos||
        now<1700000000||expiry->valuedouble<=now) {
        ESP_LOGE("Diagnostics","Configuration rejected schema=%d base=%d clock=%d expiry=%d",
            cJSON_IsNumber(schema)&&schema->valueint==1,base==endpoint+"/ydp/v1/diagnostics",
            now>=1700000000,cJSON_IsNumber(expiry)&&expiry->valuedouble>now);
        return;
    }
    if (!config_.id.empty() && (config_.id!=id || binding_version_!=binding_version ||
        (binding_version.empty() && config_.token!=token))) {
        ++generation_; ring_={}; automatic_={}; last_automatic_=0;
    }
    binding_version_=binding_version;
    const uint64_t remaining=static_cast<uint64_t>(expiry->valuedouble-now)*1000;
    config_={id,base,token,endpoint,Now()+(remaining>300000 ? remaining-300000 : 0),Now()+remaining,60,generation_};
    auto* poll=cJSON_GetObjectItemCaseSensitive(config,"pollIntervalSeconds");
    if (cJSON_IsNumber(poll)) config_.poll_seconds=std::max(60,poll->valueint);
    ESP_LOGI("Diagnostics","Configured device=%s poll=%d",id.c_str(),config_.poll_seconds);
    if (!timer_) {
        esp_timer_create_args_t args = {};
        args.callback = [](void* arg) { static_cast<Client*>(arg)->Tick(); };
        args.arg = this; args.dispatch_method = ESP_TIMER_TASK;
        args.name = "diagnostics_poll"; args.skip_unhandled_events = true;
        if (esp_timer_create(&args,&timer_)==ESP_OK) esp_timer_start_periodic(timer_,1000000);
    }
}
void Client::Tick() {
    std::lock_guard<std::mutex> guard(mutex_);
    if (started_ || config_.token.empty() || !WifiManager::GetInstance().IsConnected() ||
        (automatic_.event_id.empty() && Now()<next_poll_)) return;
    auto state=Application::GetInstance().GetDeviceState();
    if (state==kDeviceStateUpgrading||state==kDeviceStateWifiConfiguring||state==kDeviceStateActivating||
        !HasUploadMemory(heap_caps_get_free_size(MALLOC_CAP_INTERNAL),esp_get_free_heap_size())) return;
    started_=true;
    next_poll_=Now()+static_cast<uint64_t>(config_.poll_seconds)*1000;
    if (xTaskCreateWithCaps([](void* arg) {
            auto* client=static_cast<Client*>(arg);
            client->Run();
            { std::lock_guard<std::mutex> lock(client->mutex_);
              client->started_=false; client->capturing_=false; client->ring_={}; }
            vTaskDeleteWithCaps(nullptr);
        },"diagnostics",8192,this,1,nullptr,MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT)!=pdPASS) {
        started_=false;
        ESP_LOGE("Diagnostics","Task allocation failed");
    }
}

void Client::RefreshCredentials() {
    std::lock_guard<std::mutex> guard(mutex_);
    if (refreshing_) return;
    refreshing_=true;
    // 认证含HTTPS及NVS写入：短时内部栈任务，不阻塞处理语音事件的主线程。
    if (xTaskCreateWithCaps([](void* arg) {
            auto* client=static_cast<Client*>(arg);
            std::string endpoint;
            { std::lock_guard<std::mutex> lock(client->mutex_); endpoint=client->config_.endpoint; }
            if (!endpoint.empty()) ygsoul::ydp::YdpBootstrap::GetInstance().Refresh(endpoint,[](bool,const auto&,const auto&){});
            { std::lock_guard<std::mutex> lock(client->mutex_); client->refreshing_=false; }
            vTaskDeleteWithCaps(nullptr);
        },"diagnostics_auth",8192,this,1,nullptr,MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT)!=pdPASS) {
        refreshing_=false;
        ESP_LOGE("Diagnostics","Credential refresh task allocation failed");
    }
}

void Client::Record(const char* module, const char* event, bool abnormal) {
    if (!Identifier(module)||std::string(module).size()>32||!Identifier(event)) return;
    std::lock_guard<std::mutex> guard(mutex_);
    const auto now=Now();
    if (!capturing_ && (!abnormal || (last_automatic_ && now-last_automatic_<300000))) return;
    auto* row=cJSON_CreateObject();
    if (!row) return;
    cJSON_AddNumberToObject(row,"schemaVersion",1);
    cJSON_AddStringToObject(row,"module",module);
    cJSON_AddStringToObject(row,"event",event);
    cJSON_AddStringToObject(row,"errorCode",abnormal ? event : "");
    cJSON_AddStringToObject(row,"level",abnormal ? "ERROR" : "INFO");
    cJSON_AddNumberToObject(row,"uptimeMs",now);
    cJSON_AddNumberToObject(row,"sequence",++sequence_);
    cJSON_AddNumberToObject(row,"heapFreeBytes",esp_get_free_heap_size());
    if (std::string(module)=="system" && std::string(event)!="HEALTH") cJSON_AddStringToObject(row,"resetReason",event);
    if (WifiManager::GetInstance().IsConnected()) cJSON_AddNumberToObject(row,"networkRssi",std::clamp(WifiManager::GetInstance().GetRssi(),-127,0));
    auto line=Json(row); cJSON_Delete(row);
    if (line.empty()) return;
    if (capturing_) ring_.Add(now,line+"\n");
    if (abnormal && automatic_.event_id.empty() && (!last_automatic_||now-last_automatic_>=300000)) {
        automatic_.event_id=boot_id_+"-"+std::to_string(sequence_);
        automatic_.sequence=sequence_; automatic_.occurred_ms=now;
        automatic_.module=module; automatic_.error=event; automatic_.raw=line+"\n";
        automatic_.collect_until=now+30000; capturing_=true;
        automatic_.deadline=now+86400000; last_automatic_=now;
    }
}
int Client::Request(const Config& cfg, const char* method, const std::string& path,
                    const std::string& body, std::string& response, int& retry_after, bool gzip,
                    const std::string& sha) {
    auto http=Board::GetInstance().GetNetwork()->CreateHttp(4);
    http->SetTimeout(30000);
    http->SetHeader("Device-Id",cfg.id); http->SetHeader("Authorization","Bearer "+cfg.token);
    http->SetHeader("Content-Type",gzip ? "application/gzip" : "application/json");
    if (gzip) http->SetHeader("X-Content-SHA256",sha);
    if (!body.empty()) http->SetContent(std::string(body));
    if (!http->Open(method,cfg.base+path)) { http->Close(); return 0; }
    const int status=http->GetStatusCode();
    const std::string header=http->GetResponseHeader("Retry-After");
    if (!header.empty() && header.size()<10 && std::all_of(header.begin(),header.end(),[](char c){return c>='0'&&c<='9';})) retry_after=std::min(86400,atoi(header.c_str()));
    response.clear(); char buf[512]; int size;
    while ((size=http->Read(buf,sizeof(buf)))>0) {
        if (response.size()+size>8192) { http->Close(); return 0; }
        response.append(buf,size);
    }
    http->Close(); return size<0 ? 0 : status;
}
void Client::Freeze(Job& job) {
    if (!job.gzip.empty()) return;
    job.gzip=Gzip(job.raw); job.raw.clear(); job.raw.shrink_to_fit();
    unsigned char digest[32]; mbedtls_sha256(reinterpret_cast<const unsigned char*>(job.gzip.data()),job.gzip.size(),digest,0);
    char hash[65]; for(int i=0;i<32;i++) snprintf(hash+2*i,3,"%02x",digest[i]); job.sha=hash;
    auto* summary=cJSON_CreateObject();
    cJSON_AddNumberToObject(summary,"schemaVersion",1);
    cJSON_AddStringToObject(summary,"eventId",job.event_id.c_str());
    cJSON_AddStringToObject(summary,"bootId",boot_id_.c_str());
    cJSON_AddNumberToObject(summary,"sequence",job.sequence);
    cJSON_AddStringToObject(summary,"source",job.user ? "user" : "device");
    if (job.user) cJSON_AddStringToObject(summary,"reportId",job.report_id.c_str());
    cJSON_AddStringToObject(summary,"firmwareVersion",esp_app_get_description()->version);
    cJSON_AddStringToObject(summary,"module",job.module.c_str());
    cJSON_AddStringToObject(summary,"errorCode",job.error.c_str());
    cJSON_AddNumberToObject(summary,"uptimeMs",job.occurred_ms);
    cJSON_AddNumberToObject(summary,"logBytes",job.gzip.size());
    cJSON_AddStringToObject(summary,"logSha256",job.sha.c_str());
    job.summary=Json(summary); cJSON_Delete(summary);
}
int Client::Upload(Job& job, const Config& cfg, int& retry_after) {
    std::string response;
    if (!job.report_id.empty() && job.attempts>0) {
        int status=Request(cfg,"GET","/reports/"+job.report_id,"",response,retry_after);
        auto* json=cJSON_Parse(response.c_str()); auto* data=cJSON_GetObjectItemCaseSensitive(json,"data");
        const bool done=status==200 && Received(data); cJSON_Delete(json);
        if(done) return 200;
        if(status!=200) return status;
    }
    int status=Request(cfg,"POST","/reports",job.summary,response,retry_after);
    if(status!=200) return status;
    auto* json=cJSON_Parse(response.c_str()); auto* data=cJSON_GetObjectItemCaseSensitive(json,"data");
    const auto id=Text(data,"reportId"); const bool received=Received(data);
    const bool allowed=cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(data,"uploadAllowed"));
    cJSON_Delete(json);
    if(!Identifier(id) || (!job.report_id.empty()&&job.report_id!=id)) return 422;
    job.report_id=id;
    if(received) return 200;
    if(!allowed) return 410;
    status=Request(cfg,"PUT","/reports/"+id+"/files/runtime",job.gzip,response,retry_after,true,job.sha);
    if(status!=200) return status;
    status=Request(cfg,"GET","/reports/"+id,"",response,retry_after);
    json=cJSON_Parse(response.c_str()); data=cJSON_GetObjectItemCaseSensitive(json,"data");
    const bool done=status==200&&Received(data); cJSON_Delete(json);
    return done ? 200 : (status==200 ? 503 : status);
}
void Client::Run() {
    Job job;
    auto& finished=finished_;
    uint64_t poll_at=0, health_at=0, refresh_at=0, job_generation=1;
    while(true) {
        vTaskDelay(pdMS_TO_TICKS(1000));
        const auto now=Now();
        if(!job.event_id.empty()&&now>=health_at) { Record("system","HEALTH"); health_at=now+10000; }
        Config cfg; { std::lock_guard<std::mutex> guard(mutex_); cfg=config_; }
        if(!job.event_id.empty() && job_generation!=cfg.generation) { job={}; poll_at=0; }
        if(cfg.token.empty()||!WifiManager::GetInstance().IsConnected()) {
            if(job.event_id.empty() || now>=job.deadline) return;
            continue;
        }
        auto state=Application::GetInstance().GetDeviceState();
        if(state==kDeviceStateUpgrading||state==kDeviceStateWifiConfiguring||state==kDeviceStateActivating||
           !HasUploadMemory(heap_caps_get_free_size(MALLOC_CAP_INTERNAL),esp_get_free_heap_size())) {
            if(job.event_id.empty() || now>=job.deadline) return;
            continue;
        }
        if(now>=cfg.renew_at && now>=refresh_at && state==kDeviceStateIdle &&
           heap_caps_get_free_size(MALLOC_CAP_INTERNAL)>=32768) {
            RefreshCredentials();
            refresh_at=now+60000;
            { std::lock_guard<std::mutex> guard(mutex_); cfg=config_; }
        }
        if(now>=cfg.valid_until) {
            if(job.event_id.empty() || now>=job.deadline) return;
            continue;
        }
        if(job.event_id.empty()&&now>=poll_at) {
            std::string response; int retry=0;
            const int status=Request(cfg,"GET","/commands","",response,retry);
            poll_at=now+static_cast<uint64_t>(status==429 ? std::max(retry,300) : cfg.poll_seconds)*1000;
            { std::lock_guard<std::mutex> guard(mutex_); next_poll_=poll_at; }
            if(status==401) { refresh_at=0; std::lock_guard<std::mutex> guard(mutex_); config_.renew_at=now; }
            auto* json=cJSON_Parse(response.c_str()); auto* data=cJSON_GetObjectItemCaseSensitive(json,"data");
            auto* items=cJSON_GetObjectItemCaseSensitive(data,"items"); auto* item=static_cast<cJSON*>(nullptr);
            if(status==200) cJSON_ArrayForEach(item,items) {
                auto* args=cJSON_GetObjectItemCaseSensitive(item,"args");
                const auto id=Text(args,"reportId");
                if(Text(item,"command")!="diagnostics.collect"||Text(item,"requestId")!=id||!Identifier(id)||
                    std::find(finished.begin(),finished.end(),id)!=finished.end()) continue;
                auto* after=cJSON_GetObjectItemCaseSensitive(args,"afterSeconds");
                auto* before=cJSON_GetObjectItemCaseSensitive(args,"beforeSeconds");
                auto* maximum=cJSON_GetObjectItemCaseSensitive(args,"maxCompressedBytes");
                if(!cJSON_IsNumber(after)||after->valueint!=30||!cJSON_IsNumber(before)||before->valueint!=300||
                   !cJSON_IsNumber(maximum)||maximum->valuedouble<131072) continue;
                { std::lock_guard<std::mutex> guard(mutex_); capturing_=true; }
                Record("diagnostics","USER_CAPTURE");
                job_generation=cfg.generation; job.user=true; job.event_id=id; job.report_id=id; job.module="diagnostics";
                job.occurred_ms=Now(); job.collect_until=job.occurred_ms+30000; job.deadline=job.occurred_ms+86400000;
                { std::lock_guard<std::mutex> guard(mutex_); job.sequence=sequence_; job.raw=ring_.Snapshot(job.occurred_ms); }
                ESP_LOGI("Diagnostics","User capture started report=%s",id.c_str()); break;
            }
            cJSON_Delete(json);
        }
        if(job.event_id.empty()) {
            std::lock_guard<std::mutex> guard(mutex_);
            if(!automatic_.event_id.empty()) { job=std::move(automatic_); automatic_={}; job_generation=cfg.generation; }
        }
        if(job.event_id.empty()) return;
        if(now<job.collect_until||now<job.due) continue;
        if(job.collect_until) {
            std::lock_guard<std::mutex> guard(mutex_);
            job.raw+=ring_.Snapshot(job.collect_until,job.occurred_ms+1); job.collect_until=0;
        }
        Freeze(job);
        int retry_after=0;
        int status=now>=job.deadline ? 410 : Upload(job,cfg,retry_after);
        ESP_LOGI("Diagnostics","Report=%s HTTP=%d attempt=%u received=%d",job.report_id.c_str(),status,job.attempts+1,status==200);
        if(status==200||TerminalStatus(status)||++job.attempts>=6) {
            if(job.user) { finished.push_back(job.event_id); if(finished.size()>16) finished.pop_front(); }
            job={}; return;
        }
        if(status==401) { refresh_at=0; std::lock_guard<std::mutex> guard(mutex_); config_.renew_at=Now(); }
        int delay=RetrySeconds(job.attempts-1)+esp_random()%6;
        if(status==429) {
            const auto utc=time(nullptr);
            delay=retry_after>0 ? retry_after : (job.report_id.empty() ? 3600-utc%3600 : 86400-utc%86400);
        }
        job.due=Now()+static_cast<uint64_t>(delay)*1000;
    }
}
}
