"""执行真实头像准备函数：缓冲只占外部内存，分配失败不破坏准备文件。"""
from pathlib import Path
import subprocess

ROOT = Path(__file__).parents[1]


def test_portrait_download_external_buffer_and_failure_cleanup(tmp_path):
    source = (ROOT / 'main/device_content/role_visual_store.cc').read_text()
    method = source.split('bool RoleVisualStore::Prepare(', 1)[1].split('bool RoleVisualStore::Commit(', 1)[0]
    host = r'''
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <cassert>
#include <fstream>
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGI(...) ((void)0)
#define MALLOC_CAP_SPIRAM 1
#define MALLOC_CAP_8BIT 2
constexpr size_t kMaxRoleImageBytes=2*1024*1024;
bool allocate=true;int allocations=0,live=0,commits=0;
void* heap_caps_malloc(size_t bytes,int caps){assert(bytes==4096&&caps==3);++allocations;if(!allocate)return nullptr;++live;return malloc(bytes);}
void heap_caps_free(void* p){if(p){--live;free(p);}}
struct mbedtls_sha256_context {};
void mbedtls_sha256_init(mbedtls_sha256_context*){}
void mbedtls_sha256_starts(mbedtls_sha256_context*,int){}
void mbedtls_sha256_update(mbedtls_sha256_context*,unsigned char*,int){}
void mbedtls_sha256_finish(mbedtls_sha256_context*,unsigned char* d){memset(d,0,32);}
void mbedtls_sha256_free(mbedtls_sha256_context*){}
std::string DigestHex(const unsigned char*){return std::string(64,'0');}
struct ContentStorage {enum class Health{Ready};static ContentStorage& GetInstance(){static ContentStorage c;return c;}Health GetHealth(){return Health::Ready;}bool TransferCancelled(){return false;}bool BeginTransferCommit(){++commits;return true;}};
struct Settings {Settings(const char*,bool){}std::string GetString(const char*,const char* fallback){return fallback;}void SetString(const char*,const std::string&){}void SetInt(const char*,int){}};
int status=200,closed=0;
struct Http {void SetTimeout(int){}bool Open(const char*,const std::string&){return true;}int GetStatusCode(){return status;}size_t GetBodyLength(){return 4;}int Read(char* p,size_t n){assert(n==4);memcpy(p,"\xff\xd8\xff\xd9",4);return 4;}void Close(){++closed;}};
struct Network {std::unique_ptr<Http> CreateHttp(int){return std::make_unique<Http>();}};
struct Board {static Board& GetInstance(){static Board b;return b;}Network* GetNetwork(){static Network n;return &n;}};
std::string path;
class RoleVisualStore {public:std::string SlotPath(const std::string&,const std::string&)const{return path;}bool Prepare(const std::string&,int,const std::string&,const std::string&,size_t,const std::string&);};
''' + 'bool RoleVisualStore::Prepare(' + method + r'''
int main(int argc,char** argv){
 assert(argc==2);path=argv[1];RoleVisualStore store;
 {std::ofstream f(path);f<<"original";}
 status=403;assert(!store.Prepare("id",1,"https://asset",std::string(64,'0'),4,"jpg"));assert(allocations==0&&closed==1);
 status=200;allocate=false;assert(!store.Prepare("id",1,"https://asset",std::string(64,'0'),4,"jpg"));assert(allocations==1&&live==0&&commits==0);
 {std::ifstream f(path);std::string content;f>>content;assert(content=="original");}
 allocate=true;assert(store.Prepare("id",1,"https://asset",std::string(64,'0'),4,"jpg"));assert(allocations==2&&live==0&&commits==1&&closed==3);
}
'''
    (tmp_path / 'download.cc').write_text(host)
    subprocess.run(['c++', '-std=c++17', str(tmp_path / 'download.cc'), '-o', str(tmp_path / 'download')], check=True)
    subprocess.run([str(tmp_path / 'download'), str(tmp_path / 'portrait.jpg')], check=True, timeout=5)
