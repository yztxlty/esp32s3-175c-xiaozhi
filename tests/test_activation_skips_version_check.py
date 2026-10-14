import pathlib


ROOT = pathlib.Path(__file__).resolve().parents[1]


def _source():
    return (ROOT / "main/application.cc").read_text()


def _slice(source, start_marker, end_marker):
    start = source.index(start_marker)
    end = source.index(end_marker, start + 1)
    return source[start:end]


def test_pairing_activation_does_not_run_version_check_or_upgrade():
    task = _slice(_source(), "void Application::ActivationTask()", "void Application::CheckAssetsVersion()")

    assert "CheckNewVersion(" not in task
    assert "CheckAssetsVersion(" not in task
    assert "CHECKING_NEW_VERSION" not in task
    assert "HasNewVersion(" not in task
    assert "UpgradeFirmware(" not in task
    assert "ShowActivationCode(" not in task
    assert "FOUND_NEW_ASSETS" not in task
    assert "InitializeProtocol(" in task
    assert "assets.Apply(" not in task
    assert "CheckAssetsVersion(" not in task


def test_activation_only_confirms_a_rebooted_upgrade_without_polling_for_updates():
    task = _slice(_source(), "void Application::ActivationTask()", "void Application::CheckAssetsVersion()")

    assert "ota_->MarkCurrentVersionValid();" in task
    assert "ota_->ConfirmPendingUpgrade();" in task
    assert "have_local_endpoints" not in task
    assert "HasNewVersion(" not in task
    assert "GetFirmwareUrl(" not in task


def test_activation_refreshes_connection_endpoints_before_protocol_start():
    task = _slice(_source(), "void Application::ActivationTask()", "void Application::CheckAssetsVersion()")
    refresh = task.index("while (ota_->CheckVersion() != ESP_OK)")
    mark_valid = task.index("ota_->MarkCurrentVersionValid();")
    confirm = task.index("ota_->ConfirmPendingUpgrade();")
    initialize = task.index("InitializeProtocol();")

    assert refresh < mark_valid < confirm < initialize
    assert "Reuse local websocket/management endpoints" not in task


def test_activation_retries_connection_config_and_never_reports_false_success():
    task = _slice(_source(), "void Application::ActivationTask()", "void Application::CheckAssetsVersion()")

    assert "while (ota_->CheckVersion() != ESP_OK)" in task
    assert "vTaskDelay(pdMS_TO_TICKS(1000));" in task
    assert "continue with local settings" not in task
    assert task.index("while (ota_->CheckVersion() != ESP_OK)") < task.index("InitializeProtocol();")
    assert task.index("InitializeProtocol();") < task.index("MAIN_EVENT_ACTIVATION_DONE")


def test_activation_keeps_wifi_fast_until_management_receipt_channel_is_online():
    task = _slice(_source(), "void Application::ActivationTask()", "void Application::CheckAssetsVersion()")

    performance = task.index("SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE)")
    management = task.index("InitializeManagementClient();")
    receipt_sent = task.index("ReportPairingReceipt()")
    balanced = task.index("SetPowerSaveLevel(PowerSaveLevel::BALANCED)")
    ydp = task.index("YdpClient::GetInstance()")
    voice = task.index("InitializeProtocol();")
    activation_done = task.index("MAIN_EVENT_ACTIVATION_DONE")
    assert performance < management < receipt_sent < balanced < ydp < voice < activation_done


def test_management_start_failure_is_recoverable_and_never_false_succeeds():
    source = _source()
    task = _slice(source, "void Application::ActivationTask()", "void Application::CheckAssetsVersion()")
    init = _slice(source, "void Application::InitializeProtocol()", "void Application::HandleCustomMessage")
    management = (ROOT / "main/device_management_client.cc").read_text()
    header = (ROOT / "main/device_management_client.h").read_text()

    assert "bool Start();" in header
    assert "if (!management_client_->Start())" in init
    assert "management_client_.reset();" in init
    assert "while (!ReportPairingReceipt())" in task
    recovery = task[task.index("while (management_client_ == nullptr"):task.index("while (!ReportPairingReceipt())")]
    assert "ota_->CheckVersion()" in recovery
    assert "InitializeManagementClient()" in recovery
    assert "xTaskCreateWithCaps" in management
    # 管理线程读取 NVS；Flash 关闭缓存时栈仍必须可访问。
    assert "MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT" in management
    assert "MALLOC_CAP_SPIRAM" not in management
    assert "vTaskDeleteWithCaps" in management
    assert "started_ = false" in management
    assert "running_ = false" in management


def test_pairing_receipt_never_falls_back_to_the_voice_channel():
    source = _source()
    receipt = _slice(source, "bool Application::ReportPairingReceipt()", "void Application::ReportDeviceUplink")
    uplink = _slice(source, "void Application::ReportDeviceUplink", "void Application::ReportDeviceTelemetry")

    assert "pairingSessionId" in receipt
    assert "management_client_->Send" in receipt
    assert "protocol_->SendDeviceMessage" not in receipt
    assert "pairingSessionId" not in uplink


def test_app_ota_command_checks_the_just_created_task_and_starts_upgrade():
    source = _source()
    command = _slice(source, "void Application::HandleCustomMessage", "void Application::ReportDeviceUplink")

    assert 'strcmp(command->valuestring, "checkOta")' in command
    assert "ota_->CheckVersion()" in command
    assert "UpgradeFirmware(ota_->GetFirmwareUrl(), ota_->GetFirmwareVersion())" in command


def test_wifi_join_enters_chat_idle_immediately_without_initializing_gate():
    source = _source()
    connected = _slice(source, "void Application::HandleNetworkConnectedEvent()", "void Application::HandleNetworkDisconnectedEvent()")
    done = _slice(source, "void Application::HandleActivationDoneEvent()", "void Application::ActivationTask()")
    task = _slice(source, "void Application::ActivationTask()", "void Application::CheckAssetsVersion()")
    init = _slice(source, "void Application::InitializeProtocol()", "void Application::HandleCustomMessage")
    machine = (ROOT / "main/device_state_machine.cc").read_text()
    starting = _slice(machine, "case kDeviceStateStarting:", "case kDeviceStateWifiConfiguring:")
    wifi_cfg = _slice(machine, "case kDeviceStateWifiConfiguring:", "case kDeviceStateAudioTesting:")

    assert 'ReportDeviceUplink("attributes")' in connected
    assert 'ReportDeviceUplink("telemetry")' in connected
    assert "kDeviceStateActivating" not in connected
    assert "StartActivationIfNeeded" in connected
    assert "Lang::Strings::INITIALIZING" not in connected
    assert "LOADING_PROTOCOL" not in init
    # Device Auth v2 runs in ActivationTask after endpoint fetch; chat/protocol stay gated.
    assert "YdpClient" in task
    assert "EnterStandby()" in done
    assert "EnterConversationListening(" not in done
    assert "Lang::Strings::VERSION" not in done
    assert "kDeviceStateIdle" in starting


def test_missing_ota_protocol_config_defaults_to_websocket_chat():
    init = _slice(_source(), "void Application::InitializeProtocol()", "void Application::HandleCustomMessage")
    fallback = init[init.index("else {"):]

    assert "WebsocketProtocol" in fallback
    assert "MqttProtocol" not in fallback


def test_pairing_loads_packaged_models_before_network_and_activates_after_wifi_exit():
    source = _source()
    init = _slice(source, "void Application::Initialize()", "void Application::Run()")
    connected = _slice(source, "void Application::HandleNetworkConnectedEvent()", "void Application::HandleNetworkDisconnectedEvent()")

    assert "assets.Apply();" in init
    assert init.index("assets.Apply();") < init.index("board.StartNetwork();")
    assert "if (state == kDeviceStateStarting || protocol_ == nullptr)" in connected


if __name__ == "__main__":
    test_pairing_activation_does_not_run_version_check_or_upgrade()
    test_activation_only_confirms_a_rebooted_upgrade_without_polling_for_updates()
    test_activation_retries_connection_config_and_never_reports_false_success()
    test_app_ota_command_checks_the_just_created_task_and_starts_upgrade()
    test_wifi_join_enters_chat_idle_immediately_without_initializing_gate()
    test_missing_ota_protocol_config_defaults_to_websocket_chat()
    print("PASS: pairing activation skips version check")
