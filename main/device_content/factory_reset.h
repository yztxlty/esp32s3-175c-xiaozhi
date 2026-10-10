#pragma once

#include <string>

struct cJSON;

// Independent NVS journal survives user-content/settings cleanup and power loss.
class FactoryReset {
public:
    static bool Pending();
    static bool SaveBindingVersion(const std::string& version);
    static bool Begin(const std::string& reset_id, const std::string& source,
                      const std::string& binding_version = "");
    static bool Cleanup();
    static bool Sync(const std::string& endpoint);
    static cJSON* Report();
    static bool Acknowledge(const std::string& status);
    static bool NetworkCleared();
    static bool MarkNetworkCleared();
    static bool EraseNamespacesAndPairing();
};
