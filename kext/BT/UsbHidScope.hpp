#pragma once

#include <stdint.h>

// HID page edits affect bluetoothd's generic controller path. Match the chip
// identified during bring-up as well as a known USB module.
struct HidUsbId {
    uint16_t vendor;
    uint16_t product;
};

constexpr HidUsbId kHidMt7922Modules[] {
    {0x0489, 0xe0e2},
    {0x13d3, 0x3610},
};

constexpr bool hidSupportedController(uint32_t chipId, uint16_t vendor, uint16_t product)
{
    if (chipId != 0x7922)
        return false;
    for (const auto &module : kHidMt7922Modules)
        if (module.vendor == vendor && module.product == product)
            return true;
    return false;
}
