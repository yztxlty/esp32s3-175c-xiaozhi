from pathlib import Path
import subprocess

ROOT = Path(__file__).parents[1]


def test_busy_audio_snapshot_is_read_only_and_reports_each_queue(tmp_path):
    source = (ROOT / 'main/audio/audio_service.cc').read_text()
    signature = 'std::array<size_t, 5> AudioService::GetQueueSizes()'
    start = source.index(signature)
    method = source[start:source.index('\n}', start) + 2]
    host = '''#include <array>
#include <deque>
#include <mutex>
#include <cassert>
class AudioService { public:
std::mutex audio_queue_mutex_;
std::deque<int> audio_encode_queue_,audio_decode_queue_,audio_playback_queue_,audio_testing_queue_,audio_send_queue_;
std::array<size_t,5> GetQueueSizes();
};
''' + method + '''
int main() {
 AudioService service;
 service.audio_encode_queue_={1,2}; service.audio_decode_queue_={1};
 service.audio_playback_queue_={1,2,3}; service.audio_testing_queue_={1,2,3,4};
 service.audio_send_queue_={1,2,3,4,5};
 const std::array<size_t,5> expected={2,1,3,4,5};
 assert(service.GetQueueSizes()==expected);
 assert(service.GetQueueSizes()==expected);
}
'''
    path = tmp_path / 'snapshot.cc'
    binary = tmp_path / 'snapshot'
    path.write_text(host)
    subprocess.run(['c++', '-std=c++17', str(path), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True, timeout=5)


def test_busy_receipt_distinguishes_all_pre_download_rejections():
    source = (ROOT / 'main/application.cc').read_text()
    active = source[source.index('if (animation_worker_active_.exchange(true))'):source.index('animation_worker_request_id_ = request;')]
    allocation = source[source.index('ESP_LOGE(TAG, "Animation worker allocation failed:'):source.index('void Application::ReportMusicResumeResult')]
    assert '"CONTENT_WORKER_ACTIVE"' in active and '"CONTENT_WORKER_ALLOCATION"' not in active
    assert '"CONTENT_WORKER_ALLOCATION"' in allocation
    assert active.count('auto reported =') == 1
    assert '"CONTENT_WORKER_ALLOCATION"' in source
    assert '"DEVICE_STATE"' in source and '"AUDIO_QUEUE"' in source
    assert 'cJSON_AddStringToObject(reported, "animationBusyReason", busy_reason)' in source
    assert 'audio_service_.GetQueueSizes()' in source
    assert 'cJSON_AddNumberToObject(reported, "animationDeviceState"' in source


def test_busy_reason_and_receipt_use_the_same_decision_state():
    source = (ROOT / 'main/application.cc').read_text()
    assert 'busy_reason = busy_device_state != kDeviceStateIdle ?' in source
    assert '"animationDeviceState", static_cast<int>(busy_device_state)' in source
