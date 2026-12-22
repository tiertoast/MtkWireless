#!/usr/bin/env python3
"""RA80G: host test of the AWDL RX Block Ack reorder buffer.

Compiles the production rxReorder* functions and awdlRxReorderUS from
AirportMtkAwdlInterface.cpp (and the struct/counter declarations from the
header) against a model receive() that records the MPDU sequence it
delivers. ASan/UBSan check every copy is freed exactly once.
"""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[1]
vendor = root / 'kext/Wifi/vendor/AirportMtkWlan'
source = (vendor / 'AirportMtkAwdlInterface.cpp').read_text()
header = (vendor / 'AirportMtkAwdlInterface.hpp').read_text()


def function(signature):
    start = source.index(signature)
    return source[start:source.index('\n}\n', start) + 3]


start = header.index('    struct RxReorderFrame {')
fields = header[start:header.index('    void rxReorderStart(', start)]
helper = function('static uint32_t awdlRxReorderUS()')
methods = ''
names = ['rxReorderFreeSlot', 'rxReorderRelease', 'rxReorderDrain', 'rxReorderFlush', 'rxReorderReset',
         'rxReorderStart', 'rxReorderStop', 'rxReorderInput']
for name in names:
    start = source.index('AirportMtkAwdlInterface::' + name + '(')
    start = source.rindex('\n', 0, start) + 1
    methods += source[start:source.index('\n}\n', start) + 3]

code = r'''
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <strings.h>
#include <vector>
static int bootArg=-1;
static bool PE_parse_boot_argn(const char *,void *v,int) { if(bootArg<0) return false; *(int *)v=bootArg; return true; }
static unsigned live=0;
static bool failAlloc=false;
static void *IOMalloc(size_t n) { if(failAlloc) return nullptr; ++live; return ::operator new(n); }
static void IOFree(void *p,size_t) { assert(live); --live; ::operator delete(p); }
static uint64_t clockUS=1000000;
static uint64_t awdlNow() { return clockUS; }
namespace mtkawdl { inline uint16_t le16(const uint8_t *p) { return uint16_t(p[0]|p[1]<<8); } }
''' + helper + r'''
struct Delivered { uint16_t seq; uint8_t tid; bool bypass; };
struct AirportMtkAwdlInterface {
    struct { uint8_t mac[6]{2,1,2,3,4,5}; } state;
    uint64_t dataRxFrames=0;
    std::vector<Delivered> out;
''' + fields + r'''
    void rxReorderStart(const uint8_t*,uint8_t,uint16_t,uint64_t);
    void rxReorderStop(const uint8_t*,uint8_t,uint64_t);
    void rxReorderReset();
    void rxReorderFlush(uint64_t);
    void rxReorderRelease(RxReorder&,uint64_t);
    void rxReorderDrain(RxReorder&,uint64_t);
    void rxReorderFreeSlot(RxReorderSlot&);
    struct Gap { uint16_t seq; unsigned count; uint8_t kind; uint64_t previous, opened; };
    std::vector<Gap> gaps;
    void rxReorderNoteGap(const RxReorder &r,unsigned count,uint8_t kind,uint64_t) {
        const auto &next=r.slots[(r.head+count)&63];
        gaps.push_back({r.head,count,kind,r.headAt,next.first ? next.received : 0});
    }
    bool rxReorderInput(const uint8_t*,size_t,uint8_t,int8_t,uint64_t);
    // Model of receive(): counts the frame, runs the reorder layer exactly
    // as the production data arm does, then "delivers" it.
    static bool receive(void *context,const uint8_t *f,size_t n,uint8_t channel,int8_t rssi) {
        auto self=static_cast<AirportMtkAwdlInterface *>(context);
        ++self->dataRxFrames;
        bool bypass=self->rxReorderBypass; self->rxReorderBypass=false;
        if(!bypass && self->rxReorderInput(f,n,channel,rssi,awdlNow())) return true;
        self->out.push_back({uint16_t(mtkawdl::le16(f+22)>>4),uint8_t(f[24]&15),bypass});
        return true;
    }
    ~AirportMtkAwdlInterface() { rxReorderReset(); }
};
''' + methods + r'''
static const uint8_t peer[6]={2,9,8,7,6,5}, other[6]={2,9,8,7,6,6};
static std::vector<uint8_t> frame(uint16_t seq,uint8_t tid=0,const uint8_t *from=peer,size_t body=100) {
    std::vector<uint8_t> f(26+body,0);
    f[0]=0x88; f[1]=0; memcpy(&f[4],"\x02\x01\x02\x03\x04\x05",6); memcpy(&f[10],from,6); memcpy(&f[16],from,6);
    uint16_t sc=uint16_t(seq<<4); f[22]=uint8_t(sc); f[23]=uint8_t(sc>>8); f[24]=tid;
    return f;
}
static void rx(AirportMtkAwdlInterface &d,uint16_t seq,uint8_t tid=0,const uint8_t *from=peer) {
    auto f=frame(seq,tid,from); AirportMtkAwdlInterface::receive(&d,f.data(),f.size(),44,-50);
}
static std::vector<uint16_t> seqs(const AirportMtkAwdlInterface &d) {
    std::vector<uint16_t> v; for(auto &x:d.out) v.push_back(x.seq); return v;
}
static void expect(const AirportMtkAwdlInterface &d,std::vector<uint16_t> want,const char *what) {
    auto got=seqs(d);
    if(got!=want) {
        printf("FAIL %s: got",what); for(auto s:got) printf(" %u",s); printf(" want"); for(auto s:want) printf(" %u",s); puts("");
        assert(false);
    }
}
int main() {
    { // No session: everything passes through untouched (as before RA80G).
        AirportMtkAwdlInterface d; rx(d,5); rx(d,3); rx(d,4);
        expect(d,{5,3,4},"no-session"); assert(!live && d.dataRxFrames==3);
    }
    { // In order: fast path, no copies.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,10,clockUS);
        for(uint16_t s=10;s<20;++s) rx(d,s);
        expect(d,{10,11,12,13,14,15,16,17,18,19},"in-order");
        assert(!live && d.rxReorderBuffered==0 && d.rxReorderInOrder==10 && d.dataRxFrames==10);
    }
    { // The observed failure: MPDU 3173 retransmitted after 3174..3177.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,3171,clockUS);
        rx(d,3171); rx(d,3172); rx(d,3174); rx(d,3175); rx(d,3176); rx(d,3177);
        expect(d,{3171,3172},"held");
        assert(live==4 && d.rxReorderBuffered==4);
        clockUS+=2500; rx(d,3173);
        expect(d,{3171,3172,3173},"filler-first");
        d.rxReorderFlush(clockUS);
        expect(d,{3171,3172,3173,3174,3175,3176,3177},"filled");
        assert(!live && d.rxReorderReleased==4 && d.rxReorderMaxHeldUS==2500 && d.dataRxFrames==7);
        assert(!d.out[2].bypass); for(size_t i=3;i<d.out.size();++i) assert(d.out[i].bypass);
    }
    { // A hole the peer never fills is skipped after the timeout, not before.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,0); rx(d,2); rx(d,3);
        clockUS+=99999; d.rxReorderFlush(clockUS); expect(d,{0},"before-timeout");
        clockUS+=1; d.rxReorderFlush(clockUS); expect(d,{0,2,3},"after-timeout");
        assert(!live && d.rxReorderTimedOut==1 && d.rxReorderHolesSkipped==1);
        // The late MPDU then goes straight to the replay window.
        rx(d,1); expect(d,{0,2,3,1},"late"); assert(d.rxReorderLate==1 && !live);
        rx(d,4); expect(d,{0,2,3,1,4},"resume");
    }
    { // RA80V: every gap is noted once, with its neighbours' arrival.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        const uint64_t t=clockUS;
        rx(d,0); clockUS+=10; rx(d,3); clockUS+=100000; d.rxReorderFlush(clockUS);
        assert(d.gaps.size()==1 && d.gaps[0].seq==1 && d.gaps[0].count==2 && d.gaps[0].kind==0);
        assert(d.gaps[0].previous==t && d.gaps[0].opened==t+10 && d.rxReorderHolesSkipped==2);
        rx(d,6); rx(d,4+64+4);  // slides over 4, 5 and then 7, 8
        assert(d.gaps.size()==3 && d.gaps[1].seq==4 && d.gaps[1].count==2 && d.gaps[1].kind==1 && d.gaps[1].opened);
        assert(d.gaps[2].seq==7 && d.gaps[2].count==2 && !d.gaps[2].opened && d.rxReorderWindowSkipped==4);
        d.rxReorderStop(peer,0,clockUS);
        assert(d.gaps.size()==4 && d.gaps[3].kind==2 && d.gaps[3].seq==9 && !live);
    }
    { // Two holes timing out at different moments.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,100,clockUS);
        rx(d,101); clockUS+=50000; rx(d,103);
        clockUS+=50000; d.rxReorderFlush(clockUS); expect(d,{101},"first-hole");
        clockUS+=50000; d.rxReorderFlush(clockUS); expect(d,{101,103},"second-hole");
        assert(d.rxReorderTimedOut==2 && d.rxReorderHolesSkipped==2 && !live);
    }
    { // A second frame with a held sequence is kept with it (A-MSDU
      // subframe; a true duplicate is the MSDU replay window's job).
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,0); rx(d,2); rx(d,2); assert(d.rxReorderSubframes==1 && live==2);
        rx(d,0); assert(d.rxReorderSubframes==2);
        rx(d,1); d.rxReorderFlush(clockUS); expect(d,{0,0,1,2,2},"same-seq");
        assert(!live);
    }
    { // RA80G-2, observed on hardware 7 Dec 22:34: the MT7922 hands up each
      // A-MSDU subframe as its own frame with the MPDU's sequence. None may
      // be dropped, and the filler's subframes precede the run it unblocks.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,0); rx(d,0); rx(d,2); rx(d,2); rx(d,3); rx(d,3);
        expect(d,{0,0},"amsdu-held"); assert(live==4);
        rx(d,1); rx(d,1); expect(d,{0,0,1,1},"amsdu-filler");
        rx(d,4); expect(d,{0,0,1,1,2,2,3,3,4},"amsdu-run"); assert(!live);
        rx(d,4); rx(d,5); rx(d,5); expect(d,{0,0,1,1,2,2,3,3,4,4,5,5},"amsdu-inorder");
        assert(!live && d.rxReorderLate==0);
    }
    { // A runaway chain is bounded: the 17th frame of one sequence passes.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        for(int i=0;i<17;++i) rx(d,1);
        expect(d,{1},"chain-full"); assert(d.rxReorderChainFull==1 && live==16);
        rx(d,0); d.rxReorderFlush(clockUS);
        assert(d.out.size()==18 && !live);
    }
    { // Beyond the 64 window: slide it, releasing what is held, skipping gaps.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,1); rx(d,2); rx(d,70);
        // head moves to 70-63=7: 1,2 released (0 skipped), 3..6 skipped; 70 held.
        expect(d,{1,2},"slide"); assert(live==1 && d.rxReorderWindowSkipped>=5);
        for(uint16_t s=7;s<70;++s) rx(d,s);
        d.rxReorderFlush(clockUS);
        auto v=seqs(d); assert(v.size()==2+64 && v.back()==70); assert(!live);
    }
    { // 12-bit wrap.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,4094,clockUS);
        rx(d,4094); rx(d,0); rx(d,1); rx(d,4095);
        expect(d,{4094,4095},"wrap-filler"); d.rxReorderFlush(clockUS);
        expect(d,{4094,4095,0,1},"wrap"); assert(!live);
    }
    { // A sender that restarts its sequence far behind is followed.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,2000,clockUS);
        rx(d,2000); rx(d,2002); rx(d,500);
        expect(d,{2000,2002,500},"resync"); assert(d.rxReorderResync==1 && !live);
        rx(d,501); expect(d,{2000,2002,500,501},"after-resync");
    }
    { // TIDs and peers are independent; multicast, other TIDs and non-QoS pass.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,0); rx(d,2); rx(d,7,5); rx(d,9,0,other);
        auto f=frame(3); f[0]=0x08; AirportMtkAwdlInterface::receive(&d,f.data(),f.size(),44,-50);
        auto g=frame(4); g[4]=0x33; AirportMtkAwdlInterface::receive(&d,g.data(),g.size(),44,-50);
        expect(d,{0,7,9,3,4},"independent"); assert(live==1);
        rx(d,1); d.rxReorderFlush(clockUS); expect(d,{0,7,9,3,4,1,2},"independent-fill"); assert(!live);
    }
    { // DELBA drains in order; a new ADDBA restarts at its SSN.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,0); rx(d,3); rx(d,2);
        d.rxReorderStop(peer,0,clockUS); expect(d,{0,2,3},"delba");
        assert(!live); rx(d,9); expect(d,{0,2,3,9},"after-delba");
        d.rxReorderStart(peer,0,50,clockUS); rx(d,51); rx(d,50); d.rxReorderFlush(clockUS);
        expect(d,{0,2,3,9,50,51},"readdba");
        assert(!live && d.rxReorderSessions==2);
    }
    { // Eviction when all 8 sessions are busy hands over the oldest's frames.
        AirportMtkAwdlInterface d;
        for(uint8_t t=0;t<8;++t) { d.rxReorderStart(peer,t,0,clockUS+t); }
        rx(d,1,0); assert(live==1);
        clockUS+=10; d.rxReorderStart(other,0,0,clockUS);
        expect(d,{1},"evict"); assert(!live);
    }
    { // Reset frees everything held without delivering it.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,1); rx(d,2); assert(live==2); d.rxReorderReset(); assert(!live && d.out.empty());
        rx(d,3); expect(d,{3},"after-reset");
    }
    { // Allocation failure falls back to immediate delivery.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        failAlloc=true; rx(d,1); failAlloc=false;
        expect(d,{1},"alloc-fail"); assert(d.rxReorderAllocFailed==1 && !live);
    }
    { // Idle >1 s: the next frame starts a fresh window.
        AirportMtkAwdlInterface d; d.rxReorderStart(peer,0,0,clockUS);
        rx(d,0); clockUS+=1500000; rx(d,40); rx(d,41); expect(d,{0,40,41},"idle"); assert(!live);
    }
    assert(!live);
    puts("PASS rx-reorder: in-order fast path, observed 3173 retransmission, A-MSDU subframes split by the MT7922 (none dropped, filler first), chain bound, timeouts, duplicates, late frames, window slide, wrap, resync, independence, DELBA/ADDBA, eviction, reset, alloc failure, idle");
    return 0;
}
'''
with tempfile.TemporaryDirectory(prefix='mtk-rx-reorder-') as tmp:
    test = Path(tmp) / 'test.cpp'
    test.write_text(code)
    subprocess.run(['clang++', '-std=c++17', '-Wall', '-Wextra', '-Werror', '-Wno-unused-function',
                    '-fsanitize=address,undefined', '-o', str(Path(tmp) / 'test'), str(test)], check=True)
    subprocess.run([str(Path(tmp) / 'test')], check=True)
