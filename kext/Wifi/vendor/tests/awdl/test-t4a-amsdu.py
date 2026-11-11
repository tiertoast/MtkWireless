"""T4a: run the production drain and transmitData with real AWDL data frames.

The aggregate is decoded with the RX parser (dataView), which follows the
iOS 26/27 captures, so TX and RX agree on the subframe format.
"""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
native = (root / "AirportMtkWlan/AirportMtkAwdlInterface.cpp").read_text()
start = native.index("    unsigned pending=queueCount, parked=0;")
drain = native[start:native.index("    if(!hal->awdlCanTransmit(channel))", start)]
start = native.index("IOReturn AirportMtkAwdlInterface::transmitData(")
start = native.index("\n{\n", start) + 1
transmit = native[start:native.index("\n}\n", start) + 3]

code = r'''
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>
#include <AWDL/AwdlTimeline.hpp>
#include <AWDL/AwdlTxRendezvous.hpp>

using IOReturn=int;
constexpr auto kIOReturnSuccess=0,kIOReturnNotFound=1,kIOReturnNotReady=2,kIOReturnAborted=3,kIOReturnBadArgument=4;
uint64_t clockUS=0;
uint64_t awdlNow(){return clockUS;}
unsigned awdlTxGuardUS(){return 0;}
size_t testAmsduMax=mtkawdl::amsduMaxLength;
size_t awdlAmsduMaxBytes(){return testAmsduMax;}
struct Packet { std::vector<uint8_t> bytes; size_t cap; unsigned id; bool chained; };
using mbuf_t=Packet *;
unsigned liveFrames=0;
void *mbuf_data(mbuf_t m){return m->bytes.data();}
size_t mbuf_pkthdr_len(mbuf_t m){return m->bytes.size();}
size_t mbuf_len(mbuf_t m){return m->bytes.size();}
size_t mbuf_maxlen(mbuf_t m){return m->cap;}
mbuf_t mbuf_next(mbuf_t m){return m->chained ? m : nullptr;}
void mbuf_setlen(mbuf_t m,size_t n){assert(n<=m->cap); m->bytes.resize(n);}
void mbuf_pkthdr_setlen(mbuf_t m,size_t n){assert(n==m->bytes.size());}
void mbuf_freem(mbuf_t m){assert(liveFrames); --liveFrames; delete m;}
constexpr int MBUF_DONTWAIT=1;
bool allocFails=false;
int mbuf_allocpacket(int how,size_t n,unsigned *chunks,mbuf_t *out){
    assert(how==MBUF_DONTWAIT && chunks && *chunks==1);
    if(allocFails) return 1;
    ++liveFrames; *out=new Packet{std::vector<uint8_t>(n,0xee),4096,1000,false}; return 0;
}
struct Sent { std::vector<uint8_t> bytes; unsigned id; };
struct MockHal {
    mtkawdl::TxGrant grant;
    std::vector<Sent> sent;
    uint16_t rate=0x87;
    IOReturn aggregateStatus=kIOReturnSuccess;
    unsigned aggregateAttempts=0;
    bool awdlCanTransmit(uint8_t){return true;}
    bool awdlTxGrantSnapshot(uint8_t,mtkawdl::TxGrant &out){out=grant;return true;}
    uint16_t awdlPeerTxRate(const uint8_t *){return rate;}
    IOReturn awdlTryTransmit(mbuf_t *packet,uint8_t,const mtkawdl::TxRendezvous *limit){
        auto m=*packet;
        assert(limit && limit->valid(grant,true,clockUS));
        if(m->bytes[0]==0x88) {
            ++aggregateAttempts;
            if(aggregateStatus==kIOReturnBadArgument) { mbuf_freem(m); *packet=nullptr; return aggregateStatus; }
            if(aggregateStatus!=kIOReturnSuccess) return aggregateStatus;
        }
        sent.push_back({m->bytes,m->id}); mbuf_freem(m); *packet=nullptr;
        return kIOReturnSuccess;
    }
};
struct TestInterface {
    static constexpr unsigned kDataQueueSize=16;
    Packet *queue[kDataQueueSize]{};
    uint64_t queueTime[kDataQueueSize]{},queueDeadline[kDataQueueSize]{};
    unsigned queueHead=13,queueCount=0;
    MockHal radio,*hal=&radio;
    mtkawdl::State state{};
    mtkawdl::Timeline awTimeline{};
    uint64_t addbaExpired=0,umiExpired=0,dataTxExpired=0;
    uint64_t addbaDeferred=0,umiDeferred=0,dataTxDeferred=0;
    uint64_t addbaSubmitted=0,umiSubmitted=0,dataTxSubmitted=0;
    uint64_t addbaFailed=0,umiFailed=0,dataTxFailed=0;
    uint64_t txRendezvousDeferred=0,txRendezvousAvoided=0,txRendezvousExpired=0,txRendezvousGuarded=0;
    uint64_t amsduFrames=0,amsduSubframes=0,amsduBytes=0,amsduAllocFailed=0;
    uint64_t amsduFallback=0,amsduRejected=0,amsduNotHT=0;
    IOReturn umiStatus=0,dataTxStatus=0;
    mbuf_t makeFrame(const uint8_t *,size_t){assert(false);return nullptr;}
    IOReturn transmitData(mbuf_t *packet,uint8_t channel,const mtkawdl::TxRendezvous &rendezvous,
                          unsigned parked,uint64_t now,unsigned &consumed)
''' + transmit + r'''
    // Plain AWDL IPv6 data frame, as output() queues it.
    void push(unsigned id,const uint8_t *peer,size_t ethLength,uint64_t expiry) {
        std::vector<uint8_t> eth(ethLength,0);
        memcpy(eth.data(),peer,6); memcpy(eth.data()+6,state.mac,6);
        eth[12]=0x86; eth[13]=0xdd; eth[14]=0x60;
        eth[18]=uint8_t((ethLength-54)>>8); eth[19]=uint8_t(ethLength-54);
        for(size_t i=54;i<ethLength;++i) eth[i]=uint8_t(i^id);
        std::vector<uint8_t> f(ethLength+26);
        assert(mtkawdl::encodeData(f.data(),f.size(),eth.data(),ethLength,uint16_t(id))==f.size());
        ++liveFrames;
        unsigned slot=(queueHead+queueCount++)%kDataQueueSize;
        queue[slot]=new Packet{f,f.size(),id,false}; queueTime[slot]=123; queueDeadline[slot]=expiry;
    }
    std::vector<unsigned> queued() const {
        std::vector<unsigned> ids;
        for(unsigned i=0;i<queueCount;++i) ids.push_back(queue[(queueHead+i)%kDataQueueSize]->id);
        return ids;
    }
    ~TestInterface(){
        for(unsigned i=0;i<queueCount;++i) mbuf_freem(queue[(queueHead+i)%kDataQueueSize]);
    }
    void run(uint64_t now,const mtkawdl::Reservation &grant) {
        constexpr uint8_t channel=149;
''' + drain + r'''
    }
};

// AWDL sequence (not the 802.11 one) of every subframe, decoded by RX.
std::vector<unsigned> subframes(const Sent &s) {
    std::vector<unsigned> ids;
    const uint8_t *f=s.bytes.data(); size_t n=s.bytes.size();
    assert(mtkawdl::validDataFrame(f,n));
    size_t at=mtkawdl::dataHeaderLength(f,n);
    while(at<n) {
        mtkawdl::DataView view{};
        size_t used=mtkawdl::dataView(f,n,at,view);
        assert(used);
        ids.push_back(view.sequence); at+=used;
    }
    assert(at==n);
    return ids;
}

const uint8_t local[]={2,1,2,3,4,5},a[]={2,1,2,3,4,6},b[]={2,1,2,3,4,7};
constexpr uint64_t start=1000000,aw=mtkawdl::awUs,end=start+16*aw;

struct Fixture {
    TestInterface t;
    mtkawdl::Reservation grant{};
    Fixture() {
        t.state.init(local,start);
        auto &sequence=t.state.sequence;
        sequence.count=4; sequence.step=3;
        sequence.channels[0]=sequence.channels[1]=149;
        sequence.channels[2]=6; sequence.channels[3]=149;
        for(unsigned i=0;i<2;++i){
            auto &p=t.state.peers[i];
            memcpy(p.mac,i?a:b,6); p.used=true; p.seen=p.epoch=start;
            p.advertisement.sequence=sequence;
        }
        // Peer A is on channel 6 in the second slot (as in the D1 test).
        t.state.peers[1].advertisement.sequence.channels[1]=6;
        grant.request(7,149,start); assert(grant.grant(7,149,300,start));
        t.radio.grant={19,start,grant.deadline,2,7,149};
        clockUS=start+12*aw;
    }
    void run(){ t.run(clockUS,grant); }
};

int main(){
    {   // Three frames to A fit 3839 B (1514+1514+600 ethernet), B splits the run.
        Fixture x;
        x.t.push(1,a,1514,end); x.t.push(2,a,1514,end); x.t.push(3,a,600,end);
        x.t.push(4,b,1514,end); x.t.push(5,a,1514,end);
        x.run();
        auto &s=x.t.radio.sent;
        assert(s.size()==3 && x.t.queued().empty());
        assert(s[0].id==1000 && s[0].bytes[0]==0x88 && s[0].bytes[24]==0x80);
        assert((subframes(s[0])==std::vector<unsigned>{1,2,3}));
        assert(s[0].bytes.size()<=mtkawdl::amsduMaxLength);
        // The aggregate keeps the first frame's 802.11 sequence number.
        assert(mtkawdl::le16(s[0].bytes.data()+22)>>4==1);
        assert(s[1].id==4 && s[2].id==5);
        assert(x.t.amsduFrames==1 && x.t.amsduSubframes==3 && x.t.dataTxSubmitted==3);
        assert(x.t.amsduBytes==s[0].bytes.size());
    }
    puts("PASS aggregate: 3 subframes in RX format, run split by another peer, queue drained in order.");
    {   // A fourth full packet would exceed the limit; two full + two full = two aggregates.
        Fixture x;
        for(unsigned i=1;i<=4;++i) x.t.push(i,a,1514,end);
        x.run();
        auto &s=x.t.radio.sent;
        assert(s.size()==2 && (subframes(s[0])==std::vector<unsigned>{1,2}) &&
               (subframes(s[1])==std::vector<unsigned>{3,4}));
    }
    {   // Upstream's 2560 B: two 1280-byte IPv6 packets never fit.
        Fixture x; testAmsduMax=2560;
        x.t.push(1,a,1294,end); x.t.push(2,a,1294,end);
        x.run();
        assert(x.t.radio.sent.size()==2 && x.t.radio.sent[0].id==1 && !x.t.amsduFrames);
        // Small packets (TCP ACK size) still aggregate up to 4 under 2560.
        for(unsigned i=3;i<=7;++i) x.t.push(i,a,74,end);
        x.run();
        assert((subframes(x.t.radio.sent[2])==std::vector<unsigned>{3,4,5,6}) && x.t.radio.sent[3].id==7);
        testAmsduMax=0;
        x.t.push(8,a,74,end); x.t.push(9,a,74,end); x.run();
        assert(x.t.radio.sent.size()==6 && x.t.amsduFrames==1);
        testAmsduMax=mtkawdl::amsduMaxLength;
    }
    puts("PASS limit: 3839 B holds two MTU packets, 2560 B does not, 0 is the L7 path.");
    {   // Below the HT rung or without a buffer: the L7 single-frame path.
        Fixture x; x.t.radio.rate=0x4c;
        x.t.push(1,a,1514,end); x.t.push(2,a,1514,end); x.run();
        assert(x.t.radio.sent.size()==2 && x.t.amsduNotHT && !x.t.amsduFrames);
        x.t.radio.rate=0x87; allocFails=true;
        x.t.push(3,a,1514,end); x.t.push(4,a,1514,end); x.run();
        assert(x.t.radio.sent.size()==4 && x.t.amsduAllocFailed==1 && !x.t.amsduFrames);
        allocFails=false;
    }
    puts("PASS fallbacks: OFDM rung and allocation failure send single frames.");
    {   // HAL does not take the aggregate: nothing is lost or reordered.
        Fixture x; x.t.radio.aggregateStatus=kIOReturnNotReady;
        x.t.push(1,a,1514,end); x.t.push(2,a,1514,end); x.t.push(3,b,600,end);
        x.run();
        assert(x.t.radio.sent.empty() && (x.t.queued()==std::vector<unsigned>{1,2,3}));
        assert(x.t.amsduFallback==1 && x.t.dataTxDeferred==1);
        x.t.radio.aggregateStatus=kIOReturnSuccess; x.run();
        assert(x.t.radio.sent.size()==2 && (subframes(x.t.radio.sent[0])==std::vector<unsigned>{1,2}));
        assert(x.t.radio.sent[1].id==3 && x.t.queued().empty());
        // Permanent rejection of the aggregate: the first frame goes alone.
        x.t.radio.aggregateStatus=kIOReturnBadArgument;
        x.t.push(4,a,1514,end); x.t.push(5,a,1514,end); x.run();
        assert(x.t.amsduRejected==1 && x.t.radio.sent[2].id==4 && x.t.radio.sent[3].id==5);
        assert(x.t.queued().empty());
    }
    puts("PASS HAL refusal: transient keeps queue order, permanent sends the frame alone.");
    {   // A deferred (parked) peer at the head stays in place; B aggregates past it.
        Fixture x; clockUS=start+4*aw;
        x.t.push(1,a,600,end); x.t.push(2,b,1514,end); x.t.push(3,b,1514,end); x.t.push(4,a,600,end);
        x.t.run(start+aw,x.grant);
        auto &s=x.t.radio.sent;
        assert(s.size()==1 && (subframes(s[0])==std::vector<unsigned>{2,3}));
        assert((x.t.queued()==std::vector<unsigned>{1,4}));
    }
    puts("PASS parked prefix: other peer's frames stay first and in order.");
    {   // An expired follower ends the aggregate; the drain expires it itself.
        Fixture x;
        x.t.push(1,a,1514,end); x.t.push(2,a,1514,clockUS); x.t.push(3,a,1514,end);
        x.run();
        auto &s=x.t.radio.sent;
        assert(s.size()==2 && s[0].id==1 && x.t.dataTxExpired==1 && s[1].id==3);
    }
    {   // A chained (multi-segment) follower is never copied.
        Fixture x;
        x.t.push(1,a,1514,end); x.t.push(2,a,1514,end);
        x.t.queue[(x.t.queueHead+1)%TestInterface::kDataQueueSize]->chained=true;
        x.run();
        assert(!x.t.amsduFrames && x.t.radio.sent.size()==2);
        assert(x.t.radio.sent[0].id==1 && x.t.radio.sent[1].id==2);
    }
    puts("PASS followers: expired or chained frames are not aggregated.");
    assert(!liveFrames);
    puts("PASS: no frame leaked or double-freed.");
}
'''

with tempfile.TemporaryDirectory(prefix="mtk-t4a-") as directory:
    source = Path(directory) / "test.cpp"
    binary = source.with_suffix("")
    source.write_text(code)
    subprocess.run(["clang++", "-std=c++14", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-I" + str(root / "include"),
                    str(source), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True, timeout=15)
