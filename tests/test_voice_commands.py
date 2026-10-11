"""语音待命只经过统一执行入口，部分听写和否定句不操作设备。"""
from pathlib import Path
import subprocess
ROOT=Path(__file__).parents[1]

def test_stt_does_not_execute_dismiss_and_custom_supports_standby():
    s=(ROOT/'main/application.cc').read_text()
    stt=s[s.index('strcmp(type->valuestring, "stt")'):s.index('strcmp(type->valuestring, "opening")')]
    assert 'IsVoiceDismissCommand' not in stt
    assert 'strcmp(command->valuestring, "enterStandby")' in s

def test_shared_voice_standby_cancels_reply_and_retains_connection(tmp_path):
    s=(ROOT/'main/application.cc').read_text();start=s.index('bool Application::EnterVoiceStandby()');end=s.index('\nvoid Application::',start)
    method=s[start:end]
    assert 'CloseAudioChannel' not in method and 'PowerOff' not in method
    code='''#include <cassert>
struct Audio {int reset=0;void ResetDecoder(){++reset;}};
struct Application {bool busy=false,physical_reply_blocked_=false,voice_session_active_=true,awaiting_reply_=true;
 int physical_reply_generation_=0,state=1,aborts=0,fences=0;Audio audio_service_;
 bool IsPhysicalInputBlocked(){return busy;}void AbortSpeaking(int){++aborts;}
 void EnterStandby(){state=0;}void FencePhysicalReply(){++fences;}int GetDeviceState(){return state;}
 bool EnterVoiceStandby();};
constexpr int kAbortReasonNone=0,kDeviceStateIdle=0;
'''+method+'''
int main(){Application a;a.busy=true;assert(!a.EnterVoiceStandby());assert(a.aborts==0);
 a.busy=false;assert(a.EnterVoiceStandby());assert(!a.voice_session_active_ && !a.awaiting_reply_);
 assert(a.physical_reply_blocked_ && a.physical_reply_generation_==1 && a.aborts==1 && a.fences==1 && a.audio_service_.reset==1);}
'''
    p=tmp_path/'voice.cc';p.write_text(code);exe=tmp_path/'voice'
    subprocess.run(['c++','-std=c++17',str(p),'-o',str(exe)],check=True);subprocess.run([str(exe)],check=True)


def test_standby_accepts_real_binding_metadata_and_rejects_unrelated_parameters(tmp_path):
    source=(ROOT/'main/application.cc').read_text()
    start=source.index('        auto params',source.index('strcmp(command->valuestring, "enterStandby")'))
    end=source.index('    } else if (strcmp(command->valuestring, "setVolume")',start)
    body=source[start:end]
    cjson=ROOT.parent/'esp-idf/components/json/cJSON'
    code='''#include <cassert>
#include "cJSON.h"
bool EnterVoiceStandby(){return true;}
bool apply(const char *text){cJSON *payload=cJSON_Parse(text);bool succeeded=false;const char *error_code=nullptr;
'''+body+'''
 cJSON_Delete(payload);return succeeded && error_code==nullptr;}
int main(){assert(apply(R"({"params":{}})"));assert(apply(R"({"params":{"bindingVersion":"bound-v1"}})"));
 assert(!apply(R"({"params":{"bindingVersion":""}})"));assert(!apply(R"({"params":{"bindingVersion":1}})"));
 assert(!apply(R"({"params":{"value":1}})"));assert(!apply(R"({"params":null})"));}
'''
    p=tmp_path/'command.cc';p.write_text(code);obj=tmp_path/'json.o';exe=tmp_path/'command'
    subprocess.run(['cc','-c',str(cjson/'cJSON.c'),'-o',str(obj)],check=True)
    subprocess.run(['c++','-std=c++17','-I'+str(cjson),str(p),str(obj),'-o',str(exe)],check=True)
    subprocess.run([str(exe)],check=True)
