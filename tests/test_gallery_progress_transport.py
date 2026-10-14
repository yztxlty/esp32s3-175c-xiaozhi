"""资源进度只走已认证管理通道，最终结果仍使用原命令回执。"""
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_gallery_progress_uses_management_channel_and_original_request():
    source = (ROOT / 'main/application.cc').read_text()
    handler = source[source.index('} else if (strcmp(command->valuestring, "applyGallery") == 0)'):
                     source.index('} else if (strcmp(command->valuestring, "applyWatchFace") == 0)')]
    assert 'const GalleryStore::Progress& progress' in handler
    assert '"requestId", request_id->valuestring' in handler
    assert '"status", "RUNNING"' in handler
    assert '"progressDetail"' in handler
    assert 'management_client_->Send' in handler
    assert 'protocol_->SendDeviceMessage' not in handler
    for field in ('resourceId', 'contentVersion', 'seq', 'stage', 'downloadedBytes',
                  'totalBytes', 'downloadedFiles', 'verifiedFiles', 'totalFiles', 'currentFileIndex'):
        assert f'"{field}"' in handler
    assert handler.index('GalleryStore::GetInstance().Apply') < handler.index('RefreshGallery()')
