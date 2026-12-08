#!/usr/bin/env python3
"""RA80I: host test of the AWDL driver data path stats reported to IO80211.

Compiles the production dataPathStatsEnabled / dp* functions and the four
IO80211SkywalkInterface overrides from AirportMtkAwdlInterface.cpp (with the
field block from the header) against a model updateInterfaceDataStats that
records the struct it receives. ASan/UBSan check the bounds of every access.
"""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
vendor = root / 'kext/Wifi/vendor/AirportMtkWlan'
source = (vendor / 'AirportMtkAwdlInterface.cpp').read_text()
header = (vendor / 'AirportMtkAwdlInterface.hpp').read_text()
wlan = (vendor / 'AirportMtkWlan.cpp').read_text()
abi = (root / 'kext/Wifi/vendor/include/Airport/macOS26/IO80211SkywalkInterface.h').read_text()

start = header.index('    struct DpPeer {')
fields = header[start:header.index('    static uint64_t dpKey(', start)]
methods = ''
for name in ['dataPathStatsEnabled', 'dpKey', 'dpPeer', 'dpNoteRx', 'dpNoteTx', 'dpPush',
             'getLastQueuePacketTime', 'getLastRxUnicastLinkActivityTime',
             'getLastTxTimeStamp', 'getLastRxTimeStamp']:
    at = source.index('AirportMtkAwdlInterface::' + name + '(')
    at = source.rindex('\n', 0, at) + 1
    methods += source[at:source.index('\n}\n', at) + 3]

# The overrides must keep IO80211's vtable slots: the four real
# declarations replace the placeholders 0e18/0e20/0e50/0e58 in place.
for slot, decl in [('0e10', None), ('0e28', None), ('0e48', None)]:
    assert '_abi_' + slot + '()' in abi, slot
order = [abi.index(s) for s in ['_abi_0e10()', 'getLastQueuePacketTime(ether_addr*)',
                                'getLastRxUnicastLinkActivityTime(ether_addr*)', '_abi_0e28()',
                                '_abi_0e48()', 'getLastTxTimeStamp(unsigned long long&)',
                                'getLastRxTimeStamp(unsigned long long&)', '_abi_0e60()']]
assert order == sorted(order), 'vtable order changed'
for gone in ['_abi_0e18', '_abi_0e20', '_abi_0e50', '_abi_0e58']:
    assert gone not in abi, gone
# Capability byte 17 bit 6 only together with native AWDL and the boot-arg.
cap = wlan[wlan.index('cd->capabilities[4] |= 0x01;'):wlan.index('#endif', wlan.index('cd->capabilities[4] |= 0x01;'))]
assert '(cd->capabilities[4] & 0x01) && AirportMtkAwdlInterface::dataPathStatsEnabled()' in cap
assert 'cd->capabilities[17] |= 0x40;' in cap
# Hooks: delivered RX, accepted TX, 1 Hz push, free.
assert 'dpNoteRx(view.source,view.destination,length);' in source
assert 'dpNoteRx(bytes+6,bytes,length);' in source
assert 'if(accepted) self->dpNoteTx(bytes+offset,length);' in source
assert source.count('    dpPush();\n') == 1
assert 'if(dpStats) { IOFree(dpStats,kDpStatsSize); dpStats=nullptr; }' in source

code = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <strings.h>
#include <vector>
typedef int IOReturn; typedef uint64_t UInt64;
enum { kIOReturnSuccess=0, kIOReturnUnsupported=int(0xe00002c7), kIOReturnNotFound=int(0xe00002f0),
       kIOReturnError=int(0xe00002bc) };
struct ether_addr { uint8_t octet[6]; };
static int bootArg=-1;
static bool PE_parse_boot_argn(const char *n,void *v,int) {
    assert(!strcmp(n,"amtk_awdl_dpstats")); if(bootArg<0) return false; *(int *)v=bootArg; return true; }
static uint64_t clockAbs=1000;
static uint64_t mach_absolute_time() { return clockAbs; }
static unsigned live=0; static bool failAlloc=false;
static void *IOMallocZero(size_t n) { if(failAlloc) return nullptr; ++live; void *p=::operator new(n); memset(p,0,n); return p; }
static void IOFree(void *p,size_t) { assert(live); --live; ::operator delete(p); }
struct IO80211SkywalkInterface {};
struct Pushed { uint64_t tx,txb,rx,rxb,txbe,rxbe; bool restZero; };
static std::vector<Pushed> pushed; static IOReturn pushStatus=kIOReturnSuccess;
static IOReturn mtkUpdateInterfaceDataStats(IO80211SkywalkInterface *,void *p);
struct AirportMtkAwdlInterface : IO80211SkywalkInterface {
    bool enabled=true, stopping=false, nativeBaseInitialized=true;
''' + fields + r'''
    static bool dataPathStatsEnabled();
    static uint64_t dpKey(const uint8_t*);
    DpPeer *dpPeer(const uint8_t*,bool create);
    void dpNoteRx(const uint8_t *source,const uint8_t *destination,size_t);
    void dpNoteTx(const uint8_t *destination,size_t);
    void dpPush();
    UInt64 getLastQueuePacketTime(ether_addr*);
    UInt64 getLastRxUnicastLinkActivityTime(ether_addr*);
    IOReturn getLastTxTimeStamp(unsigned long long&);
    IOReturn getLastRxTimeStamp(unsigned long long&);
    ~AirportMtkAwdlInterface() { if(dpStats) { IOFree(dpStats,kDpStatsSize); dpStats=nullptr; } }
};
static IOReturn mtkUpdateInterfaceDataStats(IO80211SkywalkInterface *,void *p) {
    auto b=static_cast<const uint8_t *>(p);
    auto get=[b](size_t at){ uint64_t v; memcpy(&v,b+at,8); return v; };
    bool zero=true;
    for(size_t i=0;i<AirportMtkAwdlInterface::kDpStatsSize;++i) {
        if((i>=0x08 && i<0x28) || (i>=0x38 && i<0x40) || (i>=0xe8 && i<0xf0)) continue;
        if(b[i]) zero=false;
    }
    pushed.push_back({get(0x08),get(0x10),get(0x18),get(0x20),get(0x38),get(0xe8),zero});
    return pushStatus;
}
''' + methods + r'''
static const uint8_t me[6]={0x1a,1,2,3,4,5};
static uint8_t peerMac(unsigned i) { return uint8_t(0x10+i); }
static ether_addr mac(unsigned i) { return {{0xb6,0x85,0x14,0x8b,0x41,peerMac(i)}}; }
static const uint8_t mcast[6]={0x33,0x33,0,0,0,0xfb};

int main() {
    {   // Unknown peer and empty interface: IO80211 keeps its own values.
        AirportMtkAwdlInterface a; ether_addr p=mac(0); unsigned long long t=7;
        assert(a.getLastRxUnicastLinkActivityTime(&p)==0);
        assert(a.getLastQueuePacketTime(&p)==0);
        assert(a.getLastRxUnicastLinkActivityTime(nullptr)==0);
        assert(a.getLastRxTimeStamp(t)==kIOReturnNotFound && t==7);
        assert(a.getLastTxTimeStamp(t)==kIOReturnNotFound && t==7);
        assert(a.dpQueryRx==1 && a.dpQueryRxHit==0 && a.dpQueryQueued==1);
    }
    {   // Unicast RX from the iPhone stamps that peer and the interface.
        AirportMtkAwdlInterface a; ether_addr p=mac(0),q=mac(1);
        clockAbs=5000; a.dpNoteRx(p.octet,me,1500);
        clockAbs=6000; a.dpNoteTx(p.octet,90);
        unsigned long long t=0;
        assert(a.getLastRxUnicastLinkActivityTime(&p)==5000);
        assert(a.getLastQueuePacketTime(&p)==6000);
        assert(a.getLastRxUnicastLinkActivityTime(&q)==0);
        assert(a.getLastRxTimeStamp(t)==kIOReturnSuccess && t==5000);
        assert(a.getLastTxTimeStamp(t)==kIOReturnSuccess && t==6000);
        assert(a.dpQueryRxHit==1 && a.dpQueryQueuedHit==1 && a.dpQueryIfRx==1 && a.dpQueryIfTx==1);
        assert(a.dpRxPackets==1 && a.dpRxBytes==1500 && a.dpTxPackets==1 && a.dpTxBytes==90);
        // Later traffic moves the stamps forward.
        clockAbs=9000; a.dpNoteRx(p.octet,me,100);
        assert(a.getLastRxUnicastLinkActivityTime(&p)==9000);
    }
    {   // Multicast counts as traffic but is not unicast link activity.
        AirportMtkAwdlInterface a; ether_addr p=mac(0); unsigned long long t=0;
        clockAbs=7000; a.dpNoteRx(p.octet,mcast,300); a.dpNoteTx(mcast,200);
        assert(a.dpRxPackets==1 && a.dpTxPackets==1 && a.dpRxBytes==300 && a.dpTxBytes==200);
        assert(a.getLastRxUnicastLinkActivityTime(&p)==0);
        assert(a.getLastRxTimeStamp(t)==kIOReturnNotFound);
        assert(a.getLastTxTimeStamp(t)==kIOReturnNotFound);
        for(const auto &s:a.dpPeers) assert(!s.key);
        // A multicast source (invalid) never creates a peer either.
        a.dpNoteRx(mcast,me,60);
        for(const auto &s:a.dpPeers) assert(!s.key);
    }
    {   // Nine peers: the least recently active slot is reused.
        AirportMtkAwdlInterface a;
        for(unsigned i=0;i<8;++i) { clockAbs=100+i; ether_addr p=mac(i); a.dpNoteRx(p.octet,me,10); }
        assert(a.dpPeerEvictions==0);
        clockAbs=500; { ether_addr p=mac(0); a.dpNoteTx(p.octet,10); } // peer 0 active again
        clockAbs=600; { ether_addr p=mac(8); a.dpNoteRx(p.octet,me,10); }
        assert(a.dpPeerEvictions==1);
        ether_addr p0=mac(0),p1=mac(1),p8=mac(8);
        assert(a.getLastRxUnicastLinkActivityTime(&p0)==100 && a.getLastQueuePacketTime(&p0)==500);
        assert(a.getLastRxUnicastLinkActivityTime(&p1)==0); // evicted (oldest)
        assert(a.getLastRxUnicastLinkActivityTime(&p8)==600 && a.getLastQueuePacketTime(&p8)==0);
        // A key never matches an empty slot, even for 00:00:00:00:00:00.
        assert(AirportMtkAwdlInterface::dpKey(me)!=0);
        const uint8_t zero[6]={}; assert(AirportMtkAwdlInterface::dpKey(zero)!=0);
    }
    {   // Push: cumulative counters at IO80211's offsets, everything else 0.
        AirportMtkAwdlInterface a; ether_addr p=mac(0); pushed.clear();
        a.dpNoteRx(p.octet,me,1000); a.dpNoteRx(p.octet,me,500); a.dpNoteTx(p.octet,80);
        a.dpPush();
        assert(pushed.size()==1 && live==1);
        assert(pushed[0].tx==1 && pushed[0].txb==80 && pushed[0].rx==2 && pushed[0].rxb==1500);
        assert(pushed[0].txbe==1 && pushed[0].rxbe==2 && pushed[0].restZero);
        a.dpNoteRx(p.octet,me,10); a.dpPush();
        assert(pushed.size()==2 && pushed[1].rx==3 && live==1); // buffer reused
        assert(a.dpPushes==2 && a.dpPushFailed==0);
        pushStatus=kIOReturnError; a.dpPush(); pushStatus=kIOReturnSuccess;
        assert(a.dpPushFailed==1);
        // Not while disabled or stopping.
        size_t n=pushed.size();
        a.enabled=false; a.dpPush(); a.enabled=true;
        a.stopping=true; a.dpPush(); a.stopping=false;
        a.nativeBaseInitialized=false; a.dpPush(); a.nativeBaseInitialized=true;
        assert(pushed.size()==n);
    }
    assert(live==0);
    {   // Allocation failure: counted, no push, no crash.
        AirportMtkAwdlInterface a; pushed.clear(); failAlloc=true; a.dpPush(); failAlloc=false;
        assert(pushed.empty() && a.dpPushFailed==1 && !a.dpStats);
    }
    printf("dpstats default: PASS\n");
    return 0;
}
'''

off = r'''
int main() {
    bootArg=0;
    AirportMtkAwdlInterface a; ether_addr p=mac(0); unsigned long long t=3;
    assert(!AirportMtkAwdlInterface::dataPathStatsEnabled());
    clockAbs=5000; a.dpNoteRx(p.octet,me,1500); a.dpNoteTx(p.octet,90);
    // Counters still count (ioreg only); no stamps, no queries, no pushes.
    assert(a.dpRxPackets==1 && a.dpTxPackets==1);
    assert(a.getLastRxUnicastLinkActivityTime(&p)==0 && a.getLastQueuePacketTime(&p)==0);
    assert(a.getLastRxTimeStamp(t)==kIOReturnUnsupported && t==3);
    assert(a.getLastTxTimeStamp(t)==kIOReturnUnsupported && t==3);
    assert(a.dpQueryRx==0 && a.dpQueryIfRx==0);
    for(const auto &s:a.dpPeers) assert(!s.key);
    a.dpPush(); assert(pushed.empty() && !a.dpStats);
    printf("dpstats amtk_awdl_dpstats=0: PASS\n");
    return 0;
}
'''

with tempfile.TemporaryDirectory() as tmp:
    for label, body in [('default', code), ('off', code[:code.index('int main() {')] + off)]:
        src = Path(tmp) / f'dpstats-{label}.cpp'
        exe = Path(tmp) / f'dpstats-{label}'
        src.write_text(body)
        subprocess.run(['clang++', '-std=c++17', '-g', '-O1', '-Wall', '-Wno-unused-function', '-Wno-unused-const-variable',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                        str(src), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
print('test-awdl-dpstats: PASS')
