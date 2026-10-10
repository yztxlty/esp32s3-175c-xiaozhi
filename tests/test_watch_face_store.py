from pathlib import Path


ROOT = Path(__file__).parents[1]


def test_watch_face_store_is_single_jpeg_and_atomic():
    header = (ROOT / 'main/watch/watch_face_store.h').read_text()
    source = (ROOT / 'main/watch/watch_face_store.cc').read_text()
    assert 'bool Apply(const cJSON* params)' in header
    assert 'CurrentPath()' in header
    assert 'cJSON_GetArraySize(files) != 1' in source
    assert 'strcmp(format->valuestring, "jpg")' in source
    assert 'width->valueint != 360 && width->valueint != 466' in source
    assert 'height->valueint != width->valueint' in source
    assert 'std::rename' in source
    assert 'watch_face_a.jpg' in source and 'watch_face_b.jpg' in source


def test_watch_face_command_and_commercial_renderer_are_connected():
    app = (ROOT / 'main/application.cc').read_text()
    board = (ROOT / 'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc').read_text()
    cmake = (ROOT / 'main/CMakeLists.txt').read_text()
    assert 'applyWatchFace' in app
    assert 'WatchFaceStore::GetInstance().Apply' in app
    assert 'watchFaceResourceId' in app
    assert 'watch/watch_face_store.cc' in cmake
    assert 'LoadWatchFaceAsset' in board
    assert 'lv_line_create' in board
    assert 'WatchFaceStore::GetInstance().CurrentPath()' in board
    assert 'default_watch_face_start' in board
    assert 'DecodeWatchFaceAsset(default_watch_face_start' in board
    assert 'default_watch_face.jpg' in cmake


def test_watch_renderer_scales_platform_source_and_keeps_legacy_default():
    board = (ROOT / 'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc').read_text()
    decode = board[board.index('bool DecodeWatchFaceAsset('):board.index('bool LoadWatchFaceAsset(')]
    assert '(width != 360 && width != 466)' in decode
    assert 'height != width' in decode
    render = board[board.index('void RenderWatch()'):board.index('void RenderWatch()')+1300]
    assert 'lv_image_set_pivot(image, 0, 0)' in render
    assert 'lv_image_set_scale(image, 466 * 256 / watch_face_asset_->image_dsc()->header.w)' in render


def test_actual_watch_manifest_validation_accepts_platform_and_rejects_bad_dimensions(tmp_path):
    import subprocess
    source = (ROOT / 'main/watch/watch_face_store.cc').read_text()
    validation = source.split('bool WatchFaceStore::Apply(const cJSON* params) {', 1)[1].split('    Settings current(', 1)[0]
    json_root = Path('/Users/yuezhenting/esp/esp-idf/components/json/cJSON')
    host = '#include <cJSON.h>\n#include <cstring>\n#include <cassert>\nbool validate(const cJSON* params) {' + validation + 'return true;}\n'
    host += r'''int main(){
      auto p=cJSON_Parse(R"({"manifest":{"resourceId":"face","contentVersion":"v1","resourceType":"WATCH_FACE","files":[{"url":"https://fixture.invalid/face.jpg","sha256":"abc","sizeBytes":41152,"format":"jpg","width":360,"height":360}]}})");
      auto files=cJSON_GetObjectItem(cJSON_GetObjectItem(p,"manifest"),"files");
      auto f=cJSON_GetArrayItem(files,0);
      auto w=cJSON_GetObjectItem(f,"width"), h=cJSON_GetObjectItem(f,"height");
      assert(validate(p));
      cJSON_SetNumberValue(w,466);cJSON_SetNumberValue(h,466);assert(validate(p));
      cJSON_SetNumberValue(h,360);assert(!validate(p));
      cJSON_SetNumberValue(w,361);cJSON_SetNumberValue(h,361);assert(!validate(p));
      cJSON_Delete(p);
    }'''
    (tmp_path/'watch.cc').write_text(host)
    subprocess.run(['cc','-c',str(json_root/'cJSON.c'),'-o',str(tmp_path/'json.o')],check=True)
    subprocess.run(['c++','-std=c++17','-I',str(json_root),str(tmp_path/'watch.cc'),str(tmp_path/'json.o'),'-o',str(tmp_path/'watch')],check=True)
    subprocess.run([str(tmp_path/'watch')],check=True)
