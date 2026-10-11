"""AXP2101 电源配置与软件关机适配。"""
from pathlib import Path
ROOT=Path(__file__).parents[1]
def test_pmic_hardware_fallback_and_software_power_off():
    source=(ROOT/'main/boards/waveshare/esp32-s3-touch-amoled-1.75/esp32-s3-touch-amoled-1.75.cc').read_text()
    assert 'WriteReg(0x27, 0x18)' in source
    assert 'WriteReg(0x22, 0b110)' in source
    assert 'void PowerOffForButton() override' in source
    assert 'pmic_->PowerOff()' in source
