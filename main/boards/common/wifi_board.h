#ifndef WIFI_BOARD_H
#define WIFI_BOARD_H

#include "board.h"
#include <freertos/FreeRTOS.h>
#include <freertos/event_groups.h>
#include <esp_timer.h>
#include <mutex>

class WifiBoard : public Board {
protected:
    std::mutex power_save_mutex_;
    PowerSaveLevel requested_power_save_level_ = PowerSaveLevel::LOW_POWER;
    bool music_performance_mode_ = false;
    void ApplyPowerSaveLevelLocked();
    esp_timer_handle_t connect_timer_ = nullptr;
    bool in_config_mode_ = false;
    NetworkEventCallback network_event_callback_ = nullptr;

    virtual std::string GetBoardJson() override;

    /**
     * Handle network event (called from WiFi manager callbacks)
     * @param event The network event type
     * @param data Additional data (e.g., SSID for Connecting/Connected events)
     */
    void OnNetworkEvent(NetworkEvent event, const std::string& data = "");

    /**
     * Start WiFi connection attempt
     */
    void TryWifiConnect();

    /**
     * Enter WiFi configuration mode
     */
    void StartWifiConfigMode();

    /**
     * WiFi connection timeout callback
     */
    static void OnWifiConnectTimeout(void* arg);

public:
    WifiBoard();
    virtual ~WifiBoard();
    
    virtual std::string GetBoardType() override;
    
    /**
     * Start network connection asynchronously
     * This function returns immediately. Network events are notified through the callback set by SetNetworkEventCallback().
     */
    virtual void StartNetwork() override;
    
    virtual NetworkInterface* GetNetwork() override;
    virtual void SetNetworkEventCallback(NetworkEventCallback callback) override;
    virtual const char* GetNetworkStateIcon() override;
    virtual void SetPowerSaveLevel(PowerSaveLevel level) override;
    void SetMusicPerformanceMode(bool enabled) override;
    virtual AudioCodec* GetAudioCodec() override { return nullptr; }
    virtual std::string GetDeviceStatusJson() override;
    
    /**
     * Enter WiFi configuration mode (thread-safe, can be called from any task)
     */
    void EnterWifiConfigMode() override;

    /**
     * Voice/MCP enter: start BLE provisioning without dropping the current Wi-Fi
     * so the user can immediately say 退出配网模式.
     */
    void EnterWifiConfigModeForVoice();

    /**
     * Voice/MCP exit: stop BLE provisioning immediately.
     */
    void ExitWifiConfigMode() override;
    
    /**
     * Check if in WiFi config mode
     */
    bool IsInWifiConfigMode() const override;
};

#endif // WIFI_BOARD_H
