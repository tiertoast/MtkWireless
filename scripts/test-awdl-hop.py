#!/usr/bin/env python3
"""Exercise the actual HAL worker and Rust ABI with a simulated clock and radio."""
from pathlib import Path
import tempfile
import subprocess

root = Path(__file__).resolve().parents[1]
src = (root/'kext/Wifi/vendor/SimpleMtkWlan/hal_mwx/MtkMwx.cpp').read_text()
def extract(start,end):
    a=src.index(start)
    return src[a:src.index(end,a)]

fields=extract('    struct task sc_hop_task;', '    MtkMwx::AwdlRocTiming sc_awdl_roc_timing;')
observe=extract('static void mwx_home_confirm_locked(', 'void\nmwx_mcu_rx_event(')
worker=extract('static void mwx_hop_worker(void *arg)', 'uint8_t MtkMwx::awdlVht80Channels(')
program=r'''
#include <cassert>
#include <cstdio>
#include "mtk_wlan.h"
#include <AWDL/AwdlProtocol.hpp>
struct task {};
struct mwx_softc {
    int sc_awdl_lock=2;
    bool sc_resetting=false,sc_detaching=false,sc_sys_suspended=false;
    uint64_t sc_awdl_native_session=1,sc_awdl_scc_roc_left_at=0;
    struct { unsigned mt_inuse; } sc_txwi;
    mtkawdl::Reservation sc_awdl_roc;
    struct { uint64_t session, grantAtUS; uint8_t token,channel; } sc_awdl_roc_timing;
    struct { bool band2g,wide; } sc_awdl_tx_status;
    struct { struct { struct { int *ni_chan; } ni; } vif_mn; } sc_awdl_vif;
    struct { int ic_channels[166]; } sc_ic;
''' + fields + r'''
};
int held, mwx_txq_lock=1, scenario;
unsigned sends;
uint64_t stamp;
mwx_softc *device;
void IOLockLock(int lock) { assert(!held); held=lock; }
void IOLockUnlock(int lock) { assert(held==lock); held=0; }
uint64_t mwx_awdl_now() { return stamp; }
bool mwx_hop_ready_locked(mwx_softc *,uint32_t) { assert(held==2); return true; }
void IOSleep(int ms) {
    assert(!held && ms==1 && stamp<500000);
    stamp+=1000;
    auto &h=device->sc_hop;
    if(scenario==5) h.cancel=true;
    if(scenario==6) device->sc_resetting=true;
    if(scenario==7) device->sc_awdl_native_session=0;
    if(scenario==9 && stamp>5000) device->sc_txwi.mt_inuse=0;
    if(h.txChannel) assert(device->sc_awdl_roc.granted && h.txChannel==44);
}
int mwx_hop_send(mwx_softc *sc,uint8_t seq) {
    assert(!held && !sc->sc_awdl_roc.granted && !sc->sc_hop.txChannel);
    assert(seq==(sends==3 ? 12 : 13+sends) && sends<4);
    ++sends;
    auto &h=sc->sc_hop;
    if(scenario==1 && seq==13) return 1;
    if(scenario==2 && seq==13) return 0;
    if(scenario==3 && seq!=13) return 0;
    if(scenario==4 && seq==14) return 1;
    if(scenario==8 && seq==13) h.cancel=true;
    h.received=stamp+5;
    stamp+=5;
    h.response=1;
    return 0;
}
''' + observe.split("static void mwx_hop_observe_locked")[0] + worker + r'''
int main() {
    for(scenario=0; scenario<12; ++scenario) {
        mwx_softc sc={};
        auto &h=sc.sc_hop;
        h.active=true;
        h.pm=scenario==10 ? 2 : 1;
        h.clock={1,20,0,40};
        sc.sc_awdl_roc_timing={1,0,9,44};
        sc.sc_awdl_roc.request(9,44,1);
        sc.sc_txwi.mt_inuse=scenario==9 || scenario==11;
        device=&sc; stamp=1; sends=0;
        mwx_hop_worker(&sc);
        auto &d=h.stats;
        assert(!held && !h.active && !h.txChannel && !h.expected);
        assert(!sc.sc_awdl_roc.pending && !sc.sc_awdl_roc.granted);
        switch(scenario) {
        case 0: case 9: assert(d.out && d.back && !h.off && sends==2 && stamp>=20000); break;
        case 1: case 2: assert(!d.out && d.failed && h.off && d.back && sends==2); break;
        case 3: assert(d.out && !d.back && d.backFailed==2 && h.uncertain && sends==4 && d.recoverFailed==1); break;
        case 4: assert(d.backFailed==1 && d.back && h.off && !h.uncertain && sends==3); break;
        case 5: case 7: assert(d.canceled && d.out && d.back && stamp<20000); break;
        case 6: assert(h.uncertain && !d.back && sends==1); break;
        case 8: assert(!d.out && d.canceled && d.back && sends==2); break;
        case 10: case 11: assert(d.skipped && !sends && !h.uncertain); break;
        }
    }
    puts("12 simulated RA80N worker cases PASS");
}
'''
lib=root/'build/rust-host'
subprocess.run(['cargo','build','-q','-p','mtk-ffi','--features','wifi','--target-dir',lib],
               cwd=root/'rust',check=True)
with tempfile.TemporaryDirectory() as work:
    cpp=Path(work)/'hop.cpp'
    cpp.write_text(program)
    exe=cpp.with_suffix('')
    subprocess.run(['clang++','-std=c++14','-Wall','-Wextra','-fsanitize=address,undefined',
                    '-Ikext/include','-Ikext/Wifi','-Ikext/Wifi/vendor/include',
                    cpp,lib/'debug/libmtk_ffi.a','-o',exe],cwd=root,check=True)
    subprocess.run([exe],check=True)

# Exercise the real admission and worker together. The original twelve
# scenarios above still isolate just the asynchronous worker.
import json
import sys
fixtures=root/'scripts/fixtures'
capture=json.loads((fixtures/'awdl-ra80n.json').read_text())
a=capture['A']
b=dict(a,**capture['B'])
mapping={
    'InfraSlotChannel':'ic.ic_channels[100]', 'HopEnabled':'h.enabled',
    'HopCalibrated':'h.calibrated', 'HopSample':'h.stats.sample',
    'HopActive':'h.active', 'HopOff':'h.off', 'HopUncertain':'h.uncertain',
    'HopSkipped':'h.stats.skipped', 'HopOut':'h.stats.out', 'HopPmFailed':'h.stats.pmFailed',
    'ROCAbortPending':'s.sc_awdl_roc_abort_pending', 'InfraPowerSave':'s.ps',
    'InfraPSSleeps':'s.sc_awdl_infra_ps_sleeps','InfraPSWakes':'s.sc_awdl_infra_ps_wakes',
    'ROCSubmitted':'s.sc_awdl_roc_submitted','ROCPMBlocked':'s.sc_awdl_roc_pm_blocked',
}
assert a['widthMHz']==b['widthMHz']==80 and not a['OffchanDwellChannel']
assert b['OffchanDwellMS'] and b['OffchanDwellTransitions'] and b['OffchanDwellChannel']==44
values=[f'{field}=transfer ? {int(b[key])} : {int(a[key])};' for key,field in mapping.items()]
values+=['s.sc_bss_bw=CMD_CBW_80MHZ;',f'if(transfer) target={int(b["OffchanDwellChannel"])};']
cpp_path=Path('kext/Wifi/vendor/SimpleMtkWlan/hal_mwx/MtkMwx.cpp')
hpp=(root/cpp_path.with_suffix('.hpp')).read_text()
timing=hpp[hpp.index('struct AwdlRocTiming {'):hpp.index('    bool awdlRocTimingSnapshot')]
start,end='IOReturn MtkMwx::awdlReserve(', 'bool MtkMwx::awdlCanTransmit('
hal='\n'.join([
    extract('class MwxAwdlCall {','static const uint32_t mwx_awdl_filter_mask'),
    extract('static bool\nmwx_scan_in_gap(','/*\n * Next chunk of a scan split for AWDL.'),
    extract('static uint8_t mwx_awdl_infra_channel(mwx_softc *sc)\n{','// Callers hold the controller gate and AWDL lock.'),
    extract('static const uint32_t mwxAwdlOffChannelMaxMs =',';',)+';',
    extract('static uint8_t mwx_awdl_vht80_bit(uint8_t channel)\n{','static int mwx_hop_send('),
    observe, worker, extract('void MtkMwx::awdlInfraSleep(', 'static bool mwx_awdl_channel_allowed('),
    extract(start,end),
])
if '--ra80l' in sys.argv:
    old=subprocess.check_output(['git','show',f'bd024a5:{cpp_path}'],cwd=root,text=True)
    reference=old[old.index(start):old.index(end,old.index(start))].replace('MtkMwx::awdlReserve','MtkMwx::baseline')
    print('Reference: RA80L bd024a5 awdlReserve',flush=True)
else:
    reference=extract(start,end).replace('MtkMwx::awdlReserve','MtkMwx::baseline')
    print('Reference: local ROC with direct path disabled',flush=True)
code=(fixtures/'awdl-admission.cpp.in').read_text()
for name,body in dict(TIMING=timing,FIELDS=fields,FIXTURE='\n'.join(values),HAL=hal,BASELINE=reference).items():
    code=code.replace('@'+name+'@',body)
with tempfile.TemporaryDirectory() as work:
    cpp=Path(work)/'admission.cpp'
    cpp.write_text(code)
    exe=cpp.with_suffix('')
    subprocess.run(['clang++','-std=c++14','-Wall','-Wextra','-fsanitize=address,undefined',
                    '-Ikext/include','-Ikext/Wifi','-Ikext/Wifi/vendor/include',
                    cpp,lib/'debug/libmtk_ffi.a','-o',exe],cwd=root,check=True)
    subprocess.run([exe],check=True)

# Use the actual frontend's session-loss branch. An explicit OFF is not
# permission to revive a native session. An intact ON gets a finite ticket.
frontend=root/'kext/Wifi/vendor/AirportMtkWlan/AirportMtkAwdlInterface.cpp'
src=frontend.read_text()
stop=extract('void AirportMtkAwdlInterface::recordServiceStop(', 'IOReturn AirportMtkAwdlInterface::setSync(')
service=extract('void AirportMtkAwdlInterface::serviceInGate()', '    // A live control transaction')
limit=next(line for line in frontend.with_suffix('.hpp').read_text().splitlines()
           if 'static constexpr uint64_t kSyncRecoveryMaxUS' in line)
program=r'''
#include <cassert>
#include <cstdio>
#include <cstdint>
#include <cstring>
struct MtkMwx {
    struct AwdlSyncSnapshot { uint64_t session,epoch; bool attached,wantedUp; };
    bool live=true;
    AwdlSyncSnapshot snapshot{1,2,true,true};
    void awdlSyncSnapshot(AwdlSyncSnapshot &out) { out=snapshot; }
    bool awdlIsEnabled() { return live; }
    void awdlInfraWakeIfIdle() {}
};
struct AirportMtkAwdlInterface {
    MtkMwx *hal;
    bool enabled=true,stopping=false,trafficActive=false,trafficPeerInstalled=false;
    uint64_t txSession=1,serviceTicks=0,serviceStops=0,syncRequestGeneration=1,syncDeferred=0;
    int discoveryTxPeers[1],addbaPending[1],txBa[1],installedTrafficPeer[1],queue[1];
    unsigned requestedChannel=0,grantedChannel=0,requestDeadline=0,queueCount=0,queueHead=0;
    enum { kDataQueueSize=1, kIOReturnNotReady=1 };
    struct SyncEnable {
        enum { None, Recovery };
        int phase=None,attempts=0,rebinds=0;
        uint64_t generation=1,acceptedAtUS=0,deadlineUS=0,epoch=0;
        bool deferred=false;
    } syncEnable;
    bool syncOwner=false,scheduled=false;
    struct { void holdClock(int){} void discardControls(){} } state;
    struct { bool open=false; void reset(){} } awTimeline;
    struct Timer { void cancelTimeout(){} } t,*timer=&t;
    void notifyAvailabilityWindowEnd(uint64_t){}
    void resetForwardAdmission(){}
    void invalidateDataRxAdmission(){}
    void resetDataPeers(){}
    void mbuf_freem(int){}
    void publishSyncStatus(int,const char*){}
    void scheduleSyncEnable(){ scheduled=true; }
    uint64_t awdlNow(){return 151000000;}
    unsigned reason=0;
    void setProperty(const char *key,uint64_t v,int=0){
        if(!strcmp(key,"MTKAWDLServiceStopReason")) reason=v;
    }
    void recordServiceStop(unsigned);
    void serviceInGate();
''' + limit + '\n};\n' + stop + service + r'''
}
int main(){
    for(int mode=0;mode<4;++mode){
        MtkMwx hal;
        AirportMtkAwdlInterface f{};
        f.hal=&hal;
        for(int i=0;i<1000;++i) f.serviceInGate();
        assert(f.enabled && f.serviceTicks==1000 && !f.serviceStops);
        if(mode==0) hal.live=false;
        if(mode==1) hal.snapshot.session=2;
        if(mode==2) { hal.live=false; f.syncEnable.generation++; }
        if(mode==3) { f.recordServiceStop(1); f.enabled=false; }
        f.serviceInGate();
        assert(!f.enabled && f.serviceStops==1 && f.scheduled==(mode<2));
        assert(f.reason==(mode==3 ? 1u : mode==1 ? 7u : 6u));
        if(f.scheduled) assert(f.syncEnable.deadlineUS==166000000);
    }
    puts("RA80P frontend live, loss, rebind, supersession and OFF PASS");
}
'''
with tempfile.TemporaryDirectory() as work:
    cpp=Path(work)/'service.cpp'
    cpp.write_text(program)
    exe=cpp.with_suffix('')
    subprocess.run(['clang++','-std=c++14','-fsanitize=address,undefined',cpp,'-o',exe],check=True)
    subprocess.run([exe],check=True)
