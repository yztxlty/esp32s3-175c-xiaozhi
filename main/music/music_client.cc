#include "music_client.h"

#include "application.h"
#include "board.h"
#include "music_frame.h"
#include "settings.h"
#include "system_info.h"

#include <cJSON.h>
#include <esp_log.h>
#include <esp_heap_caps.h>

#include <algorithm>

#define TAG "MusicClient"

namespace {
std::string MusicUrl(std::string url) {
    if (url.rfind("https://", 0) == 0) url.replace(0, 8, "wss://");
    else if (url.rfind("http://", 0) == 0) url.replace(0, 7, "ws://");
    const auto position = url.find("/ydp/v1/device/ws");
    if (position != std::string::npos) url.replace(position, std::string("/ydp/v1/device/ws").size(), "/ydp/v1/music/ws");
    return url;
}
}  // namespace

MusicClient::MusicClient() {
    ReloadCredentials();
    player_.OnState([this](uint32_t epoch, const char* state) { ReportPlaybackState(state, epoch); });
}

MusicClient::~MusicClient() { Stop(); }

void MusicClient::Start() {
    std::lock_guard<std::mutex> task_lock(task_mutex_);
    if (task_ != nullptr) {
        if (ui_state_ == MusicUiState::kDisconnected || ui_state_ == MusicUiState::kFailed)
            SetUiState(MusicUiState::kConnecting);
        running_ = true;
        xTaskNotifyGive(task_);
        return;
    }
    running_ = true;
    SetUiState(MusicUiState::kConnecting);
    if (xTaskCreateWithCaps(Run, "music_ws", 8192, this, 2, &task_,
                            MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) != pdPASS) {
        task_ = nullptr;
        running_ = false;
        SetUiState(MusicUiState::kFailed);
        ESP_LOGE(TAG, "Unable to allocate independent music network worker");
    }
}

void MusicClient::Stop() {
    running_ = false;
    stop_pending_ = true;
    ReportPlaybackState("STOPPED", stream_epoch_.load());
    SetUiState(MusicUiState::kDisconnected);
    running_ = false;
    {
        std::lock_guard<std::mutex> task_lock(task_mutex_);
        if (task_ != nullptr) xTaskNotifyGive(task_);
    }
    player_.Release();
    std::unique_ptr<WebSocket> websocket;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        connected_ = false;
        websocket = std::move(websocket_);
    }
    websocket.reset();
}

bool MusicClient::Send(const std::string& text) {
    std::lock_guard<std::mutex> lock(mutex_);
    return connected_ && websocket_ && websocket_->Send(text);
}

void MusicClient::ReloadCredentials() {
    Settings settings("management", false);
    url_ = MusicUrl(settings.GetString("url"));
    token_ = settings.GetString("token");
}

bool MusicClient::Select(size_t index) {
    std::string id;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (index >= tracks_.size()) return false;
        selected_index_ = index;
        id = tracks_[index].id;
    }
    return Send("{\"type\":\"music.playlist.select\",\"trackId\":\"" + id + "\"}");
}

bool MusicClient::PlaySelected() {
    std::string id;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (tracks_.empty()) return false;
        id = tracks_[selected_index_].id;
    }
    if (!player_.Prepare()) { SetUiState(MusicUiState::kFailed); return false; }
    SetUiState(MusicUiState::kBuffering);
    const bool sent = Send("{\"type\":\"music.playback.request\",\"trackId\":\"" + id + "\"}");
    if (!sent) { player_.Release(); SetUiState(MusicUiState::kFailed); }
    return sent;
}

const char* MusicClient::ResumeLast(const std::string& request_id) {
    const auto state = ui_state_.load();
    bool playlist_ready = false;
    bool empty = false;
    bool sent = false;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        if (resume_request_id_ != request_id) {
            resume_request_id_ = request_id;
            resume_sent_ = false;
            resume_epoch_ = (state == MusicUiState::kPlaying || state == MusicUiState::kPaused)
                ? stream_epoch_.load() : 0;
        }
        playlist_ready = playlist_received_;
        empty = tracks_.empty();
        sent = resume_sent_;
    }
    if (state == MusicUiState::kPlaying && resume_epoch_ != 0 && resume_epoch_ == stream_epoch_) return "";
    if (state == MusicUiState::kFailed) return "music_playback_failed";
    if (state == MusicUiState::kDisconnected) return "music_disconnected";
    if (sent || state == MusicUiState::kConnecting || state == MusicUiState::kBuffering) return nullptr;
    if (state != MusicUiState::kPaused && !playlist_ready) return nullptr;
    if (state != MusicUiState::kPaused && empty) return "music_playlist_empty";
    auto message = cJSON_CreateObject();
    cJSON_AddStringToObject(message, "type", state == MusicUiState::kPaused
        ? "music.playback.resume" : "music.playback.request");
    cJSON_AddStringToObject(message, "requestId", request_id.c_str());
    if (state != MusicUiState::kPaused) cJSON_AddBoolToObject(message, "resume", true);
    auto text = cJSON_PrintUnformatted(message);
    {
        std::lock_guard<std::mutex> lock(mutex_);
        resume_sent_ = true;
    }
    if (state != MusicUiState::kPaused) SetUiState(MusicUiState::kBuffering);
    const bool accepted = text && Send(text);
    if (text) cJSON_free(text);
    cJSON_Delete(message);
    if (!accepted) return "music_disconnected";
    // 发送成功不等于播放成功，须等待PCM输出后的PLAYING。
    return nullptr;
}

void MusicClient::CancelResume() {
    std::lock_guard<std::mutex> lock(mutex_);
    resume_request_id_.clear();
    resume_sent_ = false;
    resume_epoch_ = 0;
}

bool MusicClient::TogglePlayback() {
    const auto state = ui_state_.load();
    if (state == MusicUiState::kPlaying || state == MusicUiState::kBuffering)
        return Send("{\"type\":\"music.playback.pause\"}");
    if (state == MusicUiState::kPaused) return Send("{\"type\":\"music.playback.resume\"}");
    return PlaySelected();
}

bool MusicClient::Seek(uint32_t position_ms) {
    const auto state = ui_state_.load();
    if (state != MusicUiState::kPlaying && state != MusicUiState::kPaused &&
        state != MusicUiState::kBuffering) return false;
    seek_position_ms_ = position_ms;
    const auto previous = stream_epoch_.exchange(0);
    const auto base = previous ? previous : seek_pending_.load();
    seek_pending_ = 0x80000000u | ((base & 0x7fffffffu) + 1);
    player_.Stop();
    SetUiState(MusicUiState::kBuffering);
    const bool sent = Send("{\"type\":\"music.playback.seek\",\"positionMs\":" +
                           std::to_string(position_ms) + "}");
    if (!sent) SetUiState(MusicUiState::kFailed);
    return sent;
}

bool MusicClient::RequestStop(const char* reason) {
    stop_pending_.fetch_add(1);
    seek_pending_ = 0;
    player_.Release();
    const bool sent = Send(std::string("{\"type\":\"music.playback.stop\",\"reason\":\"") + reason + "\"}");
    if (!sent) {
        auto pending = stop_pending_.load();
        while (pending && !stop_pending_.compare_exchange_weak(pending, pending - 1)) {}
    }
    return sent;
}

bool MusicClient::HandleStopAcknowledgement(uint32_t stopped_epoch) {
    auto pending = stop_pending_.load();
    if (!pending) return false;
    while (pending && !stop_pending_.compare_exchange_weak(pending, pending - 1)) {}
    if (!pending) return false;
    const auto current = stream_epoch_.load();
    if (current == 0 || (stopped_epoch && stopped_epoch == current)) {
        player_.Release();
        stream_epoch_ = 0;
        expected_sequence_ = 0;
        SetUiState(MusicUiState::kReady);
    } else if (pending == 1) {
        // App 并发发起的新流可能先于旧流停止确认到达，按代次保留，不能误丢。
        SetUiState(requested_paused_ ? MusicUiState::kPaused : MusicUiState::kBuffering);
        if (!requested_paused_) player_.Resume();
    }
    return true;
}

bool MusicClient::StopPlayback() {
    ReportPlaybackState("STOPPED", stream_epoch_.load());
    const bool sent = RequestStop("user");
    if (sent) SetUiState(MusicUiState::kReady);
    return sent;
}

void MusicClient::SetUiState(MusicUiState state) {
    if (state != MusicUiState::kBuffering) seek_pending_ = 0;
    if (ui_state_.exchange(state) != state && on_changed_) on_changed_();
}

void MusicClient::SetBusy(bool busy) {
    const bool known = availability_known_.exchange(true);
    const bool previous = busy_.exchange(busy);
    if (known && previous == busy) return;
    if (busy) {
        const auto active_epoch = stream_epoch_.load();
        if (active_epoch != 0) ReportPlaybackState("STOPPED", active_epoch);
        player_.Stop();
        if (active_epoch != 0) RequestStop("voice_busy");
    }
    Send(std::string("{\"type\":\"music.availability\",\"busy\":") + (busy ? "true}" : "false}"));
}

size_t MusicClient::GetSelectedIndex() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return selected_index_;
}

std::vector<MusicTrackInfo> MusicClient::GetTracks() const {
    std::lock_guard<std::mutex> lock(mutex_);
    return tracks_;
}

void MusicClient::HandleText(const char* data, size_t size) {
    cJSON* root = cJSON_ParseWithLength(data, size);
    auto* type = root ? cJSON_GetObjectItem(root, "type") : nullptr;
    if (!cJSON_IsString(type)) { cJSON_Delete(root); return; }
    if (strcmp(type->valuestring, "music.playback.stopped") == 0) {
        auto* stopped_epoch = cJSON_GetObjectItem(root, "streamEpoch");
        if (HandleStopAcknowledgement(cJSON_IsNumber(stopped_epoch)
                ? static_cast<uint32_t>(stopped_epoch->valuedouble) : 0)) {
            cJSON_Delete(root);
            return;
        }
    }
    const bool stream_control = strcmp(type->valuestring, "music.playback.stopped") == 0 ||
        strcmp(type->valuestring, "music.playback.paused") == 0 ||
        strcmp(type->valuestring, "music.playback.resumed") == 0 || strcmp(type->valuestring, "music.error") == 0;
    if (stream_control) {
        auto* message_epoch = cJSON_GetObjectItem(root, "streamEpoch");
        auto* playback = cJSON_GetObjectItem(root, "playbackId");
        std::lock_guard<std::mutex> lock(mutex_);
        const auto current = stream_epoch_.load();
        const bool seek_error = strcmp(type->valuestring, "music.error") == 0 &&
            seek_pending_ != 0 && stop_pending_ == 0 && cJSON_IsNumber(message_epoch) &&
            message_epoch->valuedouble == seek_pending_.load() &&
            cJSON_IsString(playback) && playback_id_ == playback->valuestring;
        if ((!seek_error && cJSON_IsNumber(message_epoch) && message_epoch->valuedouble != current) ||
            (!cJSON_IsNumber(message_epoch) && (current & 0x80000000u)) ||
            (cJSON_IsString(playback) && playback_id_ != playback->valuestring)) {
            cJSON_Delete(root);
            return;
        }
    }
    if (strcmp(type->valuestring, "music.hello") == 0 || strcmp(type->valuestring, "music.playlist.replace") == 0) {
        auto* revision = cJSON_GetObjectItem(root, "revision");
        auto* items = cJSON_GetObjectItem(root, "items");
        std::vector<MusicTrackInfo> parsed;
        if (cJSON_IsArray(items)) {
            cJSON* item = nullptr;
            cJSON_ArrayForEach(item, items) {
                auto* id = cJSON_GetObjectItem(item, "trackId");
                auto* title = cJSON_GetObjectItem(item, "title");
                auto* artist = cJSON_GetObjectItem(item, "artist");
                if (cJSON_IsString(id) && cJSON_IsString(title)) {
                    auto* cover = cJSON_GetObjectItem(item, "coverUrl");
                    auto* duration = cJSON_GetObjectItem(item, "durationMs");
                    parsed.push_back({id->valuestring, title->valuestring,
                        cJSON_IsString(artist) ? artist->valuestring : "",
                        cJSON_IsString(cover) ? cover->valuestring : "",
                        cJSON_IsNumber(duration) ? static_cast<uint32_t>(duration->valuedouble) : 0});
                }
            }
        }
        {
            std::lock_guard<std::mutex> lock(mutex_);
            tracks_ = std::move(parsed);
            if (selected_index_ >= tracks_.size()) selected_index_ = 0;
            ESP_LOGI(TAG, "Playlist received: revision=%d, tracks=%u",
                     cJSON_IsNumber(revision) ? revision->valueint : 0,
                     static_cast<unsigned>(tracks_.size()));
        }
        if (on_playlist_) on_playlist_();
        if (stream_epoch_ == 0) SetUiState(MusicUiState::kReady);
        { std::lock_guard<std::mutex> lock(mutex_); playlist_received_ = true; }
        if (cJSON_IsNumber(revision)) {
            Send("{\"type\":\"music.playlist.applied\",\"revision\":" + std::to_string(revision->valueint) + "}");
        }
    } else if (strcmp(type->valuestring, "music.playback.started") == 0) {
        if (!running_) { cJSON_Delete(root); return; }
        auto* request = cJSON_GetObjectItem(root, "requestId");
        if (cJSON_IsString(request)) {
            std::lock_guard<std::mutex> lock(mutex_);
            auto* active_playback = cJSON_GetObjectItem(root, "playbackId");
            const bool continuing = (stream_epoch_ != 0 || seek_pending_ != 0) && stop_pending_ == 0 &&
                cJSON_IsString(active_playback) && playback_id_ == active_playback->valuestring;
            if (resume_request_id_ != request->valuestring && !continuing) { cJSON_Delete(root); return; }
        }
        auto* epoch = cJSON_GetObjectItem(root, "streamEpoch");
        auto* duration = cJSON_GetObjectItem(root, "frameDurationMs");
        auto* playback = cJSON_GetObjectItem(root, "playbackId");
        auto* position = cJSON_GetObjectItem(root, "positionMs");
        auto* discard = cJSON_GetObjectItem(root, "seekDiscardMs");
        auto* start_paused = cJSON_GetObjectItem(root, "startPaused");
        if (cJSON_IsNumber(epoch)) {
            uint32_t pending_for_started = 0;
            {
                std::lock_guard<std::mutex> lock(mutex_);
                if (seek_pending_ != 0 && cJSON_IsString(playback) && playback_id_ == playback->valuestring &&
                    epoch->valuedouble != seek_pending_.load()) { cJSON_Delete(root); return; }
                pending_for_started = seek_pending_.load();
                if (cJSON_IsString(playback)) playback_id_ = playback->valuestring;
                stream_epoch_ = static_cast<uint32_t>(epoch->valuedouble);
                if (cJSON_IsString(request)) resume_epoch_ = stream_epoch_.load();
                auto* track = cJSON_GetObjectItem(root, "trackId");
                if (cJSON_IsString(track)) {
                    for (size_t i = 0; i < tracks_.size(); ++i)
                        if (tracks_[i].id == track->valuestring) { selected_index_ = i; break; }
                }
                expected_sequence_ = 0;
                position_ms_ = cJSON_IsNumber(position) ? static_cast<uint32_t>(position->valuedouble) : 0;
            }
            ESP_LOGI(TAG, "Playback started: id=%s, epoch=%lu",
                     cJSON_IsString(playback) ? playback->valuestring : "",
                     static_cast<unsigned long>(stream_epoch_.load()));
            if (busy_.load()) {
                ReportPlaybackState("STOPPED", stream_epoch_.load());
                stream_epoch_ = 0;
                RequestStop("voice_busy");
            } else {
                const auto started_epoch = stream_epoch_.load();
                requested_paused_ = cJSON_IsTrue(start_paused);
                player_.Begin(started_epoch, cJSON_IsNumber(duration) ? duration->valueint : 60,
                              cJSON_IsNumber(discard) ? discard->valuedouble : 0, requested_paused_ || stop_pending_ != 0);
                seek_pending_.compare_exchange_strong(pending_for_started, 0);
                if (!running_) {
                    player_.Release();
                    stream_epoch_ = 0;
                    cJSON_Delete(root);
                    return;
                }
                // 停止确认前仅缓存不出声；确认按流代次释放旧流或继续 App 新播放。
                if (stop_pending_) {
                    player_.Pause();
                    cJSON_Delete(root);
                    return;
                }
                if (started_epoch == stream_epoch_.load() && player_.GetActiveEpoch() == started_epoch)
                    SetUiState(cJSON_IsTrue(start_paused) ? MusicUiState::kPaused : MusicUiState::kBuffering);
            }
        }
    } else if (strcmp(type->valuestring, "music.playback.stopped") == 0) {
        player_.Stop();
        stream_epoch_ = 0;
        expected_sequence_ = 0;
        SetUiState(MusicUiState::kReady);
    } else if (strcmp(type->valuestring, "music.playback.paused") == 0) {
        requested_paused_ = true;
        player_.Pause();
        SetUiState(MusicUiState::kPaused);
        ReportPlaybackState("PAUSED", stream_epoch_.load());
    } else if (strcmp(type->valuestring, "music.playback.resumed") == 0) {
        requested_paused_ = false;
        if (!stop_pending_) {
            SetUiState(MusicUiState::kBuffering);
            player_.Resume();
        }
    } else if (strcmp(type->valuestring, "music.error") == 0) {
        auto* request = cJSON_GetObjectItem(root, "requestId");
        if (cJSON_IsString(request)) {
            std::lock_guard<std::mutex> lock(mutex_);
            auto* active_playback = cJSON_GetObjectItem(root, "playbackId");
            const bool continuing = (stream_epoch_ != 0 || seek_pending_ != 0) && stop_pending_ == 0 &&
                cJSON_IsString(active_playback) && playback_id_ == active_playback->valuestring;
            if (resume_request_id_ != request->valuestring && !continuing) { cJSON_Delete(root); return; }
        }
        auto* code = cJSON_GetObjectItem(root, "code");
        const bool confirmation_failed = (cJSON_IsNumber(code) && code->valueint == 17318 && seek_pending_ == 0) ||
            (cJSON_IsString(code) && strcmp(code->valuestring, "STATE_CONFIRM_FAILED") == 0);
        if (!confirmation_failed) {
            SetUiState(MusicUiState::kFailed);
            ReportPlaybackState("FAILED", stream_epoch_.load());
            player_.Stop();
            stream_epoch_ = 0;
            expected_sequence_ = 0;
        }
    }
    cJSON_Delete(root);
}

void MusicClient::HandleBinary(const uint8_t* data, size_t size) {
    MusicFrameView frame{};
    const auto epoch = stream_epoch_.load();
    if (!ParseMusicFrame(data, size, epoch, frame) || frame.epoch != epoch) return;
    auto expected = expected_sequence_.load();
    if (frame.sequence != expected || !expected_sequence_.compare_exchange_strong(expected, expected + 1)) {
        if (frame.epoch != stream_epoch_.load()) return;
        ReportPlaybackState("FAILED", frame.epoch);
        RequestStop("sequence_gap");
        stream_epoch_ = 0;
        expected_sequence_ = 0;
        player_.Stop();
        return;
    }
    const bool accepted = frame.end ? player_.FeedEnd(frame.epoch) : player_.Feed(frame.payload, frame.payload_size, frame.epoch);
    if (!accepted) {
        if (frame.epoch != stream_epoch_.load()) return;
        ReportPlaybackState("FAILED", frame.epoch);
        RequestStop("buffer_failed");
        stream_epoch_ = 0;
        expected_sequence_ = 0;
        player_.Stop();
    }
}
void MusicClient::ReportPlaybackState(const char* state, uint32_t expected_epoch) {
    bool changed = false;
    {
        std::lock_guard<std::mutex> lock(mutex_);
        const auto epoch = stream_epoch_.load();
        if (epoch == 0) return;
        if (expected_epoch && expected_epoch != epoch) return;
        if (strcmp(state, "PLAYING") == 0 && (ui_state_.load() == MusicUiState::kPaused ||
            player_.GetActiveEpoch() != epoch || player_.GetPlayedSamples() == 0)) return;
        const auto position = position_ms_.load() +
            (player_.GetPlayedEpoch() == epoch ? player_.GetPlayedMs() : 0);
        auto target = ui_state_.load();
        const bool terminal = strcmp(state, "COMPLETED") == 0 || strcmp(state, "STOPPED") == 0 || strcmp(state, "FAILED") == 0;
        if (strcmp(state, "PLAYING") == 0) target = MusicUiState::kPlaying;
        else if (strcmp(state, "BUFFERING") == 0) target = MusicUiState::kBuffering;
        else if (strcmp(state, "FAILED") == 0) target = MusicUiState::kFailed;
        else if (terminal) target = MusicUiState::kReady;
        changed = ui_state_.exchange(target) != target;
        // 当前云端状态接口不接受 BUFFERING；仅更新设备展示。
        if (strcmp(state, "BUFFERING") != 0 && !playback_id_.empty() && connected_ && websocket_) {
            websocket_->Send("{\"type\":\"music.playback.state\",\"playbackId\":\"" + playback_id_ + "\",\"status\":\"" + state + "\",\"positionMs\":" + std::to_string(position) + ",\"streamEpoch\":" + std::to_string(epoch) + "}");
        }
        if (terminal) {
            stream_epoch_ = 0;
            expected_sequence_ = 0;
            playback_id_.clear();
        }
    }
    ESP_LOGI(TAG, "Playback state: %s, position=%lu ms", state, static_cast<unsigned long>(GetPositionMs()));
    if (changed && on_changed_) on_changed_();
}

void MusicClient::Run(void* arg) {
    auto* self = static_cast<MusicClient*>(arg);
    int retry = 2;
    for (;;) {
      while (self->running_) {
        if (self->url_.empty() || self->token_.empty()) {
            self->ReloadCredentials();
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(2000));
            continue;
        }
        auto websocket = Board::GetInstance().GetNetwork()->CreateWebSocket(2);
        websocket->SetHeader("Authorization", ("Bearer " + self->token_).c_str());
        websocket->SetHeader("Protocol-Version", "1");
        websocket->SetHeader("Device-Id", SystemInfo::GetDeviceId().c_str());
        websocket->SetHeader("Client-Id", Board::GetInstance().GetUuid().c_str());
        websocket->OnData([self](const char* data, size_t size, bool binary) {
            if (binary) self->HandleBinary(reinterpret_cast<const uint8_t*>(data), size);
            else self->HandleText(data, size);
        });
        websocket->OnDisconnected([self]() {
            self->player_.Release();
            self->SetUiState(MusicUiState::kDisconnected);
            std::lock_guard<std::mutex> lock(self->mutex_);
            self->connected_ = false;
        });
        if (!websocket->Connect(self->url_.c_str())) {
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(retry * 1000));
            retry = std::min(retry * 2, 60);
            continue;
        }
        {
            std::lock_guard<std::mutex> lock(self->mutex_);
            self->websocket_ = std::move(websocket);
            self->connected_ = true;
        }
        { std::lock_guard<std::mutex> lock(self->mutex_); self->playlist_received_ = false; }
        self->stop_pending_ = false;
        self->SetUiState(MusicUiState::kReady);
        retry = 2;
        self->Send("{\"type\":\"music.hello\"}");
        self->availability_known_ = false;
        self->SetBusy(Application::GetInstance().GetDeviceState() != kDeviceStateIdle);
        auto heartbeat_at = xTaskGetTickCount();
        auto checkpoint_at = heartbeat_at;
        while (self->running_) {
            ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(100));
            if (!self->running_) break;
            self->player_.DispatchState();
            if (xTaskGetTickCount() - checkpoint_at >= pdMS_TO_TICKS(5000)) {
                const auto checkpoint_epoch = self->stream_epoch_.load();
                if (self->GetUiState() == MusicUiState::kPlaying) self->ReportPlaybackState("PLAYING", checkpoint_epoch);
                checkpoint_at = xTaskGetTickCount();
            }
            if (self->GetUiState() == MusicUiState::kDisconnected) break;
            if (xTaskGetTickCount() - heartbeat_at >= pdMS_TO_TICKS(30000)) {
                if (!self->Send("{\"type\":\"heartbeat\"}")) break;
                heartbeat_at = xTaskGetTickCount();
            }
        }
        std::unique_ptr<WebSocket> old;
        {
            std::lock_guard<std::mutex> lock(self->mutex_);
            old = std::move(self->websocket_);
            self->connected_ = false;
        }
        old.reset();
      }
      std::lock_guard<std::mutex> task_lock(self->task_mutex_);
      if (self->running_) continue;
      self->task_ = nullptr;
      break;
    }
    vTaskDeleteWithCaps(nullptr);
}
