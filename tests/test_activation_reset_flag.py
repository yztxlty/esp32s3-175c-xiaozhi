"""原激活请求的0/1及还原回执关联，执行真实C++ JSON辅助函数。"""
from pathlib import Path
import subprocess,shutil
import pytest

ROOT=Path(__file__).parents[1]


def extract(source, signature):
    start=source.index(signature); brace=source.index('{',start);depth=1;i=brace+1
    while depth:
        depth+=(source[i]=='{')-(source[i]=='}');i+=1
    return source[start:i]


@pytest.mark.parametrize("reset_source", ["APP", "DEVICE"])
def test_real_activation_reset_json_and_receipt(tmp_path, reset_source):
    source=(ROOT/'main/protocols/ydp_bootstrap.cc').read_text()
    helpers=extract(source,'bool AddActivationReset(')+'\n'+extract(source,'bool AcknowledgeActivationReset(')
    json_root=Path('/Users/yuezhenting/esp/esp-idf/components/json/cJSON')
    code=r'''
#include <cassert>
#include <string>
#include <cJSON.h>
#define CONFIG_USE_YGSOUL_BLE_WIFI_PROVISIONING 1
class YgSoulBleProvisioning {public:
 static YgSoulBleProvisioning& GetInstance(){static YgSoulBleProvisioning s;return s;}
 std::string GetPairingSessionId(){return "af30f49d-d173-4d5d-a928-deea10035cf0";}
};
static bool pending=false, broken=false, ack_ok=true;
static int ack_calls=0;
class FactoryReset {public:
 static bool Pending(){return pending;}
 static cJSON* Report(){if(broken)return nullptr;return cJSON_Parse("{\"resetId\":\"original-reset\",\"bindingVersion\":\"original-generation\",\"source\":\"DEVICE\",\"stage\":\"COMPLETED\",\"cleanup\":{\"resources\":true,\"settings\":true}}");}
 static bool Acknowledge(const std::string&){++ack_calls;return ack_ok;}
};
''' + helpers + r'''
int main(){
 cJSON* request=cJSON_CreateObject();
 assert(AddActivationReset(request));
 assert(cJSON_GetObjectItem(request,"factoryReset")->valueint==0);
 assert(!cJSON_GetObjectItem(request,"reset"));cJSON_Delete(request);
 pending=true; request=cJSON_CreateObject();assert(AddActivationReset(request));
 assert(cJSON_GetObjectItem(request,"factoryReset")->valueint==1);
 assert(cJSON_IsString(cJSON_GetObjectItem(request,"pairingSessionId")));
 assert(std::string(cJSON_GetObjectItem(request,"pairingSessionId")->valuestring)=="af30f49d-d173-4d5d-a928-deea10035cf0");
 assert(std::string(cJSON_GetObjectItem(cJSON_GetObjectItem(request,"reset"),"bindingVersion")->valuestring)=="original-generation");cJSON_Delete(request);
 broken=true;request=cJSON_CreateObject();assert(!AddActivationReset(request));cJSON_Delete(request);broken=false;
 std::string status;
 auto* response=cJSON_Parse("{\"resetResult\":{\"resetId\":\"other\",\"syncStatus\":\"APPLIED\"}}");
 assert(!AcknowledgeActivationReset(response,"original-reset",status));assert(ack_calls==0);cJSON_Delete(response);
 response=cJSON_Parse("{\"resetResult\":{\"resetId\":\"original-reset\",\"syncStatus\":\"PENDING\"}}");
 assert(AcknowledgeActivationReset(response,"original-reset",status));assert(status=="PENDING"&&ack_calls==0);cJSON_Delete(response);
 for(auto value:{"APPLIED","SUPERSEDED"}){
  response=cJSON_CreateObject();auto* result=cJSON_AddObjectToObject(response,"resetResult");
  cJSON_AddStringToObject(result,"resetId","original-reset");cJSON_AddStringToObject(result,"syncStatus",value);
  assert(AcknowledgeActivationReset(response,"original-reset",status));cJSON_Delete(response);
 }
 assert(ack_calls==2);
 ack_ok=false;response=cJSON_Parse("{\"resetResult\":{\"resetId\":\"original-reset\",\"syncStatus\":\"APPLIED\"}}");
 assert(!AcknowledgeActivationReset(response,"original-reset",status));cJSON_Delete(response);
}
'''
    code = code.replace('DEVICE', reset_source)
    path=tmp_path/'activation.cc';path.write_text(code)
    obj=tmp_path/'json.o';exe=tmp_path/'activation'
    subprocess.run([shutil.which('clang'),' -c'.strip(),str(json_root/'cJSON.c'),'-o',str(obj)],check=True,capture_output=True)
    subprocess.run([shutil.which('clang++'),'-std=c++17','-I'+str(json_root),str(path),str(obj),'-o',str(exe)],check=True,capture_output=True)
    subprocess.run([str(exe)],check=True)


def test_pending_reset_reaches_original_activation_before_management():
    app=(ROOT/'main/application.cc').read_text()
    section=app.split('void Application::ActivationTask()',1)[1].split('void Application::CheckAssetsVersion()',1)[0]
    pending=section.split('while (FactoryReset::Pending())',1)[1]
    assert pending.index('bootstrap.Activate')<pending.index('FactoryReset::Cleanup')<pending.index('InitializeManagementClient')
    assert 'credentials.reset_status == "APPLIED"' in pending
    source=(ROOT/'main/protocols/ydp_bootstrap.cc').read_text()
    assert 'if (!reset && (strcmp(purpose, kPurposeActivate) == 0 || strcmp(purpose, kPurposeRefresh) == 0))' in source
    assert 'AddActivationReset(proof_request)' in source
    assert 'AcknowledgeActivationReset(response_json, activation_reset_id, credentials.reset_status)' in source
    assert 'cJSON_AddNumberToObject(reported, "factoryReset", 1)' in app
