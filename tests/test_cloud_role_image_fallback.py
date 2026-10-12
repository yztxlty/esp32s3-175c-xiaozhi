from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "main/boards/waveshare/esp32-s3-touch-amoled-1.75"

def test_no_builtin_companion_in_runtime_or_export():
    for path in (BOARD / "esp32-s3-touch-amoled-1.75.cc", ROOT / "scripts/export_ygsoul_cbin.py"):
        source = path.read_text()
        assert "ygsoul_companion_nomouth" not in source
        assert "ygsoul_mouth_" not in source
    assert not list((BOARD / "assets").rglob("ygsoul_companion*"))
    assert not list((BOARD / "assets").rglob("ygsoul_mouth*"))
