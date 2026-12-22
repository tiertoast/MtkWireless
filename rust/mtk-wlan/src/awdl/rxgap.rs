//! RA80V: where a missing AWDL MPDU went. Observation only.
//!
//! The trail keeps the last AWDL frames the driver refused and the last
//! Block Ack Requests. When the reorder buffer gives up on a sequence
//! number, `cause` looks it up: refused here, given up by the peer (a BAR
//! moved past it), or never seen by the host. No addresses are kept.

use super::protocol::{data_header_length, data_view};
use crate::connac2::rxd;

const BSSID: [u8; 6] = [0x00, 0x25, 0x00, 0xff, 0x94, 0x73];
pub const EVENTS: usize = 32;
pub const REASONS: usize = 11;
/// How far apart a refused frame and its gap may be.
const NEAR_US: u64 = 1_000_000;
/// "Not known" for `inner_missing`.
pub const UNKNOWN: u16 = 0xffff;

pub const NONE: u8 = 0;
pub const REFUSED: u8 = 1;
pub const PEER_BAR: u8 = 2;

#[repr(C)]
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Event {
    pub at: u64,
    pub seq: u16,
    pub tid: u8,
    pub kind: u8,
    pub reason: u8,
    pub reserved: [u8; 3],
}

#[repr(C)]
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Trail {
    pub events: [Event; EVENTS],
    pub next: u32,
    pub bars: u32,
    /// Refused AWDL frames by `rxd::Drop` code.
    pub refused: [u32; REASONS],
    /// Of those, data frames whose sequence could be read.
    pub placed: u32,
}

impl Trail {
    fn push(&mut self, event: Event) {
        self.events[self.next as usize % EVENTS] = event;
        self.next = (self.next + 1) % EVENTS as u32;
    }

    /// `raw` starts at the RX descriptor. Returns whether it was AWDL.
    pub fn refused(&mut self, raw: &[u8], reason: u32, now: u64) -> bool {
        let Some(f) = rxd::header_offset(raw).and_then(|at| raw.get(at..)) else {
            return false;
        };
        if f.len() < 24 || f[16..22] != BSSID {
            return false;
        }
        if let Some(count) = self.refused.get_mut(reason as usize) {
            *count = count.wrapping_add(1);
        }
        // QoS data to one station: it owns a sequence number of its TID.
        if f.len() >= 26 && f[0] & 0x8c == 0x88 && f[4] & 1 == 0 {
            self.placed = self.placed.wrapping_add(1);
            self.push(Event {
                at: now,
                seq: u16::from_le_bytes([f[22], f[23]]) >> 4,
                tid: f[24] & 15,
                kind: REFUSED,
                reason: reason.min(255) as u8,
                reserved: [0; 3],
            });
        }
        true
    }

    /// `f` is a control frame without its descriptor.
    pub fn block_ack_request(&mut self, f: &[u8], now: u64) -> bool {
        if f.len() < 20 || f[0] != 0x84 {
            return false;
        }
        self.bars = self.bars.wrapping_add(1);
        self.push(Event {
            at: now,
            seq: u16::from_le_bytes([f[18], f[19]]) >> 4,
            tid: f[17] >> 4,
            kind: PEER_BAR,
            ..Event::default()
        });
        true
    }

    /// `opened`: arrival of the first frame after the gap.
    pub fn cause(&self, seq: u16, tid: u8, opened: u64, now: u64) -> (u8, u8) {
        let near = |e: &&Event| {
            e.kind != NONE && e.tid == tid && e.at <= now && e.at.saturating_add(NEAR_US) >= opened
        };
        let mut found = (NONE, 0);
        for e in self.events.iter().filter(near) {
            if e.kind == REFUSED && e.seq == seq {
                return (REFUSED, e.reason);
            }
            let past = e.seq.wrapping_sub(seq) & 0xfff;
            if e.kind == PEER_BAR && (1..2048).contains(&past) {
                found = (PEER_BAR, 0);
            }
        }
        found
    }
}

/// MSDUs lost in a gap, from the AWDL counter inside the payload: `last` is
/// the newest one delivered, `f` the first frame after the gap. 0 means the
/// missing MPDU carried no AWDL data.
pub fn inner_missing(last: u16, f: &[u8]) -> u16 {
    let header = data_header_length(f);
    if header == 0 {
        return UNKNOWN;
    }
    match data_view(f, header) {
        Some((_, view)) => view.sequence.wrapping_sub(last).wrapping_sub(1) & 0xfff,
        None => UNKNOWN,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::vec::Vec;

    fn raw(fc: u8, seq: u16, tid: u8, bssid: [u8; 6]) -> Vec<u8> {
        let mut v = std::vec![0u8; 24];
        v.extend([fc, 0, 0, 0, 2, 1, 1, 1, 1, 1, 2, 9, 9, 9, 9, 9]);
        v.extend(bssid);
        v.extend((seq << 4).to_le_bytes());
        v.extend([tid, 0]);
        v
    }

    #[test]
    fn finds_a_refused_frame_by_sequence() {
        let mut t = Trail::default();
        assert!(t.refused(&raw(0x88, 100, 0, BSSID), 3, 5_000));
        assert_eq!((t.refused[3], t.placed), (1, 1));
        assert_eq!(t.cause(100, 0, 6_000, 90_000), (REFUSED, 3));
        assert_eq!(t.cause(101, 0, 6_000, 90_000), (NONE, 0));
        assert_eq!(t.cause(100, 1, 6_000, 90_000), (NONE, 0));
        // an old event of a wrapped counter does not match
        assert_eq!(t.cause(100, 0, 1_005_001, 1_100_000), (NONE, 0));
    }

    #[test]
    fn ignores_other_networks_and_short_frames() {
        let mut t = Trail::default();
        assert!(!t.refused(&raw(0x88, 1, 0, [2; 6]), 3, 1));
        assert!(!t.refused(&raw(0x88, 1, 0, BSSID)[..40], 3, 1));
        assert!(!t.refused(&[], 3, 1));
        // counted, but an action frame has no place in a TID
        assert!(t.refused(&raw(0xd0, 1, 0, BSSID), 99, 1));
        assert_eq!((t.placed, t.refused), (0, [0; REASONS]));
    }

    #[test]
    fn a_later_bar_means_the_peer_gave_up() {
        let mut t = Trail::default();
        let mut bar = [0u8; 20];
        bar[0] = 0x84;
        bar[17] = 0x50;
        bar[18..20].copy_from_slice(&(2u16 << 4).to_le_bytes());
        assert!(t.block_ack_request(&bar, 1_000));
        assert_eq!(t.cause(4095, 5, 1_100, 2_000), (PEER_BAR, 0)); // wraps
        assert_eq!(t.cause(2, 5, 1_100, 2_000), (NONE, 0)); // starts at it
        assert_eq!(t.cause(4095, 0, 1_100, 2_000), (NONE, 0));
        assert!(!t.block_ack_request(&bar[..19], 1));
        assert_eq!(t.bars, 1);
        // a frame refused here outranks the BAR
        assert!(t.refused(&raw(0x88, 4095, 5, BSSID), 5, 1_050));
        assert_eq!(t.cause(4095, 5, 1_100, 2_000), (REFUSED, 5));
    }

    #[test]
    fn ring_keeps_the_newest() {
        let mut t = Trail::default();
        for seq in 0..40 {
            t.refused(&raw(0x88, seq, 0, BSSID), 3, 10 + u64::from(seq));
        }
        assert_eq!(t.cause(7, 0, 60, 60), (NONE, 0));
        assert_eq!(t.cause(8, 0, 60, 60), (REFUSED, 3));
        assert_eq!(t.cause(39, 0, 60, 60), (REFUSED, 3));
    }

    #[test]
    fn inner_counter() {
        assert_eq!(inner_missing(5, &[]), UNKNOWN);
        assert_eq!(inner_missing(5, &raw(0x88, 1, 0, BSSID)[24..]), UNKNOWN);
        let mut f = raw(0x88, 9, 0, BSSID)[24..].to_vec();
        f.extend([0xaa, 0xaa, 3, 0, 0x17, 0xf2, 8, 0, 3, 4]);
        f.extend(4096u16.to_le_bytes()); // AWDL counter
        f.extend([0, 0, 0x86, 0xdd, 0x60, 0, 0, 0, 0, 0, 59, 64]);
        f.extend([0xfe, 0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1]);
        f.extend([0xfe, 0x80, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2]);
        assert_eq!(inner_missing(4095, &f), 0);
        assert_eq!(inner_missing(4093, &f), 2);
    }
}
