#include "application.h"
#include "diagnostics/client.h"
#include "board.h"
#include "display.h"
#include "system_info.h"
#include "audio_codec.h"
#include "mqtt_protocol.h"
#include "websocket_protocol.h"
#include "protocols/ydp_client.h"
#include "device_management_client.h"
#include "assets/lang_config.h"
#include "mcp_server.h"
#include "assets.h"
#include "settings.h"
#include "device_content/role_visual_store.h"
#include "device_content/role_animation_store.h"
#include "device_content/gallery_store.h"
#include "device_content/factory_reset.h"
#include "storage/content_storage.h"
#include "watch/watch_face_store.h"
#include "ssid_manager.h"
#include "ydp_bootstrap.h"
#include "wifi_board.h"
#include "wifi_manager.h"
#ifdef CONFIG_USE_YGSOUL_BLE_WIFI_PROVISIONING
#include "ygsoul_ble_provisioning.h"
#endif

#include <atomic>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <new>
#include <string>
#include <freertos/queue.h>
#include <esp_log.h>
#include <esp_random.h>
#include <esp_netif_sntp.h>
#include <cJSON.h>
#include <driver/gpio.h>
#include <arpa/inet.h>
#include <font_awesome.h>

#define TAG "Application"


Application::Application() {
    event_group_ = xEventGroupCreate();

#if CONFIG_USE_DEVICE_AEC && CONFIG_USE_SERVER_AEC
#error "CONFIG_USE_DEVICE_AEC and CONFIG_USE_SERVER_AEC cannot be enabled at the same time"
#elif CONFIG_USE_DEVICE_AEC
    aec_mode_ = kAecOnDeviceSide;
#elif CONFIG_USE_SERVER_AEC
    aec_mode_ = kAecOnServerSide;
#else
    aec_mode_ = kAecOff;
#endif

    esp_timer_create_args_t clock_timer_args = {
        .callback = [](void* arg) {
            Application* app = (Application*)arg;
            xEventGroupSetBits(app->event_group_, MAIN_EVENT_CLOCK_TICK);
        },
        .arg = this,
        .dispatch_method = ESP_TIMER_TASK,
        .name = "clock_timer",
        .skip_unhandled_events = true
    };
    esp_timer_create(&clock_timer_args, &clock_timer_handle_);
}

Application::~Application() {
    if (clock_timer_handle_ != nullptr) {
        esp_timer_stop(clock_timer_handle_);
        esp_timer_delete(clock_timer_handle_);
    }
    vEventGroupDelete(event_group_);
}

bool Application::SetDeviceState(DeviceState state) {
    // 迟到的云端播报不能让待命设备重新进入说话或聆听。
    if ((state == kDeviceStateListening || state == kDeviceStateSpeaking) &&
        !voice_session_active_.load()) return false;
    if (state == kDeviceStateIdle) voice_session_active_ = false;
    const bool changed = state_machine_.TransitionTo(state);
    if (changed) ygsoul::diagnostics::Client::GetInstance().Record("state", DeviceStateMachine::GetStateName(state));
    return changed;
}

void Application::Initialize() {
    // ESP-IDF 使用 POSIX 时区，CST-8 对应 Asia/Shanghai（北京时间）。
    setenv("TZ", "CST-8", 1);
    tzset();
    ygsoul::diagnostics::Client::GetInstance().Initialize();
    ESP_LOGI(TAG, "Boot reset reason=%d", static_cast<int>(esp_reset_reason()));
    auto& board = Board::GetInstance();
    SetDeviceState(kDeviceStateStarting);

    // Setup the display
    auto display = board.GetDisplay();
    display->SetupUI();
    RoleVisualStore::GetInstance().LoadActive();
    RoleAnimationStore::GetInstance().Load();
    Settings companion_settings("companion", false);
    show_asr_text_ = companion_settings.GetInt("show_asr", 1) != 0;
    show_tts_text_ = companion_settings.GetInt("show_tts", 1) != 0;
    // Print board name/version info
    display->SetChatMessage("system", SystemInfo::GetUserAgent().c_str());

    // Setup the audio service
    auto codec = board.GetAudioCodec();
    audio_service_.Initialize(codec);
    audio_service_.Start();

    AudioServiceCallbacks callbacks;
    callbacks.on_send_queue_available = [this]() {
        xEventGroupSetBits(event_group_, MAIN_EVENT_SEND_AUDIO);
    };
    callbacks.on_wake_word_detected = [this](const std::string& wake_word) {
        xEventGroupSetBits(event_group_, MAIN_EVENT_WAKE_WORD_DETECTED);
    };
    callbacks.on_vad_change = [this](bool speaking) {
        xEventGroupSetBits(event_group_, MAIN_EVENT_VAD_CHANGE);
    };
    audio_service_.SetCallbacks(callbacks);

    // Load packaged speech models before the device can enter BLE pairing.
    // Wi-Fi configuration also enters standby and enables wake-word detection.
    auto& assets = Assets::GetInstance();
    assets.Apply();

    // Add state change listeners
    state_machine_.AddStateChangeListener([this](DeviceState old_state, DeviceState new_state) {
        xEventGroupSetBits(event_group_, MAIN_EVENT_STATE_CHANGED);
    });

    // Start the clock timer to update the status bar
    esp_timer_start_periodic(clock_timer_handle_, 1000000);

    // Add MCP common tools (only once during initialization)
    auto& mcp_server = McpServer::GetInstance();
    mcp_server.AddCommonTools();
    mcp_server.AddUserOnlyTools();

    // Set network event callback for UI updates and network state handling
    board.SetNetworkEventCallback([this](NetworkEvent event, const std::string& data) {
        auto display = Board::GetInstance().GetDisplay();

        switch (event) {
            case NetworkEvent::Scanning:
                display->ShowNotification(Lang::Strings::SCANNING_WIFI, 30000);
                xEventGroupSetBits(event_group_, MAIN_EVENT_NETWORK_DISCONNECTED);
                break;
            case NetworkEvent::Connecting: {
                if (data.empty()) {
                    // Cellular network - registering without carrier info yet
                    display->SetStatus(Lang::Strings::REGISTERING_NETWORK);
                } else {
                    // WiFi or cellular with carrier info
                    std::string msg = Lang::Strings::CONNECT_TO;
                    msg += data;
                    msg += "...";
                    display->ShowNotification(msg.c_str(), 30000);
                }
                break;
            }
            case NetworkEvent::Connected: {
                std::string msg = Lang::Strings::CONNECTED_TO;
                msg += data;
                display->ShowNotification(msg.c_str(), 30000);
                xEventGroupSetBits(event_group_, MAIN_EVENT_NETWORK_CONNECTED);
                break;
            }
            case NetworkEvent::Disconnected:
                xEventGroupSetBits(event_group_, MAIN_EVENT_NETWORK_DISCONNECTED);
                break;
            case NetworkEvent::WifiConfigModeEnter:
                // WiFi config mode enter is handled by WifiBoard internally
                break;
            case NetworkEvent::WifiConfigModeExit:
                // WiFi config mode exit is handled by WifiBoard internally
                break;
            // Cellular modem specific events
            case NetworkEvent::ModemDetecting:
                display->SetStatus(Lang::Strings::DETECTING_MODULE);
                break;
            case NetworkEvent::ModemErrorNoSim:
                Alert(Lang::Strings::ERROR, Lang::Strings::PIN_ERROR, "triangle_exclamation", Lang::Sounds::OGG_ERR_PIN);
                break;
            case NetworkEvent::ModemErrorRegDenied:
                Alert(Lang::Strings::ERROR, Lang::Strings::REG_ERROR, "triangle_exclamation", Lang::Sounds::OGG_ERR_REG);
                break;
            case NetworkEvent::ModemErrorInitFailed:
                Alert(Lang::Strings::ERROR, Lang::Strings::MODEM_INIT_ERROR, "triangle_exclamation", Lang::Sounds::OGG_EXCLAMATION);
                break;
            case NetworkEvent::ModemErrorTimeout:
                display->SetStatus(Lang::Strings::REGISTERING_NETWORK);
                break;
        }
    });

    // Start network asynchronously
    board.StartNetwork();

    // Update the status bar immediately to show the network state
    display->UpdateStatusBar(true);
}

void Application::Run() {
    // Set the priority of the main task to 10
    vTaskPrioritySet(nullptr, 10);

    const EventBits_t ALL_EVENTS =
        MAIN_EVENT_SCHEDULE |
        MAIN_EVENT_SEND_AUDIO |
        MAIN_EVENT_WAKE_WORD_DETECTED |
        MAIN_EVENT_VAD_CHANGE |
        MAIN_EVENT_CLOCK_TICK |
        MAIN_EVENT_ERROR |
        MAIN_EVENT_NETWORK_CONNECTED |
        MAIN_EVENT_NETWORK_DISCONNECTED |
        MAIN_EVENT_TOGGLE_CHAT |
        MAIN_EVENT_START_LISTENING |
        MAIN_EVENT_STOP_LISTENING |
        MAIN_EVENT_ACTIVATION_DONE |
        MAIN_EVENT_STATE_CHANGED;

    while (true) {
        auto bits = xEventGroupWaitBits(event_group_, ALL_EVENTS, pdTRUE, pdFALSE, portMAX_DELAY);

        if (bits & MAIN_EVENT_ERROR) {
            SetDeviceState(kDeviceStateIdle);
            Alert(Lang::Strings::ERROR, last_error_message_.c_str(), "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
        }

        if (bits & MAIN_EVENT_NETWORK_CONNECTED) {
            HandleNetworkConnectedEvent();
        }

        if (bits & MAIN_EVENT_NETWORK_DISCONNECTED) {
            HandleNetworkDisconnectedEvent();
        }

        if (bits & MAIN_EVENT_ACTIVATION_DONE) {
            HandleActivationDoneEvent();
        }

        if (bits & MAIN_EVENT_STATE_CHANGED) {
            HandleStateChangedEvent();
        }

        if (bits & MAIN_EVENT_TOGGLE_CHAT) {
            HandleToggleChatEvent();
        }

        if (bits & MAIN_EVENT_START_LISTENING) {
            HandleStartListeningEvent();
        }

        if (bits & MAIN_EVENT_STOP_LISTENING) {
            HandleStopListeningEvent();
        }

        if (bits & MAIN_EVENT_SEND_AUDIO) {
            while (auto packet = audio_service_.PopPacketFromSendQueue()) {
                if (protocol_ && !protocol_->SendAudio(std::move(packet))) {
                    break;
                }
            }
        }

        if (bits & MAIN_EVENT_WAKE_WORD_DETECTED) {
            HandleWakeWordDetectedEvent();
        }

        if (bits & MAIN_EVENT_VAD_CHANGE) {
            if (GetDeviceState() == kDeviceStateListening) {
                auto led = Board::GetInstance().GetLed();
                led->OnStateChanged();
            }
        }

        if (bits & MAIN_EVENT_SCHEDULE) {
            std::unique_lock<std::mutex> lock(mutex_);
            auto tasks = std::move(main_tasks_);
            lock.unlock();
            for (auto& task : tasks) {
                task();
            }
        }

        if (bits & MAIN_EVENT_CLOCK_TICK) {
            clock_ticks_++;
            Board::GetInstance().RefreshDynamicData();
            auto display = Board::GetInstance().GetDisplay();
            display->UpdateStatusBar();
            PollMusicResume();

            // Print debug info every 10 seconds
            if (clock_ticks_ % 10 == 0) {
                SystemInfo::PrintHeapStats();
                if (management_client_ != nullptr) management_client_->Start();
            }
#ifdef CONFIG_USE_YGSOUL_BLE_WIFI_PROVISIONING
            if (GetDeviceState() == kDeviceStateWifiConfiguring) {
                YgSoulBleProvisioning::GetInstance().EnsureAdvertising();
            }
#endif
        }
    }
}

void Application::StartNetworkTimeSync() {
    setenv("TZ", "CST-8", 1);
    tzset();
    if (network_time_sync_started_) return;

    esp_sntp_config_t config = ESP_NETIF_SNTP_DEFAULT_CONFIG_MULTIPLE(
        3, ESP_SNTP_SERVER_LIST("ntp.aliyun.com", "cn.pool.ntp.org", "pool.ntp.org"));
    config.smooth_sync = false;
    config.sync_cb = [](timeval* tv) {
        struct tm local = {};
        localtime_r(&tv->tv_sec, &local);
        char text[32];
        strftime(text, sizeof(text), "%Y-%m-%d %H:%M:%S", &local);
        ESP_LOGI(TAG, "SNTP synchronized: %lld Asia/Shanghai %s", static_cast<long long>(tv->tv_sec), text);
    };
    const esp_err_t error = esp_netif_sntp_init(&config);
    network_time_sync_started_ = error == ESP_OK || error == ESP_ERR_INVALID_STATE;
    if (!network_time_sync_started_) {
        ESP_LOGW(TAG, "SNTP start failed: %s", esp_err_to_name(error));
    }
}

void Application::HandleNetworkConnectedEvent() {
    ESP_LOGI(TAG, "Network connected");
    auto state = GetDeviceState();
    StartNetworkTimeSync();

    if (management_client_ != nullptr) {
        management_client_->Start();
        ReportPairingReceipt();
        ESP_LOGI(TAG, "Reporting online immediately after Wi-Fi join");
        ReportDeviceUplink("attributes");
        ReportDeviceUplink("telemetry");
        ReportDeviceUplink("event", "device.connected");
    }
    if (state == kDeviceStateWifiConfiguring) {
        ESP_LOGI(TAG, "Wi-Fi up while pairing, keep BLE advertising and wait for 结束配网");
#ifdef CONFIG_USE_YGSOUL_BLE_WIFI_PROVISIONING
        YgSoulBleProvisioning::GetInstance().EnsureAdvertising();
#endif
        if (protocol_ != nullptr) {
            ReportDeviceUplink("attributes");
            ReportDeviceUplink("telemetry");
            ReportDeviceUplink("event", "device.connected");
        }
        auto display = Board::GetInstance().GetDisplay();
        display->UpdateStatusBar(true);
        return;
    }

    // 配网退出可能先进入待命；联网初始化不能只依赖界面状态。
    if (state == kDeviceStateStarting || protocol_ == nullptr) {
        SetDeviceState(kDeviceStateConnecting);
        StartActivationIfNeeded();
    }

    // Update the status bar immediately to show the network state
    auto display = Board::GetInstance().GetDisplay();
    display->UpdateStatusBar(true);
}

void Application::HandleNetworkDisconnectedEvent() {
    // Close current conversation when network disconnected
    auto state = GetDeviceState();
    if (protocol_ && (state == kDeviceStateConnecting || state == kDeviceStateListening || state == kDeviceStateSpeaking)) {
        ESP_LOGI(TAG, "Closing audio channel due to network disconnection");
        protocol_->CloseAudioChannel();
    }

    // Update the status bar immediately to show the network state
    auto display = Board::GetInstance().GetDisplay();
    display->UpdateStatusBar(true);
}

void Application::HandleActivationDoneEvent() {
    ESP_LOGI(TAG, "Activation done");

    SystemInfo::PrintHeapStats();
    has_server_time_ = ota_ != nullptr && ota_->HasServerTime();
    ota_.reset();

    ReportDeviceUplink("attributes");
    ReportDeviceUplink("telemetry");
    ReportDeviceUplink("event", "device.connected");

    if (GetDeviceState() == kDeviceStateWifiConfiguring) {
        ESP_LOGI(TAG, "Activation done while pairing, stay in wifi config");
        return;
    }
    EnterStandby();
}

void Application::ActivationTask() {
    Board::GetInstance().SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);

    // Create OTA object to fetch websocket/management endpoints.
    // Pairing already finished; do not check firmware/assets versions,
    // auto-upgrade, or wait for an activation code.
    ota_ = std::make_unique<Ota>();
    while (ota_->CheckVersion() != ESP_OK) {
        ESP_LOGW(TAG, "Connection config fetch failed, retry in 1 second");
        vTaskDelay(pdMS_TO_TICKS(1000));
    }

    // A successful OTA must be acknowledged after reboot even when connection
    // endpoints were already cached before the upgrade.
    ota_->MarkCurrentVersionValid();
    ota_->ConfirmPendingUpgrade();

    if (SystemInfo::FactoryProofPending()) {
        bool proven = false;
        while (!proven) {
            ygsoul::ydp::YdpBootstrap::GetInstance().ProveFactory(
                CONFIG_YDP_ACTIVATION_BASE_URL,
                [&](bool success, const ygsoul::ydp::ActivateCredentials&, const std::string& error) {
                    proven = success;
                    if (!success) ESP_LOGW(TAG, "Factory identity proof failed: %s", error.c_str());
                });
            if (!proven) vTaskDelay(pdMS_TO_TICKS(30000));
        }
        while (!SystemInfo::ClearFactoryProofPending()) {
            ESP_LOGE(TAG, "Factory proof marker could not be cleared");
            vTaskDelay(pdMS_TO_TICKS(30000));
        }
    }

    // Resume the original reset before admitting a new management/pairing session.
    auto& bootstrap = ygsoul::ydp::YdpBootstrap::GetInstance();
    bootstrap.SetProductKey("ESP32S3");
    bootstrap.SetKeyVersion(1);
    bootstrap.SetTransport("websocket");
    while (FactoryReset::Pending()) {
        bool synced = false;
        bootstrap.Activate(CONFIG_YDP_ACTIVATION_BASE_URL,
            [&](bool success, const ygsoul::ydp::ActivateCredentials& credentials, const std::string&) {
                synced = success && (credentials.reset_status == "APPLIED" || credentials.reset_status == "SUPERSEDED");
            });
        if (!FactoryReset::Pending()) break;
        if (FactoryReset::Cleanup() && (synced || FactoryReset::Sync(CONFIG_YDP_ACTIVATION_BASE_URL))) {
            if (FactoryReset::Pending()) CompleteFactoryResetNetwork();
            break;
        }
        ESP_LOGW(TAG, "Pending factory reset has not been acknowledged; pairing blocked");
        vTaskDelay(pdMS_TO_TICKS(30000));
    }

    // The pairing gate uses only the lightweight management channel. Do not
    // initialize the voice protocol before the App receives this session receipt.
    InitializeManagementClient();
    while (management_client_ == nullptr || !management_client_->IsConnected()) {
        if (management_client_ == nullptr) {
            ESP_LOGW(TAG, "Management config unavailable, refresh in 1 second");
            vTaskDelay(pdMS_TO_TICKS(1000));
            if (ota_->CheckVersion() == ESP_OK) InitializeManagementClient();
            continue;
        }
        management_client_->Start();
        vTaskDelay(pdMS_TO_TICKS(100));
    }
    while (!ReportPairingReceipt()) {
        vTaskDelay(pdMS_TO_TICKS(100));
    }
    Board::GetInstance().SetPowerSaveLevel(PowerSaveLevel::BALANCED);

    // YGSoul Device Auth v2: prove identity before opening either device channel.
    {
        auto& ydp = ygsoul::ydp::YdpClient::GetInstance();
        ydp.SetYdpEndpoint(CONFIG_YDP_ACTIVATION_BASE_URL);
        ydp.SetProductKey("ESP32S3");
        ydp.SetKeyVersion(1);
        ydp.SetTransport("websocket");
        bool ydp_ok = false;
        std::string ydp_error;
        ydp.Connect([&](bool success, const std::string& error) {
            ydp_ok = success;
            ydp_error = error;
        });
        if (!ydp_ok) {
            ESP_LOGE(TAG, "YDP auth v2 failed: %s", ydp_error.c_str());
            // Keep retrying so USB联调 can see repeated evidence instead of silently skipping.
            while (true) {
                vTaskDelay(pdMS_TO_TICKS(30000));
                ydp_ok = false;
                ydp_error.clear();
                ydp.Connect([&](bool success, const std::string& error) {
                    ydp_ok = success;
                    ydp_error = error;
                });
                if (ydp_ok) {
                    ESP_LOGI(TAG, "YDP auth v2 recovered");
                    break;
                }
                ESP_LOGE(TAG, "YDP auth v2 retry failed: %s", ydp_error.c_str());
            }
        } else {
            ESP_LOGI(TAG, "YDP auth v2 activate succeeded");
        }
    }

    InitializeProtocol();

    // Signal completion to main loop
    xEventGroupSetBits(event_group_, MAIN_EVENT_ACTIVATION_DONE);
}

void Application::CheckAssetsVersion() {
    // Only allow CheckAssetsVersion to be called once
    if (assets_version_checked_) {
        return;
    }
    assets_version_checked_ = true;

    auto& board = Board::GetInstance();
    auto display = board.GetDisplay();
    auto& assets = Assets::GetInstance();

    if (!assets.partition_valid()) {
        ESP_LOGW(TAG, "Assets partition is disabled for board %s", BOARD_NAME);
        return;
    }

    Settings settings("assets", true);
    // Check if there is a new assets need to be downloaded
    std::string download_url = settings.GetString("download_url");

    if (!download_url.empty()) {
        settings.EraseKey("download_url");

        char message[256];
        snprintf(message, sizeof(message), Lang::Strings::FOUND_NEW_ASSETS, download_url.c_str());
        Alert(Lang::Strings::LOADING_ASSETS, message, "cloud_arrow_down", Lang::Sounds::OGG_UPGRADE);

        // Wait for the audio service to be idle for 3 seconds
        vTaskDelay(pdMS_TO_TICKS(3000));
        SetDeviceState(kDeviceStateUpgrading);
        board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
        display->SetChatMessage("system", Lang::Strings::PLEASE_WAIT);

        bool success = assets.Download(download_url, [this, display](int progress, size_t speed) -> void {
            char buffer[32];
            snprintf(buffer, sizeof(buffer), "%d%% %uKB/s", progress, speed / 1024);
            Schedule([display, message = std::string(buffer)]() {
                display->SetChatMessage("system", message.c_str());
            });
        });

        board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);
        vTaskDelay(pdMS_TO_TICKS(1000));

        if (!success) {
            Alert(Lang::Strings::ERROR, Lang::Strings::DOWNLOAD_ASSETS_FAILED, "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
            vTaskDelay(pdMS_TO_TICKS(2000));
            SetDeviceState(kDeviceStateActivating);
            return;
        }
    }

    // Apply assets
    assets.Apply();
    display->SetChatMessage("system", "");
    display->SetEmotion("microchip_ai");
}

void Application::CheckNewVersion() {
    const int MAX_RETRY = 8;
    int retry_count = 0;
    int retry_delay = 3;

    auto& board = Board::GetInstance();
    vTaskDelay(pdMS_TO_TICKS(2000));
    while (true) {
        auto display = board.GetDisplay();
        display->SetStatus(Lang::Strings::CHECKING_NEW_VERSION);

        esp_err_t err = ota_->CheckVersion();
        if (err != ESP_OK) {
            retry_count++;
            if (retry_count >= MAX_RETRY) {
                ESP_LOGE(TAG, "Too many retries, exit version check");
                return;
            }

            ESP_LOGW(TAG, "Check new version failed, retry in %d seconds (%d/%d) err=0x%x", retry_delay, retry_count, MAX_RETRY, err);
            if (retry_count >= 3) {
                char error_message[128];
                snprintf(error_message, sizeof(error_message), "code=%d, url=%s", err, ota_->GetCheckVersionUrl().c_str());
                char buffer[256];
                snprintf(buffer, sizeof(buffer), Lang::Strings::CHECK_NEW_VERSION_FAILED, retry_delay, error_message);
                Alert(Lang::Strings::ERROR, buffer, "cloud_slash", Lang::Sounds::OGG_EXCLAMATION);
            }

            for (int i = 0; i < retry_delay; i++) {
                vTaskDelay(pdMS_TO_TICKS(1000));
                if (GetDeviceState() == kDeviceStateIdle) {
                    break;
                }
            }
            if (retry_delay < 20) retry_delay *= 2;
            continue;
        }
        retry_count = 0;
        retry_delay = 10; // Reset retry delay

        if (ota_->HasNewVersion()) {
            if (UpgradeFirmware(ota_->GetFirmwareUrl(), ota_->GetFirmwareVersion())) {
                return; // This line will never be reached after reboot
            }
            // If upgrade failed, continue to normal operation
        }

        // No new version, mark the current version as valid
        ota_->MarkCurrentVersionValid();
        ota_->ConfirmPendingUpgrade();
        if (!ota_->HasActivationCode() && !ota_->HasActivationChallenge()) {
            // Exit the loop if done checking new version
            break;
        }

        display->SetStatus(Lang::Strings::ACTIVATION);
        // Activation code is shown to the user and waiting for the user to input
        if (ota_->HasActivationCode()) {
            ShowActivationCode(ota_->GetActivationCode(), ota_->GetActivationMessage());
        }

        // This will block the loop until the activation is done or timeout
        for (int i = 0; i < 10; ++i) {
            ESP_LOGI(TAG, "Activating... %d/%d", i + 1, 10);
            esp_err_t err = ota_->Activate();
            if (err == ESP_OK) {
                break;
            } else if (err == ESP_ERR_TIMEOUT) {
                vTaskDelay(pdMS_TO_TICKS(3000));
            } else {
                vTaskDelay(pdMS_TO_TICKS(10000));
            }
            if (GetDeviceState() == kDeviceStateIdle) {
                break;
            }
        }
    }
}

void Application::InitializeProtocol() {
    auto& board = Board::GetInstance();
    auto display = board.GetDisplay();
    auto codec = board.GetAudioCodec();

    if (protocol_ == nullptr) {
    if (ota_ != nullptr && ota_->HasWebsocketConfig()) {
        protocol_ = std::make_unique<WebsocketProtocol>();
    } else if (ota_ != nullptr && ota_->HasMqttConfig()) {
        protocol_ = std::make_unique<MqttProtocol>();
    } else {
        ESP_LOGW(TAG, "No protocol specified in the OTA config, using websocket chat");
        protocol_ = std::make_unique<WebsocketProtocol>();
    }

    protocol_->OnConnected([this]() {
        DismissAlert();
        ReportDeviceUplink("attributes");
        ReportDeviceUplink("telemetry");
        ReportDeviceUplink("event", "device.connected");
    });

    protocol_->OnNetworkError([this](const std::string& message) {
        ygsoul::diagnostics::Client::GetInstance().Record("network", "VOICE_TRANSPORT_ERROR", true);
        last_error_message_ = message;
        xEventGroupSetBits(event_group_, MAIN_EVENT_ERROR);
    });

    protocol_->OnIncomingAudio([this](std::unique_ptr<AudioStreamPacket> packet) {
        if (voice_session_active_.load() && !physical_reply_blocked_.load() && GetDeviceState() == kDeviceStateSpeaking) {
            audio_service_.PushPacketToDecodeQueue(std::move(packet));
        }
    });

    protocol_->OnAudioChannelOpened([this, codec, &board]() {
        physical_reply_fences_ = 0;
        physical_reply_blocked_ = false;
        board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
        if (protocol_->server_sample_rate() != codec->output_sample_rate()) {
            ESP_LOGW(TAG, "Server sample rate %d does not match device output sample rate %d, resampling may cause distortion",
                protocol_->server_sample_rate(), codec->output_sample_rate());
        }
    });

    protocol_->OnAudioChannelClosed([this, &board]() {
        if (refreshing_role_voice_.exchange(false)) {
            ESP_LOGI(TAG, "Ignore expected audio close while refreshing role session");
            return;
        }
        board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);
        Schedule([this]() {
            auto display = Board::GetInstance().GetDisplay();
            display->SetChatMessage("system", "");
            if (GetDeviceState() != kDeviceStateWifiConfiguring) {
                SetDeviceState(kDeviceStateIdle);
            }
        });
    });

    protocol_->OnIncomingJson([this, display](const cJSON* root) {
        // Parse JSON data
        auto type = cJSON_GetObjectItem(root, "type");
        if (strcmp(type->valuestring, "tts") == 0) {
            if (physical_reply_blocked_.load()) return;
            const auto generation = physical_reply_generation_.load();
            auto state = cJSON_GetObjectItem(root, "state");
            if (strcmp(state->valuestring, "start") == 0) {
                tts_display_text_.clear();
                Schedule([this, generation]() {
                    if (generation != physical_reply_generation_.load() || physical_reply_blocked_.load()) return;
                    awaiting_reply_ = false;
                    aborted_ = false;
                    SetDeviceState(kDeviceStateSpeaking);
                });
            } else if (strcmp(state->valuestring, "stop") == 0) {
                Schedule([this, generation]() {
                    if (generation != physical_reply_generation_.load() || physical_reply_blocked_.load()) return;
                    if (GetDeviceState() != kDeviceStateSpeaking) {
                        return;
                    }
                    if (voice_dismissed_ || listening_mode_ == kListeningModeManualStop) {
                        EnterStandby();
                        return;
                    }
                    SetDeviceState(kDeviceStateListening);
                });
            } else if (strcmp(state->valuestring, "sentence_start") == 0) {
                auto text = cJSON_GetObjectItem(root, "text");
                if (cJSON_IsString(text)) {
                    ESP_LOGI(TAG, "<< %s", text->valuestring);
                    if (show_tts_text_) {
                        tts_display_text_ += text->valuestring;
                        Schedule([this, display, generation, message = tts_display_text_]() {
                            if (generation != physical_reply_generation_.load() || physical_reply_blocked_.load()) return;
                            display->SetChatMessage("assistant", message.c_str());
                        });
                    }
                }
            }
        } else if (strcmp(type->valuestring, "pong") == 0) {
            Schedule([this]() { AcceptPhysicalReplyFence(); });
        } else if (strcmp(type->valuestring, "stt") == 0) {
            if (physical_reply_blocked_.load()) return;
            const auto generation = physical_reply_generation_.load();
            auto text = cJSON_GetObjectItem(root, "text");
            const bool is_final = cJSON_IsTrue(cJSON_GetObjectItem(root, "is_final"));
            if (cJSON_IsString(text)) {
                ESP_LOGI(TAG, ">> %s", text->valuestring);
                if (show_asr_text_) {
                    Schedule([this, display, generation, message = std::string(text->valuestring)]() {
                        if (generation != physical_reply_generation_.load() || physical_reply_blocked_.load()) return;
                        display->SetChatMessage("user", message.c_str());
                    });
                }
                if (HandleWifiConfigVoiceCommand(text->valuestring)) {
                    // Pairing voice commands only.
                } else if (GetDeviceState() == kDeviceStateWifiConfiguring) {
                    AbortSpeaking(kAbortReasonNone);
                } else if (is_final) {
                    Schedule([this, generation]() {
                        if (generation != physical_reply_generation_.load() || physical_reply_blocked_.load()) return;
                        awaiting_reply_ = voice_session_active_.load();
                        if (voice_session_active_.load() && GetDeviceState() == kDeviceStateListening)
                            RoleAnimationStore::GetInstance().Show("thinking");
                    });
                } else {
                    Schedule([this, generation]() {
                        if (generation != physical_reply_generation_.load() || physical_reply_blocked_.load()) return;
                        if (voice_session_active_.load() && GetDeviceState() == kDeviceStateListening)
                            RoleAnimationStore::GetInstance().Show("listening");
                    });
                }
            }
        } else if (strcmp(type->valuestring, "opening") == 0) {
            auto opening_code = cJSON_GetObjectItem(root, "openingCode");
            if (cJSON_IsString(opening_code) && opening_code->valuestring[0] != '\0' &&
                strlen(opening_code->valuestring) <= 127) {
                Settings companion("companion", true);
                const bool duplicate = companion.GetString("opening_code") == opening_code->valuestring;
                if (!duplicate) {
                    // 先持久化再允许云端播报，断线重连也不会重复播放开场白。
                    companion.SetString("opening_code", opening_code->valuestring);
                }
                auto response = cJSON_CreateObject();
                cJSON_AddStringToObject(response, "type", "opening");
                cJSON_AddStringToObject(response, "openingCode", opening_code->valuestring);
                cJSON_AddStringToObject(response, "status", duplicate ? "DUPLICATE" : "READY");
                auto response_text = cJSON_PrintUnformatted(response);
                if (response_text != nullptr && protocol_ != nullptr) {
                    protocol_->SendDeviceMessage(response_text);
                }
                cJSON_free(response_text);
                cJSON_Delete(response);
            }
        } else if (strcmp(type->valuestring, "device.standby") == 0) {
            Schedule([this]() { EnterStandby(); });
        } else if (strcmp(type->valuestring, "llm") == 0) {
            auto emotion = cJSON_GetObjectItem(root, "emotion");
            if (cJSON_IsString(emotion)) {
                Schedule([display, emotion_str = std::string(emotion->valuestring)]() {
                    display->SetEmotion(emotion_str.c_str());
                });
            }
        } else if (strcmp(type->valuestring, "mcp") == 0) {
            auto payload = cJSON_GetObjectItem(root, "payload");
            if (cJSON_IsObject(payload)) {
                McpServer::GetInstance().ParseMessage(payload);
            }
        } else if (strcmp(type->valuestring, "system") == 0) {
            auto command = cJSON_GetObjectItem(root, "command");
            if (cJSON_IsString(command)) {
                ESP_LOGI(TAG, "System command: %s", command->valuestring);
                if (strcmp(command->valuestring, "reboot") == 0) {
                    // Do a reboot if user requests a OTA update
                    Schedule([this]() {
                        Reboot();
                    });
                } else {
                    ESP_LOGW(TAG, "Unknown system command: %s", command->valuestring);
                }
            }
        } else if (strcmp(type->valuestring, "alert") == 0) {
            auto status = cJSON_GetObjectItem(root, "status");
            auto message = cJSON_GetObjectItem(root, "message");
            auto emotion = cJSON_GetObjectItem(root, "emotion");
            if (cJSON_IsString(status) && cJSON_IsString(message) && cJSON_IsString(emotion)) {
                Alert(status->valuestring, message->valuestring, emotion->valuestring, Lang::Sounds::OGG_VIBRATION);
            } else {
                ESP_LOGW(TAG, "Alert command requires status, message and emotion");
            }
#if CONFIG_RECEIVE_CUSTOM_MESSAGE
        } else if (strcmp(type->valuestring, "custom") == 0) {
            HandleCustomMessage(root);
#endif
        } else {
            ESP_LOGW(TAG, "Unknown message type: %s", type->valuestring);
        }
    });

    protocol_->Start();
    }

    InitializeManagementClient();
}

void Application::InitializeManagementClient() {
    if (FactoryReset::Pending()) return;
    if (management_client_ == nullptr) {
    management_client_ = std::make_unique<DeviceManagementClient>();
    management_client_->OnConnected([this]() {
        Schedule([this]() {
            ReportPairingReceipt();
            ReportDeviceUplink("attributes");
            ReportDeviceUplink("telemetry");
            ReportDeviceUplink("event", "device.connected");
        });
    });
    management_client_->OnMessage([this](const std::string& message) {
        auto incoming = cJSON_Parse(message.c_str());
        auto incoming_payload = incoming ? cJSON_GetObjectItem(incoming, "payload") : nullptr;
        auto incoming_command = incoming_payload ? cJSON_GetObjectItem(incoming_payload, "command") : nullptr;
        const bool role_visual_prepare = cJSON_IsString(incoming_command) &&
            strcmp(incoming_command->valuestring, "prepareRoleVisual") == 0;
        const bool animation_apply = cJSON_IsString(incoming_command) &&
            strcmp(incoming_command->valuestring, "applyRoleAnimations") == 0;
        const bool content_apply = animation_apply || (cJSON_IsString(incoming_command) &&
            (strcmp(incoming_command->valuestring, "prepareRoleVisual") == 0 ||
             strcmp(incoming_command->valuestring, "applyGallery") == 0 ||
             strcmp(incoming_command->valuestring, "applyWatchFace") == 0));
        if (content_apply) {
            auto incoming_id = cJSON_GetObjectItem(incoming_payload, "requestId");
            const std::string request = cJSON_IsString(incoming_id) ? incoming_id->valuestring : "";
            cJSON_Delete(incoming);
            std::unique_lock<std::mutex> worker_lock(mutex_);
            if (animation_worker_active_.exchange(true)) {
                const bool duplicate = !request.empty() && animation_worker_request_id_ == request;
                worker_lock.unlock();
                if (duplicate || RoleAnimationStore::GetInstance().IsApplyingRequest(request)) {
                    ESP_LOGI(TAG, "Animation duplicate while applying: request=%s", request.c_str());
                    return;
                }
                ESP_LOGW(TAG, "Animation worker already active: request=%s", request.c_str());
                auto reply = cJSON_CreateObject();
                cJSON_AddStringToObject(reply, "type", "custom");
                auto result = cJSON_AddObjectToObject(reply, "payload");
                cJSON_AddStringToObject(result, "requestId", request.c_str());
                cJSON_AddStringToObject(result, "status", "FAILED");
                cJSON_AddStringToObject(result, "errorCode", animation_apply ? "role_animation_device_busy" : "device_content_busy");
                auto reported = cJSON_AddObjectToObject(result, "reported");
                cJSON_AddStringToObject(reported, "animationBusyReason", "CONTENT_WORKER_ACTIVE");
                char* body = cJSON_PrintUnformatted(reply);
                if (body && management_client_) management_client_->Send(body);
                if (body) cJSON_free(body);
                cJSON_Delete(reply);
                return;
            }
            animation_worker_request_id_ = request;
            worker_lock.unlock();
            if (!animation_apply) ContentStorage::GetInstance().BeginTransfer();
            struct Work { Application* app; std::string message; bool transfer; };
            auto* work = new (std::nothrow) Work{this, message, !animation_apply};
            if (work == nullptr || xTaskCreateWithCaps([](void* arg) {
                    std::unique_ptr<Work> job(static_cast<Work*>(arg));
                    auto root = cJSON_Parse(job->message.c_str());
                    if (root != nullptr) job->app->HandleCustomMessage(root);
                    cJSON_Delete(root);
                    if (job->transfer) ContentStorage::GetInstance().EndTransfer();
                    ESP_LOGI(TAG, "Content worker completed: stack_free=%u", static_cast<unsigned>(uxTaskGetStackHighWaterMark(nullptr)));
                    {
                        std::lock_guard<std::mutex> lock(job->app->mutex_);
                        job->app->animation_worker_request_id_.clear();
                        job->app->animation_worker_active_ = false;
                    }
                    vTaskDeleteWithCaps(nullptr);
                }, "role_anim_apply", role_visual_prepare ? 8192 : 12288, work, 2, nullptr,
                MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT) != pdPASS) {
                delete work;
                if (!animation_apply) ContentStorage::GetInstance().EndTransfer();
                {
                    std::lock_guard<std::mutex> lock(mutex_);
                    animation_worker_request_id_.clear();
                    animation_worker_active_ = false;
                }
                ESP_LOGE(TAG, "Animation worker allocation failed: request=%s", request.c_str());
                auto reply = cJSON_CreateObject();
                cJSON_AddStringToObject(reply, "type", "custom");
                auto result = cJSON_AddObjectToObject(reply, "payload");
                cJSON_AddStringToObject(result, "requestId", request.c_str());
                cJSON_AddStringToObject(result, "status", "FAILED");
                cJSON_AddStringToObject(result, "errorCode", role_visual_prepare ? "role_visual_worker_memory_insufficient" : (animation_apply ? "role_animation_device_busy" : "device_content_busy"));
                auto reported = cJSON_AddObjectToObject(result, "reported");
                cJSON_AddStringToObject(reported, "animationBusyReason", "CONTENT_WORKER_ALLOCATION");
                char* body = cJSON_PrintUnformatted(reply);
                if (body && management_client_) management_client_->Send(body);
                if (body) cJSON_free(body);
                cJSON_Delete(reply);
            }
            return;
        }
        cJSON_Delete(incoming);
        Schedule([this, message]() {
            auto root = cJSON_Parse(message.c_str());
            auto type = root == nullptr ? nullptr : cJSON_GetObjectItem(root, "type");
            if (cJSON_IsString(type) && strcmp(type->valuestring, "custom") == 0) {
                HandleCustomMessage(root);
            }
            cJSON_Delete(root);
        });
    });
    management_client_->OnHeartbeat([this]() {
        Schedule([this]() { ReportDeviceUplink("telemetry"); });
    });
    if (!management_client_->Start()) {
        management_client_.reset();
    }
    }
}

void Application::ReportMusicResumeResult(const std::string& request_id, const char* error) {
    auto response = cJSON_CreateObject();
    cJSON_AddStringToObject(response, "type", "custom");
    auto payload = cJSON_AddObjectToObject(response, "payload");
    cJSON_AddStringToObject(payload, "requestId", request_id.c_str());
    cJSON_AddStringToObject(payload, "status", error[0] ? "FAILED" : "SUCCEEDED");
    if (error[0]) cJSON_AddStringToObject(payload, "errorCode", error);
    auto body = cJSON_PrintUnformatted(response);
    if (body && management_client_) management_client_->Send(body);
    if (body) cJSON_free(body);
    cJSON_Delete(response);
}

void Application::PollMusicResume() {
    if (music_resume_request_id_.empty()) return;
    auto display = Board::GetInstance().GetDisplay();
    const char* result = display->ResumeMusic(music_resume_request_id_);
    if (!result && esp_timer_get_time() - music_resume_started_at_ >= 20000000)
        result = "music_resume_timeout";
    if (!result) return;
    ReportMusicResumeResult(music_resume_request_id_, result);
    music_resume_results_.emplace_back(music_resume_request_id_, result);
    if (music_resume_results_.size() > 16) music_resume_results_.pop_front();
    music_resume_request_id_.clear();
    display->CancelMusicResume();
}

void Application::HandleCustomMessage(const cJSON* root) {
    auto payload = cJSON_GetObjectItem(root, "payload");
    if (!cJSON_IsObject(payload)) {
        ESP_LOGW(TAG, "Invalid custom message format: missing payload");
        return;
    }
    auto request_id = cJSON_GetObjectItem(payload, "requestId");
    auto command = cJSON_GetObjectItem(payload, "command");
    if (!cJSON_IsString(request_id) || !cJSON_IsString(command)) {
        return;
    }
    const std::string button_command = command->valuestring;
    const bool critical_command = button_command == "clearGallery" || button_command == "clearStorage" ||
        button_command == "factoryReset" || button_command == "unbind" ||
        button_command == "commitActiveRole" || button_command == "setActiveRole";
    const bool content_mutation = button_command == "deleteGalleryItem" || button_command == "clearGallery" ||
        button_command == "clearStorage" || button_command == "commitActiveRole" ||
        button_command == "setActiveRole" || button_command == "unbind";
    struct ButtonWriteGuard {
        std::atomic_bool& blocked; bool critical;
        ~ButtonWriteGuard() { if (critical) blocked = false; }
    } button_write_guard{physical_buttons_blocked_, critical_command};
    if (critical_command) physical_buttons_blocked_ = true;
    auto& board = Board::GetInstance();
    bool succeeded = false;
    bool command_changes_telemetry = false;
    bool voice_session_refresh_required = false;
    size_t storage_reclaimed_bytes = 0;
    std::string deleted_gallery_item_id;
    const char* error_code = nullptr;
    const char* busy_reason = nullptr;
    DeviceState busy_device_state = kDeviceStateIdle;
    if (animation_worker_active_.load() && content_mutation) {
        error_code = "device_content_busy";
    } else if (FactoryReset::Pending() && strcmp(command->valuestring, "factoryReset") != 0) {
        error_code = "reset_in_progress";
    } else if (strcmp(command->valuestring, "enterStandby") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto binding = cJSON_GetObjectItem(params, "bindingVersion");
        if (!cJSON_IsObject(params) || cJSON_GetArraySize(params) != (binding ? 1 : 0) ||
            (binding && (!cJSON_IsString(binding) || !binding->valuestring[0]))) error_code = "invalid_params";
        else {
            succeeded = EnterVoiceStandby();
            if (!succeeded) error_code = "device_busy";
        }
    } else if (strcmp(command->valuestring, "openMenu") == 0 ||
               strcmp(command->valuestring, "resumeMusic") == 0) {
        const bool resume = strcmp(command->valuestring, "resumeMusic") == 0;
        auto params = cJSON_GetObjectItem(payload, "params");
        auto value = cJSON_GetObjectItem(params, resume ? "mode" : "menu");
        auto binding = cJSON_GetObjectItem(params, "bindingVersion");
        if (!cJSON_IsObject(params) || !cJSON_IsString(value) ||
            cJSON_GetArraySize(params) != 1 + (binding ? 1 : 0) ||
            (binding && (!cJSON_IsString(binding) || !binding->valuestring[0])) ||
            (resume ? strcmp(value->valuestring, "last") != 0 :
             (strcmp(value->valuestring, "music") != 0 && strcmp(value->valuestring, "gallery") != 0))) {
            error_code = "invalid_params";
        } else if (resume && music_resume_request_id_ == request_id->valuestring) {
            return;
        } else {
            if (resume) {
                for (const auto& previous : music_resume_results_) {
                    if (previous.first == request_id->valuestring) {
                        ReportMusicResumeResult(previous.first, previous.second.c_str());
                        return;
                    }
                }
            }
            if (resume && !music_resume_request_id_.empty()) error_code = "music_resume_busy";
            else if (!EnterVoiceStandby()) error_code = "device_busy";
            else if (!board.GetDisplay()->OpenMediaMenu(resume ? "music" : value->valuestring, resume))
                error_code = "media_menu_unavailable";
            else if (resume) {
                music_resume_request_id_ = request_id->valuestring;
                music_resume_started_at_ = esp_timer_get_time();
                PollMusicResume();
                return;
            } else succeeded = true;
        }
    } else if (strcmp(command->valuestring, "setVolume") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto value = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "value") : nullptr;
        if (cJSON_IsNumber(value) && value->valueint >= 0 && value->valueint <= 100) {
            board.GetAudioCodec()->SetOutputVolume(value->valueint);
            succeeded = true;
            command_changes_telemetry = true;
        } else {
            error_code = "invalid_params";
        }
    } else if (strcmp(command->valuestring, "setBrightness") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto value = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "value") : nullptr;
        auto backlight = board.GetBacklight();
        if (cJSON_IsNumber(value) && value->valueint >= 0 && value->valueint <= 100 && backlight != nullptr) {
            backlight->SetBrightness(value->valueint, true);
            succeeded = true;
            command_changes_telemetry = true;
        } else {
            error_code = backlight == nullptr ? "unsupported_command" : "invalid_params";
        }
    } else if (strcmp(command->valuestring, "setAutoSleep") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto value = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "value") : nullptr;
        if (cJSON_IsNumber(value) && board.SetAutoSleepMinutes(value->valueint)) {
            succeeded = true;
            command_changes_telemetry = true;
        } else {
            error_code = "invalid_params";
        }
    } else if (strcmp(command->valuestring, "prepareRoleVisual") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto resource_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "resourceId") : nullptr;
        auto version = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "version") : nullptr;
        auto url = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "url") : nullptr;
        auto sha256 = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "sha256") : nullptr;
        auto bytes = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "bytes") : nullptr;
        auto format = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "format") : nullptr;
        if (cJSON_IsString(resource_id) && cJSON_IsNumber(version) && cJSON_IsString(url) &&
            cJSON_IsString(sha256) && cJSON_IsNumber(bytes)) {
            const char* resolved_format = cJSON_IsString(format) ? format->valuestring : "jpg";
            const bool restore_low_power = GetDeviceState() == kDeviceStateIdle;
            board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
            board.GetDisplay()->PrepareGalleryDownload();
            succeeded = RoleVisualStore::GetInstance().Prepare(
                resource_id->valuestring, version->valueint, url->valuestring,
                sha256->valuestring, static_cast<size_t>(bytes->valuedouble), resolved_format);
            RoleVisualStore::GetInstance().LoadActive();
            RoleAnimationStore::GetInstance().Resume();
            if (restore_low_power) board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);
            if (!succeeded) error_code = "role_visual_prepare_failed";
        } else {
            error_code = "invalid_params";
        }
    } else if (strcmp(command->valuestring, "applyRoleAnimations") == 0) {
        busy_device_state = GetDeviceState();
        if (busy_device_state != kDeviceStateIdle || !audio_service_.IsIdle()) {
            error_code = "role_animation_device_busy";
            busy_reason = busy_device_state != kDeviceStateIdle ? "DEVICE_STATE" : "AUDIO_QUEUE";
            ESP_LOGW(TAG, "Animation delivery deferred: device is handling audio or another operation, state=%d",
                     static_cast<int>(GetDeviceState()));
        } else {
            auto params = cJSON_GetObjectItem(payload, "params");
            const char* failure_code = "role_animation_apply_failed";
            const bool restore_low_power = GetDeviceState() == kDeviceStateIdle;
            board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
            board.GetDisplay()->PrepareGalleryDownload();
            RoleVisualStore::GetInstance().LoadActive(false);
            succeeded = RoleAnimationStore::GetInstance().Apply(params, request_id->valuestring,
            [this, request_id](int percent, const char* stage) {
                if (management_client_ == nullptr || !management_client_->IsConnected()) return;
                auto message = cJSON_CreateObject();
                cJSON_AddStringToObject(message, "type", "custom");
                auto result = cJSON_AddObjectToObject(message, "payload");
                cJSON_AddStringToObject(result, "requestId", request_id->valuestring);
                cJSON_AddStringToObject(result, "status", "RUNNING");
                cJSON_AddNumberToObject(result, "progress", percent);
                cJSON_AddStringToObject(result, "stage", stage);
                auto serialized = cJSON_PrintUnformatted(message);
                if (serialized != nullptr) {
                    management_client_->Send(serialized);
                    cJSON_free(serialized);
                }
                cJSON_Delete(message);
                }, &failure_code);
            if (!succeeded) RoleAnimationStore::GetInstance().Resume();
            if (restore_low_power) board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);
            command_changes_telemetry = succeeded;
            if (!succeeded) error_code = failure_code;
        }
    } else if (strcmp(command->valuestring, "cancelRoleAnimations") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto target = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "targetRequestId") : nullptr;
        succeeded = cJSON_IsString(target) &&
            RoleAnimationStore::GetInstance().RequestCancel(target->valuestring);
        if (!succeeded) error_code = "role_animation_already_committed";
    } else if (strcmp(command->valuestring, "getRoleAnimations") == 0) {
        succeeded = true;
    } else if (strcmp(command->valuestring, "commitActiveRole") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto role_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "roleId") : nullptr;
        auto resource_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "roleVisualResourceId") : nullptr;
        auto resource_version = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "roleVisualVersion") : nullptr;
        auto revision = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "configurationRevision") : nullptr;
        auto voice_profile_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "voiceProfileId") : nullptr;
        auto show_asr_text = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "showAsrText") : nullptr;
        auto show_tts_text = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "showTtsText") : nullptr;
        if (cJSON_IsString(role_id) && cJSON_IsString(resource_id) &&
            cJSON_IsNumber(resource_version) && cJSON_IsNumber(revision)) {
            succeeded = RoleVisualStore::GetInstance().Commit(
                role_id->valuestring, resource_id->valuestring,
                resource_version->valueint, revision->valueint);
            if (succeeded) {
                RoleAnimationStore::GetInstance().OnRoleChanged(role_id->valuestring);
                Settings companion("companion", true);
                if (cJSON_IsString(voice_profile_id)) {
                    voice_session_refresh_required = companion.GetString("voice_profile") != voice_profile_id->valuestring;
                    companion.SetString("voice_profile", voice_profile_id->valuestring);
                }
                show_asr_text_ = !cJSON_IsBool(show_asr_text) || cJSON_IsTrue(show_asr_text);
                show_tts_text_ = !cJSON_IsBool(show_tts_text) || cJSON_IsTrue(show_tts_text);
                companion.SetInt("show_asr", show_asr_text_ ? 1 : 0);
                companion.SetInt("show_tts", show_tts_text_ ? 1 : 0);
            }
            command_changes_telemetry = succeeded;
            if (!succeeded) error_code = "role_visual_commit_failed";
        } else {
            error_code = "invalid_params";
        }
    } else if (strcmp(command->valuestring, "setActiveRole") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto role_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "roleId") : nullptr;
        auto voice_profile_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "voiceProfileId") : nullptr;
        auto configuration_revision = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "configurationRevision") : nullptr;
        auto role_visual_resource_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "roleVisualResourceId") : nullptr;
        auto role_visual_version = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "roleVisualVersion") : nullptr;
        auto show_asr_text = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "showAsrText") : nullptr;
        auto show_tts_text = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "showTtsText") : nullptr;
        if (cJSON_IsString(role_id) && role_id->valuestring[0] != '\0'
                && cJSON_IsNumber(configuration_revision) && configuration_revision->valueint > 0
                && cJSON_IsString(role_visual_resource_id) && role_visual_resource_id->valuestring[0] != '\0'
                && cJSON_IsNumber(role_visual_version) && role_visual_version->valueint >= 0) {
            succeeded = RoleVisualStore::GetInstance().Commit(
                role_id->valuestring, role_visual_resource_id->valuestring,
                role_visual_version->valueint, configuration_revision->valueint);
            if (succeeded) {
                RoleAnimationStore::GetInstance().OnRoleChanged(role_id->valuestring);
                Settings companion("companion", true);
                if (cJSON_IsString(voice_profile_id)) {
                    voice_session_refresh_required = companion.GetString("voice_profile") != voice_profile_id->valuestring;
                    companion.SetString("voice_profile", voice_profile_id->valuestring);
                }
                show_asr_text_ = !cJSON_IsBool(show_asr_text) || cJSON_IsTrue(show_asr_text);
                show_tts_text_ = !cJSON_IsBool(show_tts_text) || cJSON_IsTrue(show_tts_text);
                companion.SetInt("show_asr", show_asr_text_ ? 1 : 0);
                companion.SetInt("show_tts", show_tts_text_ ? 1 : 0);
            }
            command_changes_telemetry = succeeded;
            if (!succeeded) error_code = "role_commit_failed";
        } else if (cJSON_IsString(role_id) && role_id->valuestring[0] != '\0'
                && cJSON_IsString(voice_profile_id) && voice_profile_id->valuestring[0] != '\0') {
            RoleAnimationStore::GetInstance().OnRoleChanged(role_id->valuestring);
            Settings companion("companion", true);
            companion.SetString("active_role", role_id->valuestring);
            voice_session_refresh_required = companion.GetString("voice_profile") != voice_profile_id->valuestring;
            companion.SetString("voice_profile", voice_profile_id->valuestring);
            succeeded = true;
            command_changes_telemetry = true;
        } else {
            error_code = "invalid_params";
        }
    } else if (strcmp(command->valuestring, "reportStatus") == 0) {
        succeeded = true;
    } else if (strcmp(command->valuestring, "checkOta") == 0) {
        succeeded = GetDeviceState() != kDeviceStateUpgrading;
        if (!succeeded) {
            error_code = "ota_in_progress";
        }
    } else if (strcmp(command->valuestring, "clearStorage") == 0) {
        ESP_LOGI(TAG, "Custom command clearStorage requestId=%s", request_id->valuestring);
        const size_t before = Assets::GetInstance().GetTransientSize();
        succeeded = Assets::GetInstance().PurgeTransient();
        const size_t after = Assets::GetInstance().GetTransientSize();
        storage_reclaimed_bytes = succeeded && before > after ? before - after : 0;
        command_changes_telemetry = succeeded;
        if (!succeeded) {
            error_code = "storage_purge_failed";
        }
    } else if (strcmp(command->valuestring, "applyGallery") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        const bool restore_low_power = GetDeviceState() == kDeviceStateIdle;
        board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
        board.GetDisplay()->PrepareGalleryDownload();
        succeeded = GalleryStore::GetInstance().Apply(params, [this, request_id](const GalleryStore::Progress& progress) {
            // 资源任务进度只走已认证管理连接，不混入语音通道。
            if (!management_client_ || !management_client_->IsConnected()) return;
            auto progress_response = cJSON_CreateObject();
            cJSON_AddStringToObject(progress_response, "type", "custom");
            auto result = cJSON_AddObjectToObject(progress_response, "payload");
            cJSON_AddStringToObject(result, "requestId", request_id->valuestring);
            cJSON_AddStringToObject(result, "status", "RUNNING");
            auto detail = cJSON_AddObjectToObject(result, "progressDetail");
            cJSON_AddStringToObject(detail, "resourceId", progress.resource_id.c_str());
            cJSON_AddStringToObject(detail, "contentVersion", progress.content_version.c_str());
            cJSON_AddStringToObject(detail, "stage", progress.stage.c_str());
            cJSON_AddNumberToObject(detail, "seq", progress.seq);
            cJSON_AddNumberToObject(detail, "downloadedBytes", progress.downloaded_bytes);
            cJSON_AddNumberToObject(detail, "totalBytes", progress.total_bytes);
            cJSON_AddNumberToObject(detail, "downloadedFiles", progress.downloaded_files);
            cJSON_AddNumberToObject(detail, "verifiedFiles", progress.verified_files);
            cJSON_AddNumberToObject(detail, "totalFiles", progress.total_files);
            cJSON_AddNumberToObject(detail, "currentFileIndex", progress.current_file_index);
            auto text = cJSON_PrintUnformatted(progress_response);
            if (text) {
                management_client_->Send(text);
                ESP_LOGI(TAG, "Gallery progress request=%s stage=%s seq=%u bytes=%u/%u verified=%u/%u",
                         request_id->valuestring, progress.stage.c_str(), static_cast<unsigned>(progress.seq),
                         static_cast<unsigned>(progress.downloaded_bytes), static_cast<unsigned>(progress.total_bytes),
                         static_cast<unsigned>(progress.verified_files), static_cast<unsigned>(progress.total_files));
                cJSON_free(text);
            }
            cJSON_Delete(progress_response);
        });
        RoleAnimationStore::GetInstance().Resume();
        board.GetDisplay()->RefreshGallery();
        if (restore_low_power) {
            board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);
        }
        command_changes_telemetry = succeeded;
        if (!succeeded) error_code = "gallery_apply_failed";
    } else if (strcmp(command->valuestring, "applyWatchFace") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        const bool restore_low_power = GetDeviceState() == kDeviceStateIdle;
        board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
        board.GetDisplay()->PrepareGalleryDownload();
        succeeded = WatchFaceStore::GetInstance().Apply(params);
        RoleAnimationStore::GetInstance().Resume();
        board.GetDisplay()->RefreshWatchFace();
        if (restore_low_power) board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);
        command_changes_telemetry = succeeded;
        if (!succeeded) error_code = "watch_face_apply_failed";
    } else if (strcmp(command->valuestring, "deleteGalleryItem") == 0) {
        auto params = cJSON_GetObjectItem(payload, "params");
        auto item_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "itemId") : nullptr;
        succeeded = cJSON_IsString(item_id) && GalleryStore::GetInstance().DeleteItem(item_id->valuestring);
        if (succeeded) deleted_gallery_item_id = item_id->valuestring;
        command_changes_telemetry = succeeded;
        if (!succeeded) error_code = cJSON_IsString(item_id) ? "gallery_delete_failed" : "invalid_params";
    } else if (strcmp(command->valuestring, "clearGallery") == 0) {
        if (animation_worker_active_.exchange(true)) {
            error_code = "role_animation_device_busy";
        } else {
            board.GetDisplay()->PrepareGalleryDownload();
            succeeded = ContentStorage::GetInstance().FormatGallery();
            if (succeeded) {
                GalleryStore::GetInstance().Reset();
                RoleAnimationStore::GetInstance().Reset();
                board.GetDisplay()->RefreshGallery();
            } else {
                RoleAnimationStore::GetInstance().Resume();
            }
            animation_worker_active_ = false;
            if (!succeeded) error_code = "gallery_clear_failed";
        }
        command_changes_telemetry = succeeded;
    } else if (strcmp(command->valuestring, "unbind") == 0) {
        // CRITICAL-RUNTIME-CONTRACT: App unbind is a re-pair operation. ACK first,
        // then clear local Wi-Fi and enter provisioning; ordinary reboot never clears Wi-Fi.
        ESP_LOGI(TAG, "Custom command unbind requestId=%s", request_id->valuestring);
        succeeded = true;
    } else if (strcmp(command->valuestring, "factoryReset") == 0) {
        ESP_LOGI(TAG, "Custom command factoryReset requestId=%s", request_id->valuestring);
        auto params = cJSON_GetObjectItem(payload, "params");
        auto version = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "bindingVersion") : nullptr;
        auto reset_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "resetId") : nullptr;
        const std::string id = cJSON_IsString(reset_id) ? reset_id->valuestring : request_id->valuestring;
        succeeded = cJSON_IsString(version) && FactoryReset::Begin(id, "APP", version->valuestring);
        if (succeeded) {
            // An authenticated SUPERSEDED cancels the journal before any destructive work.
            FactoryReset::Sync(CONFIG_YDP_ACTIVATION_BASE_URL);
            succeeded = FactoryReset::Pending() && FactoryReset::Cleanup();
            if (!succeeded) FactoryReset::Sync(CONFIG_YDP_ACTIVATION_BASE_URL);
        }
        if (!succeeded) error_code = "factory_reset_cleanup_failed";
    } else {
        error_code = "unsupported_command";
    }
    auto response = cJSON_CreateObject();
    cJSON_AddStringToObject(response, "type", "custom");
    auto result = cJSON_AddObjectToObject(response, "payload");
    cJSON_AddStringToObject(result, "requestId", request_id->valuestring);
    cJSON_AddStringToObject(result, "status", succeeded ? "SUCCEEDED" :
                            (error_code && strcmp(error_code, "role_animation_cancelled") == 0)
                            ? "CANCELLED" : "FAILED");
    if (error_code != nullptr) {
        cJSON_AddStringToObject(result, "errorCode", error_code);
    }
    auto reported = cJSON_Parse(board.GetDeviceStatusJson().c_str());
    if (reported != nullptr) {
        if (busy_reason != nullptr) {
            cJSON_AddStringToObject(reported, "animationBusyReason", busy_reason);
            cJSON_AddNumberToObject(reported, "animationDeviceState", static_cast<int>(busy_device_state));
            const auto queues = audio_service_.GetQueueSizes();
            const char* names[] = {"audioEncodeQueued", "audioDecodeQueued", "audioPlaybackQueued",
                                   "audioTestingQueued", "audioSendQueued"};
            for (size_t index = 0; index < queues.size(); ++index)
                cJSON_AddNumberToObject(reported, names[index], queues[index]);
        }
        if (succeeded && strcmp(command->valuestring, "applyRoleAnimations") == 0) {
            RoleAnimationStore::GetInstance().AddReported(reported, request_id->valuestring);
        }
        if (succeeded && strcmp(command->valuestring, "getRoleAnimations") == 0) {
            RoleAnimationStore::GetInstance().AddReported(reported);
        }
        if (succeeded && strcmp(command->valuestring, "clearGallery") == 0) {
            RoleAnimationStore::GetInstance().AddReported(reported);
        }
        if (succeeded && strcmp(command->valuestring, "prepareRoleVisual") == 0) {
            auto params = cJSON_GetObjectItem(payload, "params");
            auto resource_id = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "resourceId") : nullptr;
            auto version = cJSON_IsObject(params) ? cJSON_GetObjectItem(params, "version") : nullptr;
            if (cJSON_IsString(resource_id) && cJSON_IsNumber(version)) {
                cJSON_AddStringToObject(reported, "preparedRoleVisualResourceId", resource_id->valuestring);
                cJSON_AddNumberToObject(reported, "preparedRoleVisualVersion", version->valueint);
            }
        }
        if (succeeded && strcmp(command->valuestring, "unbind") == 0) {
            cJSON_AddBoolToObject(reported, "unbound", true);
        }
        if (succeeded && strcmp(command->valuestring, "factoryReset") == 0) {
            cJSON_AddNumberToObject(reported, "factoryReset", 1);
            auto cleanup = cJSON_AddObjectToObject(reported, "cleanup");
            cJSON_AddBoolToObject(cleanup, "resources", true);
            cJSON_AddBoolToObject(cleanup, "settings", true);
        }
        if (succeeded && strcmp(command->valuestring, "clearStorage") == 0) {
            cJSON_AddBoolToObject(reported, "storageCleaned", true);
            cJSON_AddNumberToObject(reported, "storageReclaimedBytes", storage_reclaimed_bytes);
        }
        if (succeeded && (strcmp(command->valuestring, "applyGallery") == 0 ||
                          strcmp(command->valuestring, "deleteGalleryItem") == 0 ||
                          strcmp(command->valuestring, "clearGallery") == 0)) {
            auto& gallery = GalleryStore::GetInstance();
            cJSON_AddStringToObject(reported, "galleryResourceId", gallery.ResourceId().c_str());
            cJSON_AddStringToObject(reported, "galleryContentVersion", gallery.ContentVersion().c_str());
            cJSON_AddNumberToObject(reported, "galleryCount", static_cast<double>(gallery.Count()));
            auto inventory = cJSON_AddArrayToObject(reported, "galleryItems");
            for (const auto& item : gallery.Items()) {
                auto row = cJSON_CreateObject();
                cJSON_AddStringToObject(row, "itemId", item.item_id.c_str());
                cJSON_AddStringToObject(row, "format", item.format.c_str());
                cJSON_AddStringToObject(row, "sha256", item.sha256.c_str());
                cJSON_AddNumberToObject(row, "sizeBytes", static_cast<double>(item.bytes));
                cJSON_AddItemToArray(inventory, row);
            }
        }
        if (succeeded && strcmp(command->valuestring, "applyWatchFace") == 0) {
            auto& watch_face = WatchFaceStore::GetInstance();
            cJSON_AddStringToObject(reported, "watchFaceResourceId", watch_face.ResourceId().c_str());
            cJSON_AddStringToObject(reported, "watchFaceContentVersion", watch_face.ContentVersion().c_str());
            cJSON_AddStringToObject(reported, "watchFaceStatus", "APPLIED");
        }
        if (!deleted_gallery_item_id.empty()) {
            cJSON_AddStringToObject(reported, "deletedGalleryItemId", deleted_gallery_item_id.c_str());
        }
        cJSON_AddItemToObject(result, "reported", reported);
    }
    auto text = cJSON_PrintUnformatted(response);
    if (text != nullptr) {
        if (management_client_ != nullptr && management_client_->IsConnected()) {
            management_client_->Send(text);
        } else {
            protocol_->SendDeviceMessage(text);
        }
        cJSON_free(text);
    }
    cJSON_Delete(response);
    if (succeeded && command_changes_telemetry) {
        ReportDeviceUplink("telemetry");
    }
    if (succeeded && voice_session_refresh_required) {
        Schedule([this]() { RefreshVoiceSessionAfterRoleChange(); });
    }
    if (succeeded && strcmp(command->valuestring, "checkOta") == 0) {
        Schedule([this]() {
            ota_ = std::make_unique<Ota>();
            if (ota_->CheckVersion() != ESP_OK) {
                ESP_LOGW(TAG, "Manual OTA check failed");
                return;
            }
            if (ota_->HasNewVersion()) {
                UpgradeFirmware(ota_->GetFirmwareUrl(), ota_->GetFirmwareVersion());
            }
        });
    }
    if (succeeded && strcmp(command->valuestring, "unbind") == 0) {
        ESP_LOGI(TAG, "unbind ACK sent, clearing Wi-Fi and rebooting into provisioning");
        ReportDeviceUplink("event", "device.offline");
        Schedule([]() {
            vTaskDelay(pdMS_TO_TICKS(800));
            // BLE cannot be re-created reliably after the active audio/network stack
            // has fragmented internal SRAM. Persist the pairing boot flag after the
            // explicit unbind wipe, then restart into BLE before those stacks exist.
            SsidManager::GetInstance().Clear();
            {
                Settings wifi_settings("wifi", true);
                wifi_settings.EraseAll();
                wifi_settings.SetBool("pair_pending", true);
            }
            RoleVisualStore::GetInstance().Clear();
            WifiManager::GetInstance().StopStation();
            Application::GetInstance().Reboot();
        });
    }
    if (succeeded && strcmp(command->valuestring, "factoryReset") == 0) {
        ESP_LOGI(TAG, "factoryReset ACK sent, wiping wifi after flush");
        ReportDeviceUplink("event", "device.offline");
        Schedule([this]() {
            vTaskDelay(pdMS_TO_TICKS(2500));
            FactoryReset::Sync(CONFIG_YDP_ACTIVATION_BASE_URL);
            CompleteFactoryResetNetwork();
        });
    }
}

void Application::CompleteFactoryResetNetwork() {
    // SUPERSEDED may have cancelled the old journal without touching the current network.
    if (!FactoryReset::Pending()) return;
    if (!FactoryReset::EraseNamespacesAndPairing()) {
        ESP_LOGW(TAG, "Network cleanup failed; retaining reset marker for next boot");
        Reboot();
        return;
    }
    // Only clear RAM/stop the station after the checked persistent wipe of this binding.
    SsidManager::GetInstance().ReplaceSsidList({}, false);
    WifiManager::GetInstance().StopStation();
    if (!FactoryReset::MarkNetworkCleared()) {
        ESP_LOGW(TAG, "Network cleared; reset marker retained for next boot");
    }
    Reboot();
}

void Application::RequestFactoryReset() {
    Schedule([this]() {
        char reset_id[48];
        snprintf(reset_id, sizeof(reset_id), "device-%08lx%08lx%08lx%08lx",
                 static_cast<unsigned long>(esp_random()), static_cast<unsigned long>(esp_random()),
                 static_cast<unsigned long>(esp_random()), static_cast<unsigned long>(esp_random()));
        if (!FactoryReset::Begin(reset_id, "DEVICE")) {
            Board::GetInstance().GetDisplay()->ShowNotification("系统还原无法开始，请先连接账号");
            return;
        }
        FactoryReset::Sync(CONFIG_YDP_ACTIVATION_BASE_URL);
        if (!FactoryReset::Pending()) {
            Board::GetInstance().GetDisplay()->ShowNotification("系统还原任务已失效");
            return;
        }
        if (!FactoryReset::Cleanup()) {
            FactoryReset::Sync(CONFIG_YDP_ACTIVATION_BASE_URL);
            Board::GetInstance().GetDisplay()->ShowNotification("系统还原失败，请重启后重试");
            return;
        }
        ReportDeviceUplink("event", "device.offline");
        vTaskDelay(pdMS_TO_TICKS(2500));
        FactoryReset::Sync(CONFIG_YDP_ACTIVATION_BASE_URL);
        CompleteFactoryResetNetwork();
    });
}

void Application::RefreshVoiceSessionAfterRoleChange() {
    if (protocol_ == nullptr || !protocol_->IsAudioChannelOpened()) {
        return;
    }
    const auto state = GetDeviceState();
    const bool resume_listening = state == kDeviceStateListening || state == kDeviceStateSpeaking;
    ESP_LOGI(TAG, "Refreshing voice session for committed role");
    if (state == kDeviceStateSpeaking) {
        AbortSpeaking(kAbortReasonNone);
        audio_service_.ResetDecoder();
    }
    refreshing_role_voice_.store(true);
    protocol_->CloseAudioChannel(false);
    if (!protocol_->OpenAudioChannel()) {
        refreshing_role_voice_.store(false);
        SetDeviceState(kDeviceStateIdle);
        audio_service_.EnableWakeWordDetection(!music_player_visible_.load());
        ESP_LOGW(TAG, "Role voice session refresh failed; wait for next wake retry");
        return;
    }
    if (resume_listening && voice_session_active_.load()) {
        protocol_->SendStartListening(GetDefaultListeningMode());
        SetListeningMode(GetDefaultListeningMode());
    }
    ESP_LOGI(TAG, "Role voice session refreshed");
}

bool Application::ReportPairingReceipt() {
#ifdef CONFIG_USE_YGSOUL_BLE_WIFI_PROVISIONING
    const auto pairing_session_id = YgSoulBleProvisioning::GetInstance().GetPairingSessionId();
    if (pairing_session_id.empty()) return true;
    if (management_client_ == nullptr || !management_client_->IsConnected()) return false;

    auto response = cJSON_CreateObject();
    auto payload = cJSON_AddObjectToObject(response, "payload");
    auto reported = cJSON_AddObjectToObject(payload, "reported");
    cJSON_AddStringToObject(response, "type", "custom");
    const auto request_id = std::string("pairing-") + std::to_string(esp_timer_get_time());
    cJSON_AddStringToObject(payload, "requestId", request_id.c_str());
    cJSON_AddStringToObject(payload, "reportType", "event");
    cJSON_AddStringToObject(payload, "eventType", "device.connected");
    cJSON_AddStringToObject(payload, "status", "SUCCEEDED");
    cJSON_AddStringToObject(reported, "pairingSessionId", pairing_session_id.c_str());
    auto text = cJSON_PrintUnformatted(response);
    const bool sent = text != nullptr && management_client_->Send(text);
    cJSON_free(text);
    cJSON_Delete(response);
    return sent;
#else
    return true;
#endif
}

void Application::ReportDeviceUplink(const char* report_type, const char* event_type,
                                     const char* gallery_item_id) {
    if (protocol_ == nullptr || report_type == nullptr) {
        return;
    }
    auto response = cJSON_CreateObject();
    auto payload = cJSON_AddObjectToObject(response, "payload");
    cJSON_AddStringToObject(response, "type", "custom");
    auto request_id = std::string("report-") + std::to_string(esp_timer_get_time());
    cJSON_AddStringToObject(payload, "requestId", request_id.c_str());
    cJSON_AddStringToObject(payload, "reportType", report_type);
    cJSON_AddStringToObject(payload, "status", "SUCCEEDED");
    if (event_type != nullptr) {
        cJSON_AddStringToObject(payload, "eventType", event_type);
    }
    auto reported = cJSON_Parse(Board::GetInstance().GetDeviceStatusJson().c_str());
    if (reported != nullptr) {
        if (gallery_item_id != nullptr && gallery_item_id[0] != '\0') {
            cJSON_AddStringToObject(reported, "deletedGalleryItemId", gallery_item_id);
            auto& gallery = GalleryStore::GetInstance();
            cJSON_AddNumberToObject(reported, "galleryCount", static_cast<double>(gallery.Count()));
            auto inventory = cJSON_AddArrayToObject(reported, "galleryItems");
            for (const auto& item : gallery.Items()) {
                auto row = cJSON_CreateObject();
                cJSON_AddStringToObject(row, "itemId", item.item_id.c_str());
                cJSON_AddStringToObject(row, "format", item.format.c_str());
                cJSON_AddStringToObject(row, "sha256", item.sha256.c_str());
                cJSON_AddNumberToObject(row, "sizeBytes", static_cast<double>(item.bytes));
                cJSON_AddItemToArray(inventory, row);
            }
        }
        cJSON_AddItemToObject(payload, "reported", reported);
    }
    auto text = cJSON_PrintUnformatted(response);
    if (text != nullptr) {
        if (management_client_ != nullptr && management_client_->IsConnected()) {
            management_client_->Send(text);
        } else {
            protocol_->SendDeviceMessage(text);
        }
        cJSON_free(text);
    }
    cJSON_Delete(response);
}

void Application::ReportDeviceTelemetry() {
    ESP_LOGI(TAG, "Reporting telemetry after local control");
    ReportDeviceUplink("telemetry");
}

void Application::ReportGalleryItemDeleted(const std::string& item_id) {
    ReportDeviceUplink("event", "gallery.item.deleted", item_id.c_str());
}

void Application::ShowActivationCode(const std::string& code, const std::string& message) {
    struct digit_sound {
        char digit;
        const std::string_view& sound;
    };
    static const std::array<digit_sound, 10> digit_sounds{{
        digit_sound{'0', Lang::Sounds::OGG_0},
        digit_sound{'1', Lang::Sounds::OGG_1},
        digit_sound{'2', Lang::Sounds::OGG_2},
        digit_sound{'3', Lang::Sounds::OGG_3},
        digit_sound{'4', Lang::Sounds::OGG_4},
        digit_sound{'5', Lang::Sounds::OGG_5},
        digit_sound{'6', Lang::Sounds::OGG_6},
        digit_sound{'7', Lang::Sounds::OGG_7},
        digit_sound{'8', Lang::Sounds::OGG_8},
        digit_sound{'9', Lang::Sounds::OGG_9}
    }};

    // This sentence uses 9KB of SRAM, so we need to wait for it to finish
    Alert(Lang::Strings::ACTIVATION, message.c_str(), "link", Lang::Sounds::OGG_ACTIVATION);

    for (const auto& digit : code) {
        auto it = std::find_if(digit_sounds.begin(), digit_sounds.end(),
            [digit](const digit_sound& ds) { return ds.digit == digit; });
        if (it != digit_sounds.end()) {
            audio_service_.PlaySound(it->sound);
        }
    }
}

void Application::Alert(const char* status, const char* message, const char* emotion, const std::string_view& sound) {
    ESP_LOGW(TAG, "Alert [%s] %s: %s", emotion, status, message);
    auto display = Board::GetInstance().GetDisplay();
    display->SetStatus(status);
    display->SetEmotion(emotion);
    display->SetChatMessage("system", message);
    if (!sound.empty()) {
        audio_service_.PlaySound(sound);
    }
}

void Application::DismissAlert() {
    if (GetDeviceState() == kDeviceStateIdle) {
        auto display = Board::GetInstance().GetDisplay();
        display->SetStatus(Lang::Strings::STANDBY);
        display->SetEmotion("neutral");
        display->SetChatMessage("system", "");
    }
}

void Application::ToggleChatState() {
    xEventGroupSetBits(event_group_, MAIN_EVENT_TOGGLE_CHAT);
}

void Application::SetMusicPlayerVisible(bool visible) {
    if (music_player_visible_.exchange(visible) == visible) return;
    if (visible) voice_session_active_ = false;
    // 播放器不接受唤醒词，暂停检测计算；离开播放器后恢复待命唤醒。
    if (visible || GetDeviceState() == kDeviceStateIdle) {
        audio_service_.EnableWakeWordDetection(!visible);
    }
    // 页面切换不消费上一页面遗留的唤醒词事件，也不主动启动聆听。
    xEventGroupClearBits(event_group_, MAIN_EVENT_WAKE_WORD_DETECTED);
}

void Application::StartListening() {
    xEventGroupSetBits(event_group_, MAIN_EVENT_START_LISTENING);
}

void Application::StopListening() {
    xEventGroupSetBits(event_group_, MAIN_EVENT_STOP_LISTENING);
}

void Application::FencePhysicalReply() {
    if (protocol_ != nullptr && protocol_->IsAudioChannelOpened()) {
        ++physical_reply_fences_;
        // 复用服务端现有 ping/pong：回包之前拒绝被取消轮次的迟到识别与播报。
        if (!protocol_->SendDeviceMessage("{\"type\":\"ping\"}")) --physical_reply_fences_;
    }
}

void Application::AcceptPhysicalReplyFence() {
    auto pending = physical_reply_fences_.load();
    while (pending != 0 && !physical_reply_fences_.compare_exchange_weak(pending, pending - 1)) {}
    if (pending == 1) physical_reply_blocked_ = false;
}

bool Application::IsPhysicalInputBlocked() const {
    return physical_buttons_blocked_.load() || GetDeviceState() == kDeviceStateUpgrading ||
        FactoryReset::Pending() || RoleAnimationStore::GetInstance().IsCommitting() || ContentStorage::GetInstance().TransferCommitting();
}

void Application::HandlePhysicalButton(YGSoulButtonAction action) {
    const auto sampled_state = GetDeviceState();
    const bool blocked = IsPhysicalInputBlocked();
    const bool cancel_connect = !blocked && sampled_state == kDeviceStateConnecting && action == YGSoulButtonAction::BootClick;
    if (cancel_connect) {
        physical_connect_cancelled_ = true;
        voice_session_active_ = false;
    }
    const int64_t sampled_at = esp_timer_get_time();
    Schedule([this, action, sampled_at, sampled_state, blocked, cancel_connect]() {
        // 长时间占用主任务的下载或初始化期间，不补执行过期短按。
        const bool startup_hold = (sampled_state == kDeviceStateStarting || sampled_state == kDeviceStateActivating) &&
            (action == YGSoulButtonAction::Pairing || action == YGSoulButtonAction::Restart);
        if (cancel_connect) {
            EnterStandby();
            return;
        }
        if (blocked || (!startup_hold && esp_timer_get_time() - sampled_at > 500000)) {
            if ((action == YGSoulButtonAction::PowerClick ||
                 action == YGSoulButtonAction::BlockedPowerClick) &&
                (blocked || Board::GetInstance().IsScreenOff())) Board::GetInstance().WakeScreen();
            Board::GetInstance().GetDisplay()->ShowNotification("系统忙，请稍后重试");
            return;
        }
        DispatchPhysicalButton(action);
    });
}

void Application::DispatchPhysicalButton(YGSoulButtonAction action) {
    auto& board = Board::GetInstance();
    auto display = board.GetDisplay();
    const auto state = GetDeviceState();
    if (action == YGSoulButtonAction::Blocked || action == YGSoulButtonAction::BlockedPowerClick) {
        if (action == YGSoulButtonAction::BlockedPowerClick) board.WakeScreen();
        display->ShowNotification("系统忙，请稍后重试"); return;
    }
    const bool hint = action == YGSoulButtonAction::PairingHint ||
        action == YGSoulButtonAction::StandbyHint || action == YGSoulButtonAction::RestartHint;
    if (FactoryReset::Pending() || state == kDeviceStateUpgrading || RoleAnimationStore::GetInstance().IsCommitting() || ContentStorage::GetInstance().TransferCommitting()) {
        if (action == YGSoulButtonAction::PowerClick) board.WakeScreen();
        display->ShowNotification("正在保存或升级，请稍后重试");
        return;
    }
    if (hint) {
        board.WakeScreen();
        display->ShowNotification(action == YGSoulButtonAction::PairingHint ? "松开按键进入配网" :
            action == YGSoulButtonAction::StandbyHint ? "松手进入待命省电，继续按至7秒关机" : "松开两键重启");
        return;
    }
    const bool system = action == YGSoulButtonAction::Pairing || action == YGSoulButtonAction::Restart || action == YGSoulButtonAction::PowerOff;
    if ((state == kDeviceStateUnknown || state == kDeviceStateStarting || state == kDeviceStateActivating || state == kDeviceStateFatalError) && !system) return;
    const bool power_short = action == YGSoulButtonAction::PowerClick || action == YGSoulButtonAction::PowerDouble;
    if (board.IsScreenOff() && (power_short || action == YGSoulButtonAction::BootClick)) {
        const bool wake_only = power_short || display->IsMusicPlayerPage();
        board.WakeScreen();
        if (wake_only) return;
    }
    if (board.IsInWifiConfigMode()) {
        if (action == YGSoulButtonAction::BootClick || action == YGSoulButtonAction::BootDouble || action == YGSoulButtonAction::Pairing) {
            board.WakeScreen(); display->ShowNotification("正在配网，请使用当前配网页面"); return;
        }
        if (action == YGSoulButtonAction::PowerClick) { board.ToggleScreen(); return; }
        if (action == YGSoulButtonAction::PowerDouble) { board.ExitWifiConfigMode(); return; }
    }
    if ((action == YGSoulButtonAction::Pairing || action == YGSoulButtonAction::Restart) && !board.ArePhysicalButtonsReleased()) {
        display->ShowNotification("请先松开两键，再重试"); return;
    }
    if ((system || action == YGSoulButtonAction::Standby) &&
        (!ContentStorage::GetInstance().CancelTransfer() || !RoleAnimationStore::GetInstance().CancelForSystemTransition())) {
        display->ShowNotification("正在结束资源写入，请稍后重试"); return;
    }
    auto stop = [&]() {
        if (state == kDeviceStateSpeaking || state == kDeviceStateListening || awaiting_reply_) AbortSpeaking(kAbortReasonNone);
        ++physical_reply_generation_;
        physical_reply_blocked_ = true;
        audio_service_.ResetDecoder();
        awaiting_reply_ = false;
        EnterStandby();
        FencePhysicalReply();
    };
    ESP_LOGI(TAG, "Physical button action=%d state=%d", static_cast<int>(action), static_cast<int>(state));
    switch (action) {
        case YGSoulButtonAction::BootClick:
            if (display->IsPhysicalMenuPage()) {
                stop(); display->NavigatePhysical(YGSoulNavigation::Chat); EnterConversationListening(nullptr);
            } else if (state == kDeviceStateSpeaking || awaiting_reply_) {
                stop(); EnterConversationListening(nullptr);
            } else if (state == kDeviceStateListening || state == kDeviceStateConnecting) {
                stop();
            } else if (state == kDeviceStateIdle) {
                if (physical_reply_fences_.load() == 0) physical_reply_blocked_ = false;
                EnterConversationListening(nullptr);
            }
            break;
        case YGSoulButtonAction::BootDouble:
            stop(); board.WakeScreen(); display->NavigatePhysical(YGSoulNavigation::Menu); break;
        case YGSoulButtonAction::PowerClick:
            if (display->ClosePhysicalPopup()) break;
            if (display->IsPhysicalMenuPage()) {
                display->NavigatePhysical(YGSoulNavigation::Back);
                if (!display->IsPhysicalMenuPage()) stop();
            } else board.ToggleScreen();
            break;
        case YGSoulButtonAction::PowerDouble:
            stop(); display->NavigatePhysical(YGSoulNavigation::Chat); board.WakeScreen(); break;
        case YGSoulButtonAction::Standby:
            stop(); display->NavigatePhysical(YGSoulNavigation::Chat); board.StandbyScreen(); break;
        case YGSoulButtonAction::Pairing:
            stop(); display->NavigatePhysical(YGSoulNavigation::Chat); board.WakeScreen(); board.EnterWifiConfigMode(); break;
        case YGSoulButtonAction::PowerOff:
            stop(); display->NavigatePhysical(YGSoulNavigation::Chat); board.PowerOffForButton(); break;
        case YGSoulButtonAction::Restart:
            stop(); display->NavigatePhysical(YGSoulNavigation::Chat); Reboot(); break;
        default: break;
    }
}

void Application::HandleToggleChatEvent() {
    auto state = GetDeviceState();

#ifdef CONFIG_USE_YGSOUL_BLE_WIFI_PROVISIONING
    if (state == kDeviceStateWifiConfiguring) {
        return;
    }
#endif

    if (state == kDeviceStateActivating) {
        SetDeviceState(kDeviceStateIdle);
        return;
    } else if (state == kDeviceStateWifiConfiguring) {
        audio_service_.EnableAudioTesting(true);
        SetDeviceState(kDeviceStateAudioTesting);
        return;
    } else if (state == kDeviceStateAudioTesting) {
        audio_service_.EnableAudioTesting(false);
        SetDeviceState(kDeviceStateWifiConfiguring);
        return;
    }

    if (!protocol_) {
        ESP_LOGW(TAG, "Protocol not ready, start activation");
        StartActivationIfNeeded();
        return;
    }

    if (state == kDeviceStateIdle) {
        ESP_LOGI(TAG, "BOOT starts conversation from standby");
        EnterConversationListening("在呢，可以正常实时拾音对话！");
        return;
    }
    if (state == kDeviceStateListening || state == kDeviceStateSpeaking || state == kDeviceStateConnecting) {
        AbortSpeaking(kAbortReasonNone);
        EnterStandby();
    }
}

void Application::ContinueOpenAudioChannel(ListeningMode mode) {
    if (!voice_session_active_.load() || music_player_visible_.load()) return;
    // Check state again in case it was changed during scheduling
    if (GetDeviceState() != kDeviceStateConnecting) {
        return;
    }

    if (!protocol_->IsAudioChannelOpened()) {
        if (!protocol_->OpenAudioChannel()) {
            return;
        }
    }

    SetListeningMode(mode);
}

void Application::HandleStartListeningEvent() {
    if (music_player_visible_.load()) return;
    auto state = GetDeviceState();

    if (state == kDeviceStateActivating) {
        SetDeviceState(kDeviceStateIdle);
        return;
    } else if (state == kDeviceStateWifiConfiguring) {
        audio_service_.EnableAudioTesting(true);
        SetDeviceState(kDeviceStateAudioTesting);
        return;
    }

    if (!protocol_) {
        ESP_LOGE(TAG, "Protocol not initialized");
        return;
    }

    if (state == kDeviceStateIdle) {
        physical_connect_cancelled_ = false;
        voice_session_active_ = true;
        if (!protocol_->IsAudioChannelOpened()) {
            SetDeviceState(kDeviceStateConnecting);
            // Schedule to let the state change be processed first (UI update)
            Schedule([this]() {
                ContinueOpenAudioChannel(kListeningModeManualStop);
            });
            return;
        }
        SetListeningMode(kListeningModeManualStop);
    } else if (state == kDeviceStateSpeaking) {
        AbortSpeaking(kAbortReasonNone);
        SetListeningMode(kListeningModeManualStop);
    }
}

void Application::HandleStopListeningEvent() {
    auto state = GetDeviceState();

    if (state == kDeviceStateAudioTesting) {
        audio_service_.EnableAudioTesting(false);
        SetDeviceState(kDeviceStateWifiConfiguring);
        return;
    } else if (state == kDeviceStateListening) {
        if (protocol_) {
            protocol_->SendStopListening();
        }
        SetDeviceState(kDeviceStateIdle);
    }
}

void Application::HandleWakeWordDetectedEvent() {
    if (GetDeviceState() == kDeviceStateIdle && physical_reply_fences_.load() == 0) physical_reply_blocked_ = false;
    if (music_player_visible_.load()) {
        return;
    }
    if (!protocol_) {
        return;
    }

    auto state = GetDeviceState();
    auto wake_word = audio_service_.GetLastWakeWord();
    ESP_LOGI(TAG, "Wake word detected: %s (state: %d)", wake_word.c_str(), (int)state);

    if (state == kDeviceStateWifiConfiguring) {
        ESP_LOGI(TAG, "Wake word in pairing, listen for 结束配网");
        ListenForPairingCommand();
        return;
    }

    if (IsVoiceDismissCommand(wake_word.c_str())) {
        EnterVoiceDismissed();
        return;
    }

    if (state == kDeviceStateIdle) {
        physical_connect_cancelled_ = false;
        voice_session_active_ = true;
        // CRITICAL-RUNTIME-CONTRACT: retained standby WebSocket skips Connecting
        // and enters listening in this turn. Do not insert a reconnect here.
        voice_dismissed_ = false;
        Board::GetInstance().SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
        audio_service_.EncodeWakeWord();
        auto detected = audio_service_.GetLastWakeWord();
        if (!protocol_->IsAudioChannelOpened()) {
            SetDeviceState(kDeviceStateConnecting);
            Schedule([this, detected]() {
                ContinueWakeWordInvoke(detected);
            });
            return;
        }
        voice_dismissed_ = false;
        play_popup_on_listening_ = true;
        protocol_->SendWakeWordDetected(detected);
        SetListeningMode(GetDefaultListeningMode());
        return;
    }

    if (state == kDeviceStateSpeaking || state == kDeviceStateListening) {
        AbortSpeaking(kAbortReasonWakeWordDetected);
        // Clear send queue to avoid sending residues to server
        while (audio_service_.PopPacketFromSendQueue());

        if (state == kDeviceStateListening) {
            protocol_->SendStartListening(GetDefaultListeningMode());
            audio_service_.ResetDecoder();
            audio_service_.PlaySound(Lang::Sounds::OGG_POPUP);
            // Re-enable wake word detection as it was stopped by the detection itself
            audio_service_.EnableWakeWordDetection(!music_player_visible_.load());
        } else {
            // Play popup sound and start listening again
            play_popup_on_listening_ = true;
            SetListeningMode(GetDefaultListeningMode());
        }
    } else if (state == kDeviceStateActivating) {
        // Restart the activation check if the wake word is detected during activation
        SetDeviceState(kDeviceStateIdle);
    }
}

void Application::ContinueWakeWordInvoke(const std::string& wake_word) {
    if (!voice_session_active_.load() || music_player_visible_.load()) return;
    // Check state again in case it was changed during scheduling
    if (GetDeviceState() != kDeviceStateConnecting) {
        return;
    }

    if (!protocol_->IsAudioChannelOpened()) {
        if (!protocol_->OpenAudioChannel()) {
            audio_service_.EnableWakeWordDetection(!music_player_visible_.load());
            return;
        }
    }

    ESP_LOGI(TAG, "Wake word detected: %s", wake_word.c_str());
#if CONFIG_SEND_WAKE_WORD_DATA
    // Encode and send the wake word data to the server
    while (auto packet = audio_service_.PopWakeWordPacket()) {
        protocol_->SendAudio(std::move(packet));
    }
    // Set the chat state to wake word detected
    protocol_->SendWakeWordDetected(wake_word);

    // Set flag to play popup sound after state changes to listening
    play_popup_on_listening_ = true;
    SetListeningMode(GetDefaultListeningMode());
#else
    // Set flag to play popup sound after state changes to listening
    // (PlaySound here would be cleared by ResetDecoder in EnableVoiceProcessing)
    play_popup_on_listening_ = true;
    SetListeningMode(GetDefaultListeningMode());
#endif
}

void Application::HandleStateChangedEvent() {
    DeviceState new_state = state_machine_.GetState();
    clock_ticks_ = 0;

    auto& board = Board::GetInstance();
    auto display = board.GetDisplay();
    auto led = board.GetLed();
    led->OnStateChanged();

    switch (new_state) {
        case kDeviceStateUnknown:
        case kDeviceStateIdle:
            if (!RoleAnimationStore::GetInstance().Show("idle")) RoleAnimationStore::GetInstance().Restore();
            display->SetStatus(Lang::Strings::STANDBY);
            display->ClearChatMessages();  // Clear messages first
            display->SetEmotion("neutral"); // Then set emotion (wechat mode checks child count)
            audio_service_.EnableVoiceProcessing(false);
            audio_service_.EnableWakeWordDetection(!music_player_visible_.load());
            break;
        case kDeviceStateConnecting:
            RoleAnimationStore::GetInstance().Restore();
            display->SetStatus(Lang::Strings::CONNECTING);
            display->SetEmotion("neutral");
            display->SetChatMessage("system", "");
            break;
        case kDeviceStateListening:
            display->SetStatus(Lang::Strings::LISTENING);
            if (!RoleAnimationStore::GetInstance().Show("listening")) display->SetEmotion("neutral");

            // Make sure the audio processor is running
            if (play_popup_on_listening_ || !audio_service_.IsAudioProcessorRunning()) {
                // For auto mode, wait for playback queue to be empty before enabling voice processing
                // This prevents audio truncation when STOP arrives late due to network jitter
                if (listening_mode_ == kListeningModeAutoStop) {
                    audio_service_.WaitForPlaybackQueueEmpty();
                }

                // Send the start listening command
                protocol_->SendStartListening(listening_mode_);
                audio_service_.EnableVoiceProcessing(true);
            }

#ifdef CONFIG_WAKE_WORD_DETECTION_IN_LISTENING
            // Enable wake word detection in listening mode (configured via Kconfig)
            audio_service_.EnableWakeWordDetection(audio_service_.IsAfeWakeWord());
#else
            // Disable wake word detection in listening mode
            audio_service_.EnableWakeWordDetection(false);
#endif

            // Play popup sound after ResetDecoder (in EnableVoiceProcessing) has been called
            if (play_popup_on_listening_) {
                play_popup_on_listening_ = false;
                audio_service_.PlaySound(Lang::Sounds::OGG_POPUP);
            }
            break;
        case kDeviceStateSpeaking:
            display->SetStatus(Lang::Strings::SPEAKING);
            RoleAnimationStore::GetInstance().Show("speaking");

            if (listening_mode_ != kListeningModeRealtime) {
                audio_service_.EnableVoiceProcessing(false);
                // Only AFE wake word can be detected in speaking mode
                audio_service_.EnableWakeWordDetection(audio_service_.IsAfeWakeWord());
            }
            audio_service_.ResetDecoder();
            break;
        case kDeviceStateWifiConfiguring:
            display->SetStatus(Lang::Strings::WIFI_CONFIG_MODE);
            display->SetEmotion("neutral");
            display->SetChatMessage("system", "正在启动 BLE 配网");
            audio_service_.EnableVoiceProcessing(false);
            audio_service_.EnableWakeWordDetection(false);
            break;
        default:
            // Do nothing
            break;
    }
}

void Application::Schedule(std::function<void()>&& callback) {
    {
        std::lock_guard<std::mutex> lock(mutex_);
        main_tasks_.push_back(std::move(callback));
    }
    xEventGroupSetBits(event_group_, MAIN_EVENT_SCHEDULE);
}

void Application::AbortSpeaking(AbortReason reason) {
    ESP_LOGI(TAG, "Abort speaking");
    aborted_ = true;
    if (protocol_) {
        protocol_->SendAbortSpeaking(reason);
    }
}

void Application::SetListeningMode(ListeningMode mode) {
    listening_mode_ = mode;
    SetDeviceState(kDeviceStateListening);
}

ListeningMode Application::GetDefaultListeningMode() const {
    return aec_mode_ == kAecOff ? kListeningModeAutoStop : kListeningModeRealtime;
}

bool Application::IsVoiceDismissCommand(const char* text) {
    if (text == nullptr || text[0] == '\0') {
        return false;
    }
    std::string value(text);
    return value.find("退下") != std::string::npos || value.find("关机") != std::string::npos;
}

bool Application::HandleWifiConfigVoiceCommand(const char* text) {
    if (text == nullptr || text[0] == '\0') {
        return false;
    }
    if (Board::GetInstance().GetBoardType() != std::string("wifi")) {
        return false;
    }
    std::string value(text);
    if (value.find("结束配网") != std::string::npos || value.find("退出配网") != std::string::npos) {
        ESP_LOGI(TAG, "Voice command: exit wifi config immediately");
        AbortSpeaking(kAbortReasonNone);
        Schedule([]() {
            static_cast<WifiBoard&>(Board::GetInstance()).ExitWifiConfigMode();
        });
        return true;
    }
    if (value.find("进入配网") != std::string::npos || value.find("打开配网") != std::string::npos) {
        ESP_LOGI(TAG, "Voice command: enter wifi config");
        AbortSpeaking(kAbortReasonNone);
        Schedule([]() {
            static_cast<WifiBoard&>(Board::GetInstance()).EnterWifiConfigMode();
        });
        return true;
    }
    return false;
}

void Application::SpeakPrompt(const char* text) {
    if (text == nullptr || text[0] == '\0') {
        return;
    }
    auto display = Board::GetInstance().GetDisplay();
    display->SetChatMessage("assistant", text);
    if (protocol_ != nullptr) {
        protocol_->SendSpeakRequest(text);
    }
}

void Application::StartActivationIfNeeded() {
    if (activation_task_handle_ != nullptr) {
        ESP_LOGW(TAG, "Activation task already running");
        return;
    }
    xTaskCreate([](void* arg) {
        Application* app = static_cast<Application*>(arg);
        app->ActivationTask();
        app->activation_task_handle_ = nullptr;
        vTaskDelete(NULL);
    }, "activation", 4096 * 2, this, 2, &activation_task_handle_);
}

void Application::EnterConversationListening(const char* prompt) {
    physical_connect_cancelled_ = false;
    voice_session_active_ = true;
    voice_dismissed_ = false;
    auto& board = Board::GetInstance();
    board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
    if (protocol_ == nullptr) {
        ESP_LOGW(TAG, "Chat protocol missing after wifi join, restart activation");
        StartActivationIfNeeded();
        return;
    }
    if (!protocol_->IsAudioChannelOpened()) {
        SetDeviceState(kDeviceStateConnecting);
        if (!protocol_->OpenAudioChannel()) {
            ESP_LOGW(TAG, "Open audio channel failed, wait for wake word");
            SetDeviceState(kDeviceStateIdle);
            audio_service_.EnableWakeWordDetection(!music_player_visible_.load());
            return;
        }
    }
    if (!voice_session_active_.load() || physical_connect_cancelled_.load()) {
        EnterStandby(); return;
    }
    SetListeningMode(GetDefaultListeningMode());
    SpeakPrompt(prompt);
}

void Application::EnterStandby() {
    ESP_LOGI(TAG, "Enter standby, wake word only");
    voice_dismissed_ = true;
    if (protocol_ != nullptr) {
        // CRITICAL-RUNTIME-CONTRACT: standby/super-power-save changes only audio and
        // display state. Never close the WebSocket here: wake word must resume directly.
        protocol_->SendStopListening();
    }
    SetDeviceState(kDeviceStateIdle);
    auto& board = Board::GetInstance();
    board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER);
    audio_service_.EnableVoiceProcessing(false);
    audio_service_.EnableWakeWordDetection(!music_player_visible_.load());
}

bool Application::EnterVoiceStandby() {
    if (IsPhysicalInputBlocked()) return false;
    AbortSpeaking(kAbortReasonNone);
    ++physical_reply_generation_;
    physical_reply_blocked_ = true;
    audio_service_.ResetDecoder();
    voice_session_active_ = false;
    awaiting_reply_ = false;
    EnterStandby();
    FencePhysicalReply();
    return GetDeviceState() == kDeviceStateIdle;
}

void Application::EnterVoiceDismissed() {
    // Keep the audio channel alive until and after acknowledgement TTS; EnterStandby()
    // intentionally preserves the WebSocket for direct wake-word resume.
    ESP_LOGI(TAG, "Voice dismissed, wait for acknowledgement TTS");
    voice_dismissed_ = true;
    RoleAnimationStore::GetInstance().Show("faint");
}

void Application::ListenForPairingCommand() {
    if (protocol_ == nullptr) {
        return;
    }
    if (!protocol_->IsAudioChannelOpened()) {
        if (!protocol_->OpenAudioChannel()) {
            ESP_LOGW(TAG, "Pairing listen skipped, audio channel unavailable");
            return;
        }
    }
    protocol_->SendStartListening(GetDefaultListeningMode());
    audio_service_.EnableVoiceProcessing(true);
    audio_service_.EnableWakeWordDetection(!music_player_visible_.load());
}

void Application::Reboot() {
    ESP_LOGI(TAG, "Rebooting...");
    // Disconnect the audio channel
    if (protocol_ && protocol_->IsAudioChannelOpened()) {
        protocol_->CloseAudioChannel();
    }
    protocol_.reset();
    audio_service_.Stop();

    vTaskDelay(pdMS_TO_TICKS(1000));
    esp_restart();
}

bool Application::UpgradeFirmware(const std::string& url, const std::string& version) {
    auto& board = Board::GetInstance();
    auto display = board.GetDisplay();

    std::string upgrade_url = url;
    std::string version_info = version.empty() ? "(Manual upgrade)" : version;

    // Close audio channel if it's open
    if (protocol_ && protocol_->IsAudioChannelOpened()) {
        ESP_LOGI(TAG, "Closing audio channel before firmware upgrade");
        protocol_->CloseAudioChannel();
    }
    ESP_LOGI(TAG, "Starting firmware upgrade from URL: %s", upgrade_url.c_str());

    Alert(Lang::Strings::OTA_UPGRADE, Lang::Strings::UPGRADING, "download", Lang::Sounds::OGG_UPGRADE);
    vTaskDelay(pdMS_TO_TICKS(3000));

    SetDeviceState(kDeviceStateUpgrading);

    std::string message = std::string(Lang::Strings::NEW_VERSION) + version_info;
    display->SetChatMessage("system", message.c_str());

    board.SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);
    audio_service_.Stop();
    vTaskDelay(pdMS_TO_TICKS(1000));

    ota_->PersistPendingUpgrade();

    struct UpgradeContext {
        Application* app;
        Ota* ota;
        Display* display;
        QueueHandle_t progress_queue;
        std::atomic<bool> done{false};
        bool success = false;
        int last_progress_bucket = 0;
    } upgrade_context{this, ota_.get(), display, xQueueCreate(1, sizeof(int))};

    bool upgrade_success = false;
    if (upgrade_context.progress_queue == nullptr) {
        ESP_LOGE(TAG, "Failed to create OTA progress queue");
    } else {
        auto task_created = xTaskCreate([](void* arg) {
            auto* context = static_cast<UpgradeContext*>(arg);
            context->success = context->ota->StartUpgrade([context](int progress, size_t speed) {
                char buffer[32];
                snprintf(buffer, sizeof(buffer), "%d%% %uKB/s", progress, speed / 1024);
                context->app->Schedule([display = context->display, message = std::string(buffer)]() {
                    display->SetChatMessage("system", message.c_str());
                });

                int progress_bucket = progress / 10 * 10;
                if (progress_bucket >= 10 && progress_bucket < 100 &&
                    progress_bucket > context->last_progress_bucket) {
                    context->last_progress_bucket = progress_bucket;
                    xQueueOverwrite(context->progress_queue, &progress_bucket);
                }
            });
            context->done.store(true, std::memory_order_release);
            vTaskDelete(nullptr);
        }, "ota_download", 4096 * 2, &upgrade_context, 2, nullptr);

        if (task_created != pdPASS) {
            ESP_LOGE(TAG, "Failed to create OTA download task");
            vQueueDelete(upgrade_context.progress_queue);
        } else {
            ota_->ReportProgress("RUNNING", 1, "开始下载升级包");
            while (!upgrade_context.done.load(std::memory_order_acquire)) {
                int progress = 0;
                if (xQueueReceive(upgrade_context.progress_queue, &progress, pdMS_TO_TICKS(250)) == pdTRUE &&
                    !upgrade_context.done.load(std::memory_order_acquire)) {
                    ota_->ReportProgress("RUNNING", progress, "升级包下载中");
                }
            }
            upgrade_success = upgrade_context.success;
            vQueueDelete(upgrade_context.progress_queue);
        }
    }

    if (!upgrade_success) {
        // Upgrade failed, restart audio service and continue running
        ESP_LOGE(TAG, "Firmware upgrade failed, restarting audio service and continuing operation...");
        ota_->ReportProgress("FAILED", 0, "下载、校验或写入升级包失败");
        audio_service_.Start(); // Restart audio service
        board.SetPowerSaveLevel(PowerSaveLevel::LOW_POWER); // Restore power save level
        SetDeviceState(kDeviceStateIdle);
        Alert(Lang::Strings::ERROR, Lang::Strings::UPGRADE_FAILED, "circle_xmark", Lang::Sounds::OGG_EXCLAMATION);
        vTaskDelay(pdMS_TO_TICKS(3000));
        return false;
    } else {
        // Upgrade success, reboot immediately
        ESP_LOGI(TAG, "Firmware upgrade successful, rebooting...");
        display->SetChatMessage("system", "Upgrade successful, rebooting...");
        vTaskDelay(pdMS_TO_TICKS(1000)); // Brief pause to show message
        Reboot();
        return true;
    }
}

void Application::WakeWordInvoke(const std::string& wake_word) {
    if (music_player_visible_.load() || !voice_session_active_.load()) return;
    if (!protocol_) {
        return;
    }

    auto state = GetDeviceState();

    if (state == kDeviceStateIdle) {
        audio_service_.EncodeWakeWord();

        if (!protocol_->IsAudioChannelOpened()) {
            SetDeviceState(kDeviceStateConnecting);
            // Schedule to let the state change be processed first (UI update)
            Schedule([this, wake_word]() {
                ContinueWakeWordInvoke(wake_word);
            });
            return;
        }
        // Channel already opened, continue directly
        ContinueWakeWordInvoke(wake_word);
    } else if (state == kDeviceStateSpeaking) {
        Schedule([this]() {
            AbortSpeaking(kAbortReasonNone);
        });
    } else if (state == kDeviceStateListening) {
        Schedule([this]() {
            if (protocol_) {
                protocol_->CloseAudioChannel();
            }
        });
    }
}

bool Application::CanEnterSleepMode() {
    const auto state = GetDeviceState();
    if (state == kDeviceStateListening) {
        return !audio_service_.IsVoiceDetected();
    }
    return state == kDeviceStateIdle && audio_service_.IsIdle();
}

void Application::SendMcpMessage(const std::string& payload) {
    // Always schedule to run in main task for thread safety
    Schedule([this, payload = std::move(payload)]() {
        if (protocol_) {
            protocol_->SendMcpMessage(payload);
        }
    });
}

void Application::SetAecMode(AecMode mode) {
    aec_mode_ = mode;
    Schedule([this]() {
        auto& board = Board::GetInstance();
        auto display = board.GetDisplay();
        switch (aec_mode_) {
        case kAecOff:
            audio_service_.EnableDeviceAec(false);
            display->ShowNotification(Lang::Strings::RTC_MODE_OFF);
            break;
        case kAecOnServerSide:
            audio_service_.EnableDeviceAec(false);
            display->ShowNotification(Lang::Strings::RTC_MODE_ON);
            break;
        case kAecOnDeviceSide:
            audio_service_.EnableDeviceAec(true);
            display->ShowNotification(Lang::Strings::RTC_MODE_ON);
            break;
        }

        // If the AEC mode is changed, close the audio channel
        if (protocol_ && protocol_->IsAudioChannelOpened()) {
            protocol_->CloseAudioChannel();
        }
    });
}

void Application::PlaySound(const std::string_view& sound) {
    audio_service_.PlaySound(sound);
}

void Application::ResetProtocol() {
    Schedule([this]() {
        // Close audio channel if opened
        if (protocol_ && protocol_->IsAudioChannelOpened()) {
            protocol_->CloseAudioChannel();
        }
        // Reset protocol
        protocol_.reset();
    });
}
