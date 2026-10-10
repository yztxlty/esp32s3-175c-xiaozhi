#pragma once
#include <algorithm>
#include <cstdint>
#include <deque>
#include <string>

namespace ygsoul::diagnostics {
class Ring {
    struct Line { uint64_t ms; std::string text; };
    std::deque<Line> lines_;
    size_t bytes_ = 0;
public:
    void Add(uint64_t ms, std::string line) {
        if (line.size() <= 1 || line.size() > 2048 || line.back() != '\n') return;
        bytes_ += line.size();
        lines_.push_back({ms, std::move(line)});
        while (!lines_.empty() && (bytes_ > 65536 || lines_.size() > 256 || ms - lines_.front().ms > 300000)) {
            bytes_ -= lines_.front().text.size(); lines_.pop_front();
        }
    }
    std::string Snapshot(uint64_t now, uint64_t since = 0) const {
        std::string result;
        for (const auto& line : lines_)
            if (line.ms >= since && line.ms <= now && now - line.ms <= 300000) result += line.text;
        return result;
    }
    size_t Count() const { return lines_.size(); }
};
inline bool HasUploadMemory(size_t internal, size_t total) {
    return internal >= 8192 && total >= 512 * 1024;
}
inline int RetrySeconds(unsigned attempt) {
    constexpr int delay[] = {5, 15, 60, 300};
    return delay[std::min(attempt, 3u)];
}
inline bool TerminalStatus(int status) {
    return status >= 400 && status < 500 && status != 401 && status != 429;
}
// 标准gzip存储块避免新增压缩依赖，小缓存不依赖压缩率满足上传上限。
inline std::string Gzip(const std::string& data) {
    std::string out("\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\xff", 10);
    uint32_t crc = 0xffffffff;
    for (unsigned char byte : data) {
        crc ^= byte;
        for (int bit=0; bit<8; ++bit) crc = (crc >> 1) ^ (0xedb88320u & (0u - (crc & 1u)));
    }
    auto word = [&](uint32_t value, int bytes) {
        for (int i=0; i<bytes; ++i) out.push_back(static_cast<char>(value >> (8*i)));
    };
    size_t offset=0;
    do {
        const size_t size=std::min<size_t>(65535, data.size()-offset);
        out.push_back(offset+size==data.size() ? 1 : 0);
        word(size,2); word(static_cast<uint16_t>(~size),2);
        out.append(data,offset,size); offset+=size;
    } while(offset<data.size());
    word(~crc,4); word(data.size(),4);
    return out;
}
}
