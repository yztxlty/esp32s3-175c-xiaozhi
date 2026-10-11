#pragma once
#include <cstdint>

enum class YGSoulButtonAction {
    BootClick, BootDouble, Pairing, PowerClick, PowerDouble, Standby, PowerOff, Restart,
    PairingHint, StandbyHint, RestartHint, Blocked, BlockedPowerClick,
};

// 两键共用一条采样流，组合键和长按吞掉本次短按。
class YGSoulPhysicalButtons {
    struct Key {
        bool raw = false, down = false, consumed = false, hint = false;
        int clicks = 0;
        int64_t changed = 0, pressed = 0, released = 0;
        bool Update(int64_t now, bool value) {
            if (raw != value) { raw = value; changed = now; }
            if (down == raw || now - changed < 40000) return false;
            down = raw;
            if (down) { pressed = changed; consumed = hint = false; }
            return true;
        }
    } boot_, power_;
    bool initialized_ = false, armed_ = false, combo_ = false, restart_ = false, combo_cancelled_ = false;
    int64_t combo_at_ = 0;
    bool blocked_sequence_ = false;

public:
    template<class Emit> void Poll(int64_t now, bool boot, bool power, Emit output, bool busy = false) {
        if (!boot_.raw && !power_.raw && !boot_.down && !power_.down && !boot_.clicks && !power_.clicks && !combo_) blocked_sequence_ = false;
        if (busy && (boot || power || boot_.clicks || power_.clicks || combo_)) blocked_sequence_ = true;
        auto emit = [&](YGSoulButtonAction action) {
            output(blocked_sequence_ ? (action == YGSoulButtonAction::PowerClick ? YGSoulButtonAction::BlockedPowerClick : YGSoulButtonAction::Blocked) : action);
        };
        if (!initialized_) {
            initialized_ = true;
            armed_ = !boot && !power;
            boot_.raw = boot_.down = boot;
            power_.raw = power_.down = power;
            boot_.changed = power_.changed = now;
        }
        const bool boot_edge = boot_.Update(now, boot);
        const bool power_edge = power_.Update(now, power);
        if (!armed_) {
            if (!boot_.raw && !power_.raw && !boot_.down && !power_.down) armed_ = true;
            return;
        }
        if (!combo_ && boot_.down && power_.down) {
            combo_ = true; restart_ = false; combo_cancelled_ = false; combo_at_ = now;
            boot_.clicks = power_.clicks = 0;
            boot_.consumed = power_.consumed = true;
        }
        if (combo_) {
            if (!boot_.down || !power_.down) combo_cancelled_ = !restart_;
            if (!combo_cancelled_ && boot_.raw && power_.raw && boot_.down && power_.down && !restart_ && now - combo_at_ >= 3000000) {
                restart_ = true; emit(YGSoulButtonAction::RestartHint);
            }
            // 松开任意一个键即终止计时，已达阈值仍须等两键都松开。
            if (!boot_.down || !power_.down) {
                if (!boot_.down && !power_.down && !boot_.raw && !power_.raw) {
                    combo_ = false;
                    if (restart_) emit(YGSoulButtonAction::Restart);
                }
            }
            return;
        }
        auto handle = [&](Key& key, bool edge, bool is_boot) {
            if (key.down && key.raw && !key.consumed) {
                if (!is_boot && now - key.pressed >= 7000000) {
                    key.consumed = true; key.clicks = 0; emit(YGSoulButtonAction::PowerOff);
                } else if (!key.hint && now - key.pressed >= 3000000) {
                    key.hint = true; key.clicks = 0;
                    emit(is_boot ? YGSoulButtonAction::PairingHint : YGSoulButtonAction::StandbyHint);
                }
            }
            if (edge && !key.down && !key.consumed) {
                if (key.changed - key.pressed >= 3000000) {
                    key.clicks = 0;
                    emit(is_boot ? YGSoulButtonAction::Pairing : YGSoulButtonAction::Standby);
                } else {
                    ++key.clicks; key.released = now;
                    if (key.clicks == 2) emit(is_boot ? YGSoulButtonAction::BootDouble : YGSoulButtonAction::PowerDouble);
                }
            }
            if (!key.down && !key.raw && key.clicks && now - key.released >= 300000) {
                if (key.clicks == 1) emit(is_boot ? YGSoulButtonAction::BootClick : YGSoulButtonAction::PowerClick);
                key.clicks = 0;
            }
        };
        handle(boot_, boot_edge, true);
        handle(power_, power_edge, false);
    }
};
