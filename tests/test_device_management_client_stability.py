import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_management_task_cannot_abort_the_chip():
    src = (ROOT / "main/device_management_client.cc").read_text()
    hdr = (ROOT / "main/device_management_client.h").read_text()
    assert "try" in src
    assert "catch" in src
    assert "xTaskCreate" in src
    assert "8192" in src
    assert "wss://" in src
    assert "https://" in src
    assert "void Stop()" in hdr or "void Stop();" in hdr


def test_management_reset_journal_reader_uses_internal_stack():
    # 真机离线还原：管理重连读取 NVS，外部 RAM 栈会触发 Flash cache 断言。
    source = (ROOT / "main/device_management_client.cc").read_text()
    start = source.split("bool DeviceManagementClient::Start() {", 1)[1].split("void DeviceManagementClient::Stop()", 1)[0]
    assert "FactoryReset::Pending()" in source
    allocation = start.split("xTaskCreateWithCaps(", 1)[1].split("!= pdPASS", 1)[0]
    assert "MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT" in allocation
    assert "MALLOC_CAP_SPIRAM" not in allocation
