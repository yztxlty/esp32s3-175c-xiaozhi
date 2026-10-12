#pragma once

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <limits>

class MusicSeekTrim {
public:
    bool Reset(uint32_t epoch, double discard_ms) {
        epoch_ = epoch;
        discard_ms_ = discard_ms;
        initialized_ = false;
        remaining_ = 0;
        return epoch != 0 && std::isfinite(discard_ms) && discard_ms >= 0;
    }

    size_t Drop(uint32_t epoch, int sample_rate, size_t samples) {
        if (epoch != epoch_ || sample_rate <= 0) return samples;
        if (!initialized_) {
            // 向上取整，第一枚出声样本不得早于目标；误差小于一个采样周期。
            const double count = std::ceil(discard_ms_ * sample_rate / 1000.0);
            if (!std::isfinite(count) || count < 0 || count >= static_cast<double>(std::numeric_limits<uint64_t>::max())) return samples;
            remaining_ = static_cast<uint64_t>(count);
            initialized_ = true;
        }
        const auto dropped = static_cast<size_t>(std::min<uint64_t>(remaining_, samples));
        remaining_ -= dropped;
        return dropped;
    }

private:
    uint32_t epoch_ = 0;
    double discard_ms_ = 0;
    uint64_t remaining_ = 0;
    bool initialized_ = false;
};
