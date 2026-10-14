#pragma once

#include <cstddef>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

struct cJSON;

class GalleryStore {
public:
    struct Item {
        std::string item_id;
        std::string path;
        std::string format;
        std::string sha256;
        size_t bytes = 0;
    };

    struct Progress {
        std::string resource_id, content_version, stage;
        size_t seq = 0, downloaded_bytes = 0, total_bytes = 0;
        size_t downloaded_files = 0, verified_files = 0, total_files = 0, current_file_index = 0;
    };
    using ProgressCallback = std::function<void(const Progress&)>;

    static GalleryStore& GetInstance();

    bool Load();
    bool Apply(const cJSON* params, const ProgressCallback& progress = {});
    bool DeleteItem(const std::string& item_id);
    void Reset();
    size_t Count() const;
    Item ItemAt(size_t index) const;
    std::vector<Item> Items() const;
    std::string ResourceId() const;
    std::string ContentVersion() const;
    int IntervalSec() const;
    bool Loop() const;

private:
    GalleryStore() = default;
    bool SaveManifest(const std::string& resource_id, const std::string& version,
                      int interval_sec, bool loop, const std::vector<Item>& items);
    static bool SafeId(const std::string& value);

    mutable std::mutex mutex_;
    std::string resource_id_;
    std::string content_version_;
    int interval_sec_ = 5;
    bool loop_ = true;
    std::vector<Item> items_;
};
