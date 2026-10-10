"""运行真实 TLS Connect，保护接收线程的内存来源与失败清理。"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_175c_network_buffers_preserve_internal_memory_for_audio_and_flash():
    config = (ROOT / 'sdkconfig.175c').read_text()
    assert 'CONFIG_SPIRAM_TRY_ALLOCATE_WIFI_LWIP=y' in config
    assert 'CONFIG_ESP_WIFI_STATIC_TX_BUFFER_NUM=4' in config


def test_tls_receiver_uses_external_stack_and_cleans_failed_creation(tmp_path):
    source = (ROOT / 'components/78__esp-ml307/src/esp/esp_ssl.cc').read_text()
    connect = source[source.index('bool EspSsl::Connect('):source.index('void EspSsl::Disconnect()')]
    program = r'''
#include <cassert>
#include <string>
#include <vector>
#include <cstddef>
using esp_err_t = int;
using esp_tls_error_handle_t = int;
struct esp_tls_t {};
struct esp_tls_cfg_t { void* crt_bundle_attach; int timeout_ms; const char* common_name; };
void* esp_crt_bundle_attach = nullptr;
constexpr int ESP_OK=0, ESP_ERR_NO_MEM=0x101, pdPASS=1;
constexpr int MALLOC_CAP_SPIRAM=4, MALLOC_CAP_8BIT=8, MALLOC_CAP_INTERNAL=16;
constexpr int ESP_SSL_EVENT_RECEIVE_TASK_EXIT=1;
int caps=0, destroyed=0; bool allocation_ok=true, fail_direct=false;
std::vector<std::string> connected_hosts, common_names;
esp_tls_t tls;
esp_tls_t* esp_tls_init(){return &tls;}
int esp_tls_conn_new_sync(const char* host,size_t length,int,esp_tls_cfg_t* cfg,esp_tls_t*){
 connected_hosts.emplace_back(host,length);
 common_names.emplace_back(cfg->common_name ? cfg->common_name : "");
 return fail_direct && connected_hosts.back()=="203.0.113.10" ? 0 : 1;
}
int esp_tls_get_error_handle(esp_tls_t*,int*){return -1;}
int esp_tls_get_and_clear_last_error(int,int*,int*){return 0;}
void esp_tls_conn_destroy(esp_tls_t*){++destroyed;}
void xEventGroupClearBits(int,int){}
void xEventGroupSetBits(int,int){}
void vTaskDelete(void*){}
void vTaskDeleteWithCaps(void*){}
int xTaskCreate(void(*)(void*),const char*,int,void*,int,int*){caps=0;return allocation_ok?pdPASS:0;}
int xTaskCreateWithCaps(void(*)(void*),const char*,int,void*,int,int*,int c){caps=c;return allocation_ok?pdPASS:0;}
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGW(...) ((void)0)
#define CONFIG_YGSOUL_TLS_DIRECT_HOST "fixture.invalid"
#define CONFIG_YGSOUL_TLS_DIRECT_IP "203.0.113.10"
class EspSsl { public:
 esp_tls_t* tls_client_=nullptr; int event_group_=1, receive_task_handle_=0, last_error_=0;
 bool connected_=false, external_stack_=false;
 bool Connect(const std::string&,int); void ReceiveTask(){}
};
'''
    program += connect + r'''
int main(){
 EspSsl voice; assert(voice.Connect("fixture.invalid",443));
 assert(connected_hosts==std::vector<std::string>{"203.0.113.10"});
 assert(common_names==std::vector<std::string>{"fixture.invalid"});
 assert(caps == (MALLOC_CAP_INTERNAL|MALLOC_CAP_8BIT));
 connected_hosts.clear(); common_names.clear(); fail_direct=true;
 EspSsl fallback; assert(fallback.Connect("fixture.invalid",443));
 assert((connected_hosts==std::vector<std::string>{"203.0.113.10","fixture.invalid"}));
 assert((common_names==std::vector<std::string>{"fixture.invalid",""}));
 fail_direct=false;
 EspSsl ok; ok.external_stack_=true; assert(ok.Connect("fixture.invalid",443));
 assert(caps == (MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT));
 allocation_ok=false; destroyed=0; EspSsl fail;
 assert(!fail.Connect("fixture.invalid",443));
 assert(!fail.connected_ && fail.tls_client_==nullptr);
 assert(fail.last_error_==ESP_ERR_NO_MEM && destroyed==1);
}
'''
    path = tmp_path / 'tls.cc'
    path.write_text(program)
    binary = tmp_path / 'tls'
    subprocess.run(['c++', '-std=c++17', str(path), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
    assert 'vTaskDeleteWithCaps(NULL);' in connect
    network = (ROOT / 'components/78__esp-ml307/src/esp/esp_network.cc').read_text()
    create_ssl = network[network.index('std::unique_ptr<Tcp> EspNetwork::CreateSsl('):network.index('std::unique_ptr<Udp>')]
    selection = """
#include <memory>
#include <cassert>
struct Tcp { virtual ~Tcp()=default; bool external=false; };
struct EspSsl : Tcp { explicit EspSsl(bool flag){external=flag;} };
struct EspNetwork { std::unique_ptr<Tcp> CreateSsl(int); };
""" + create_ssl + """
int main(){
 EspNetwork network;
 for(int id : {2,3,4}) assert(network.CreateSsl(id)->external);
 for(int id : {0,1,5}) assert(!network.CreateSsl(id)->external);
}
"""
    selector = tmp_path/'selection.cc'
    selector.write_text(selection)
    subprocess.run(['c++','-std=c++17',str(selector),'-o',str(tmp_path/'selection')],check=True)
    subprocess.run([str(tmp_path/'selection')],check=True)


def test_tls_connect_timeout_fails_fast_enough_for_pairing_retry():
    source = (ROOT / 'components/78__esp-ml307/src/esp/esp_ssl.cc').read_text(encoding='utf-8')
    connect = source[source.index('bool EspSsl::Connect('):source.index('void EspSsl::Disconnect()')]

    assert 'cfg.timeout_ms = 8000;' in connect


def test_175c_test_api_bypasses_fake_ip_dns():
    sdkconfig = (ROOT / 'sdkconfig.175c').read_text(encoding='utf-8')

    assert 'CONFIG_YGSOUL_TLS_DIRECT_HOST="yomitest.gwcz.online"' in sdkconfig
    assert 'CONFIG_YGSOUL_TLS_DIRECT_IP="118.145.230.85"' in sdkconfig


def test_tls_disconnect_wakes_blocked_receiver_before_close():
    source = (ROOT / 'components/78__esp-ml307/src/esp/esp_ssl.cc').read_text(encoding='utf-8')
    disconnect = source[source.index('void EspSsl::Disconnect()'):source.index('int EspSsl::Send(')]

    assert disconnect.index('shutdown(sockfd, SHUT_RDWR);') < disconnect.index('close(sockfd);')


def test_175c_codec_stack_keeps_size_and_uses_psram_without_changing_other_boards(tmp_path):
    source = (ROOT/'main/audio/audio_service.cc').read_text()
    block = source.split('/* Start the opus codec task */',1)[1].split('\n}',1)[0]
    program = r'''
#include <cassert>
#include <cstddef>
constexpr int MALLOC_CAP_SPIRAM=1, MALLOC_CAP_8BIT=2;
int allocated=0, bytes=0, deleted=0, calls=0;
void (*entry)(void*)=nullptr; void* argument=nullptr;
int xTaskCreate(void(*fn)(void*),const char*,int size,void* arg,int,void*){entry=fn;argument=arg;bytes=size;allocated=0;return 1;}
int xTaskCreateWithCaps(void(*fn)(void*),const char*,int size,void* arg,int,void*,int caps){entry=fn;argument=arg;bytes=size;allocated=caps;return 1;}
void vTaskDelete(void*){deleted=1;}
void vTaskDeleteWithCaps(void*){deleted=2;}
struct AudioService{int opus_codec_task_handle_=0;void OpusCodecTask(){++calls;}void Start();};
void AudioService::Start(){
''' + block + r'''
}
int main(){AudioService audio;audio.Start();assert(bytes==24576);entry(argument);assert(calls==1);
#if CONFIG_BOARD_TYPE_WAVESHARE_ESP32_S3_TOUCH_AMOLED_1_75C
assert(allocated==(MALLOC_CAP_SPIRAM|MALLOC_CAP_8BIT)&&deleted==2);
#else
assert(allocated==0&&deleted==1);
#endif
}
'''
    path=tmp_path/'codec.cc';path.write_text(program)
    for board in [0,1]:
        binary=tmp_path/f'codec-{board}'
        subprocess.run(['c++','-std=c++17',f'-DCONFIG_BOARD_TYPE_WAVESHARE_ESP32_S3_TOUCH_AMOLED_1_75C={board}',str(path),'-o',str(binary)],check=True)
        subprocess.run([str(binary)],check=True)
