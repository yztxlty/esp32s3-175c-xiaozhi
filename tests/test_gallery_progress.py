"""宿主编译真实图库模块，受控HTTP验证真实进度、失败和本地复用。"""
from pathlib import Path
import subprocess
import time
import os
import unittest

ROOT = Path(__file__).resolve().parents[1]
CJSON = Path(os.environ.get('IDF_PATH', str(ROOT.parent / 'esp-idf'))) / 'components/json/cJSON'

class GalleryProgressTest(unittest.TestCase):
    def test_host_apply_progress(self):
        out = ROOT / '.cache' / ('gallery-progress-' + str(time.time_ns()))
        (out / 'storage').mkdir(parents=True)
        (out / 'mbedtls').mkdir()
        (out / 'esp_log.h').write_text('#define ESP_LOGE(...) ((void)0)\n#define ESP_LOGI(...) ((void)0)\n')
        (out / 'esp_timer.h').write_text('extern long long timer_step; inline long long esp_timer_get_time(){static long long t=0;return t+=timer_step;}\n')
        (out / 'mbedtls/sha256.h').write_text(r'''
#pragma once
#include <cstddef>
#include <cstring>
struct mbedtls_sha256_context {unsigned n=0;};
inline void mbedtls_sha256_init(mbedtls_sha256_context*c){c->n=0;}
inline void mbedtls_sha256_starts(mbedtls_sha256_context*c,int){c->n=0;}
inline void mbedtls_sha256_update(mbedtls_sha256_context*c,const unsigned char*b,size_t n){for(size_t i=0;i<n;i++)c->n+=b[i];}
inline void mbedtls_sha256_finish(mbedtls_sha256_context*c,unsigned char*d){memset(d,c->n%256,32);}
inline void mbedtls_sha256_free(mbedtls_sha256_context*){}
inline void mbedtls_sha256(const unsigned char*b,size_t n,unsigned char*d,int){mbedtls_sha256_context c;mbedtls_sha256_update(&c,b,n);mbedtls_sha256_finish(&c,d);}
''')
        (out / 'board.h').write_text(r'''
#pragma once
#include <memory>
#include <string>
#include <algorithm>
#include <cstring>
extern int http_reads,http_mode;
class Http {size_t pos=0;public:void SetTimeout(int){} bool Open(const char*,const std::string&){return true;} int GetStatusCode(){return 200;} size_t GetBodyLength(){return 8;}
int Read(char*b,size_t n){http_reads++;if(http_mode==1 && pos>=4)return -1;const unsigned char data[]={255,216,255,1,2,3,4,5};n=std::min(n,std::min<size_t>(4,8-pos));memcpy(b,data+pos,n);pos+=n;return (int)n;} void Close(){}};
class Network {public:std::unique_ptr<Http>CreateHttp(int){return std::make_unique<Http>();}};
class Board {Network n;public:static Board&GetInstance(){static Board b;return b;} Network*GetNetwork(){return &n;}};
''')
        (out / 'storage/content_storage.h').write_text(r'''
#pragma once
#include <string>
extern std::string fixture_dir;
extern bool commit_ok;
class ContentStorage {public:enum class Category{Gallery};static ContentStorage&GetInstance(){static ContentStorage c;return c;}
std::string GetPath(Category,const std::string&f){return fixture_dir+"/"+f;} bool TransferCancelled(){return false;} bool CanReserve(Category,size_t){return true;} bool BeginTransferCommit(){return commit_ok;} bool TransferActive(){return false;}};
''')
        (out / 'test.cc').write_text(r'''
#include "gallery_store.h"
#include <cJSON.h>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <filesystem>
#include <cstdlib>
#include <ctime>
int http_reads=0,http_mode=0;long long timer_step=1200000;bool commit_ok=true;std::string fixture_dir;
extern "C" int remove(const char*path){static unsigned seq=0;if(!std::filesystem::exists(path))return -1;std::string target=std::string(getenv("HOME"))+"/.Trash/gallery-progress-"+std::filesystem::path(fixture_dir).filename().string()+"-"+std::to_string(++seq);return std::rename(path,target.c_str());}
cJSON* Params(const char*id,const char*sha){cJSON*p=cJSON_CreateObject(),*m=cJSON_AddObjectToObject(p,"manifest");cJSON_AddStringToObject(m,"resourceId","r1");cJSON_AddStringToObject(m,"contentVersion","v1");cJSON_AddStringToObject(m,"resourceType","IMAGE_SET");auto*f=cJSON_AddArrayToObject(m,"files");auto*x=cJSON_CreateObject();cJSON_AddStringToObject(x,"itemId",id);cJSON_AddStringToObject(x,"url","https://example.test/file");cJSON_AddStringToObject(x,"sha256",sha);cJSON_AddNumberToObject(x,"sizeBytes",8);cJSON_AddStringToObject(x,"format","jpg");cJSON_AddItemToArray(f,x);return p;}
int main(int argc,char**argv){assert(argc==2);fixture_dir=argv[1];auto&g=GalleryStore::GetInstance();std::vector<GalleryStore::Progress> events;
 auto callback=[&](const GalleryStore::Progress&p){events.push_back(p);};
 const char*hash="e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5e5";
 auto*p=Params("one",hash);assert(g.Apply(p,callback));assert(events.front().stage=="DOWNLOADING" && events.front().current_file_index==0 && events.front().downloaded_bytes==0);
 bool partial=false,verify=false,apply=false;size_t seq=0;
 for(auto&e:events){assert(e.seq==++seq && e.total_bytes==8 && e.total_files==1);if(e.downloaded_bytes==4)partial=true;if(e.stage=="VERIFYING"){verify=true;assert(e.verified_files==1);}if(e.stage=="APPLYING"){apply=true;assert(e.downloaded_bytes==8 && e.verified_files==1);}}
 assert(partial&&verify&&apply);events.clear();http_reads=0;assert(g.Apply(p,callback));assert(http_reads==0 && events.back().downloaded_bytes==8 && events.back().verified_files==1);cJSON_Delete(p);
 // 同尺寸本地损坏必须实际校验并重新下载。
 auto item=g.ItemAt(0);{std::ofstream file(item.path,std::ios::binary);file<<"xxxxxxxx";}events.clear();assert(g.Apply((p=Params("one",hash)),callback));assert(http_reads>0);cJSON_Delete(p);
 // 第二个任务总数不应包括已安装的第一个文件。
 events.clear();http_mode=1;p=Params("two",hash);assert(!g.Apply(p,callback));assert(events.back().downloaded_bytes==4 && events.back().total_bytes==8 && events.back().verified_files==0);for(auto&e:events)assert(e.stage!="APPLYING");assert(g.Count()==1);cJSON_Delete(p);
 http_mode=0;events.clear();p=Params("two","0000000000000000000000000000000000000000000000000000000000000000");assert(!g.Apply(p,callback));for(auto&e:events)assert(e.stage!="APPLYING" && e.verified_files==0);cJSON_Delete(p);
 // 同ID、同大小但不同预期SHA不可复用，也不可破坏已安装文件。
 events.clear();http_reads=0;p=Params("one","0000000000000000000000000000000000000000000000000000000000000000");assert(!g.Apply(p,callback));assert(http_reads>0 && g.Count()==1);cJSON_Delete(p);
 // 两文件计数与阶段仅属于本批，校验期间不倒退。
 p=Params("three",hash);auto*files=cJSON_GetObjectItem(cJSON_GetObjectItem(p,"manifest"),"files");auto*four=cJSON_Duplicate(cJSON_GetArrayItem(files,0),true);cJSON_ReplaceItemInObject(four,"itemId",cJSON_CreateString("four"));cJSON_AddItemToArray(files,four);events.clear();assert(g.Apply(p,callback));
 bool saw_first_verified=false;int stage=0;
 for(auto&e:events){assert(e.total_files==2 && e.total_bytes==16);if(e.current_file_index==1 && e.verified_files==1){saw_first_verified=true;assert(e.stage=="DOWNLOADING");}int current=e.stage=="DOWNLOADING"?0:e.stage=="VERIFYING"?1:2;assert(current>=stage);stage=current;if(current)assert(e.downloaded_files==2 && e.verified_files==2);}
 assert(saw_first_verified && events.back().stage=="APPLYING" && g.Count()==3);cJSON_Delete(p);
 // 快速块不得逐块上报，但末块必须100；提交拒绝不能发应用阶段。
 events.clear();timer_step=1;p=Params("five",hash);assert(g.Apply(p,callback));for(auto&e:events)assert(e.downloaded_bytes!=4);assert(events.back().downloaded_bytes==8);cJSON_Delete(p);
 commit_ok=false;events.clear();p=Params("six",hash);assert(!g.Apply(p,callback));for(auto&e:events)assert(e.stage!="APPLYING");assert(g.Count()==4);cJSON_Delete(p);
 return 0;}
''')
        obj = out / 'cjson.o'
        subprocess.run(['cc','-c',str(CJSON/'cJSON.c'),'-I',str(CJSON),'-o',str(obj)],check=True)
        binary = out / 'test'
        subprocess.run(['c++','-std=c++17','-Wall','-Wextra','-I',str(out),'-I',str(CJSON),'-I',str(ROOT/'main/device_content'),str(ROOT/'main/device_content/gallery_store.cc'),str(out/'test.cc'),str(obj),'-o',str(binary)],check=True)
        subprocess.run([str(binary),str(out)],check=True)

if __name__=='__main__':unittest.main()
