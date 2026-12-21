//! RA80N: same-band RX visits. No transport, clocks or locks here.
use mtk_common::{Error, Reader, Result, Writer};

pub const SIZE: usize = 76;
pub const OUT: u8 = 13;
pub const BACK: u8 = 14;
pub const RETRY: u8 = 15;

pub fn center(home: u8, target: u8, mask: u8) -> u8 {
    if !(36..=165).contains(&home) || home == target {
        return 0;
    }
    match target {
        36 | 40 | 44 | 48 if mask & 15 == 15 => 42,
        149 | 153 | 157 | 161 if mask & 240 == 240 => 155,
        _ => 0,
    }
}

pub fn request(buf: &mut [u8], primary: u8, width: u8, middle: u8, streams: u8) -> Result<()> {
    let delta = primary.abs_diff(middle);
    if !(36..=165).contains(&primary)
        || !(1..=2).contains(&streams)
        || !matches!((width, delta), (0, 0) | (1, 2) | (2, 2 | 6))
    {
        return Err(Error::Invalid("5 GHz switch"));
    }
    let mut w = Writer::new(buf);
    w.put(&[primary, middle, width, streams, streams])?;
    w.put(&[0; 5])?;
    w.u8(1)?;
    w.put(&[0; 6])?;
    w.put(&[width, middle])?;
    w.put(&[0; 57])
}

// Conservative EXT_CMD_RESULT contract. Require a matching sample on the
// ordinary BSS path before trying this firmware. No status inferred from seq.
pub fn reply(eid: u8, ext: u8, payload: &[u8]) -> Result<u8> {
    let mut r = Reader::new(payload);
    if eid != 0xed || ext != 0 || r.u8()? != 8 {
        return Err(Error::Invalid("channel response"));
    }
    r.skip(3)?;
    Ok(if r.le32()? == 0 { 1 } else { 2 })
}

pub fn rested(now: u64, returned: u64) -> bool {
    returned == 0 || now.saturating_sub(returned) >= 100_000
}

/// Keep the same 3 ms post-ROC guard as SCC. The firmware does not
/// provide a separate RF position notification on an abort.
pub fn settled(now: u64, left: u64) -> bool {
    left == 0 || now.saturating_sub(left) >= 3_000
}

#[repr(C)]
#[derive(Default, Debug)]
pub struct Clock {
    pub since: u64,
    pub dwell_ms: u32,
    pub phase: u8,
}

pub const POLL: u8 = 0;
pub const OPEN: u8 = 1;
pub const CLOSE: u8 = 2;
pub const SKIP: u8 = 3;
pub const HOME: u8 = 4;
pub const UNCERTAIN: u8 = 5;

pub fn stale(now: u64, queued: u64) -> bool {
    now < queued || now.saturating_sub(queued) >= 25_000
}

impl Clock {
    fn enter(&mut self, now: u64, phase: u8, action: u8) -> u8 {
        self.since = now;
        self.phase = phase;
        action
    }

    /// The caller serializes the inputs. 0 = pending, 1 = positive, 2 = failure.
    /// A canceled departure still needs an ordered return, even without a reply.
    pub fn step(&mut self, now: u64, cancel: bool, empty: bool, pm: u8, response: u8) -> u8 {
        let age = now.saturating_sub(self.since);
        let expired = age >= 40_000 || now < self.since;
        match self.phase {
            0 => {
                if cancel || pm > 1 || stale(now, self.since) || self.dwell_ms == 0 {
                    return SKIP;
                }
                if empty && pm == 1 {
                    self.dwell_ms = self.dwell_ms.min(300);
                    return self.enter(now, OUT, OUT);
                }
            }
            OUT => {
                // Consume an in-flight reply before returning, even on cancellation.
                if expired || response > 1 || (cancel && response == 1) {
                    return self.enter(now, BACK, BACK);
                }
                if response == 1 {
                    return self.enter(now, OPEN, OPEN);
                }
            }
            OPEN => {
                if cancel || now < self.since || age >= u64::from(self.dwell_ms) * 1000 {
                    return self.enter(now, CLOSE, CLOSE);
                }
            }
            CLOSE => {
                if empty || age >= 10_000 || now < self.since {
                    return self.enter(now, BACK, BACK);
                }
            }
            BACK | RETRY => {
                if !expired && response == 1 {
                    return HOME;
                }
                if expired || response > 1 {
                    if self.phase == RETRY {
                        return UNCERTAIN;
                    }
                    return self.enter(now, RETRY, RETRY);
                }
            }
            _ => return UNCERTAIN,
        }
        POLL
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn channels() {
        assert_eq!(center(100, 44, 15), 42);
        assert_eq!(center(36, 44, 15), 42);
        assert_eq!(center(44, 44, 255), 0);
        assert_eq!(center(6, 44, 255), 0);
        assert_eq!(center(100, 149, 240), 155);
        for ch in 0..=255 {
            assert_eq!(center(100, ch, 0b11101110), 0);
        }
        assert_eq!(center(100, 52, 255), 0);
    }

    #[test]
    fn wire() {
        let mut b = [0xff; SIZE];
        request(&mut b, 44, 2, 42, 2).unwrap();
        assert_eq!(
            &b[..19],
            &[44, 42, 2, 2, 2, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 2, 42]
        );
        assert!(b[19..].iter().all(|v| *v == 0));
        request(&mut b, 100, 2, 106, 2).unwrap();
        for n in 0..SIZE {
            assert!(request(&mut b[..n], 100, 2, 106, 2).is_err());
        }
        assert!(request(&mut b, 100, 2, 42, 2).is_err());
        assert!(request(&mut b, 100, 2, 106, 0).is_err());
    }

    #[test]
    fn replies() {
        let mut b = [8, 0, 0, 0, 0, 0, 0, 0];
        for n in 0..8 {
            assert!(reply(237, 0, &b[..n]).is_err());
        }
        assert_eq!(reply(237, 0, &b), Ok(1));
        assert!(reply(1, 0, &b).is_err());
        assert!(reply(237, 1, &b).is_err());
        b[7] = 1;
        assert_eq!(reply(237, 0, &b), Ok(2));
        b[0] = 7;
        assert!(reply(237, 0, &b).is_err());
    }

    fn clock() -> Clock {
        Clock {
            since: 1,
            dwell_ms: 999,
            phase: 0,
        }
    }

    #[test]
    fn gate_and_cap() {
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 0, 0), POLL);
        assert_eq!(c.step(3, false, false, 1, 0), POLL);
        assert_eq!(c.step(4, false, true, 1, 0), OUT);
        assert_eq!(c.step(10, false, true, 1, 1), OPEN);
        assert_eq!(c.dwell_ms, 300);
        assert_eq!(c.step(300009, false, true, 1, 0), POLL);
        assert_eq!(c.step(300010, false, false, 1, 0), CLOSE);
        assert_eq!(c.step(310009, false, false, 1, 0), POLL);
        assert_eq!(c.step(310010, false, false, 1, 0), BACK);
        assert_eq!(c.step(310011, false, true, 1, 1), HOME);
        assert!(!rested(410010, 310011));
        assert!(rested(410011, 310011));
        assert!(!rested(0, u64::MAX));
    }

    #[test]
    fn missing_and_late() {
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 1, 0), OUT);
        assert_eq!(c.step(40002, false, true, 1, 1), BACK);
        assert_eq!(c.step(80002, false, true, 1, 0), RETRY);
        assert_eq!(c.step(120002, false, true, 1, 1), UNCERTAIN);
    }

    #[test]
    fn preemption() {
        assert!(stale(1, 2));
        assert!(stale(25_005, 5));
        assert!(!stale(25_004, 5));
        assert!(!settled(3099, 100));
        assert!(settled(3100, 100));
        assert!(!settled(0, 100));
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 1, 0), OUT);
        assert_eq!(c.step(3, true, true, 1, 0), POLL);
        assert_eq!(c.step(40002, true, true, 1, 0), BACK);
        assert_eq!(c.step(40003, true, true, 1, 1), HOME);
    }

    #[test]
    fn revoke() {
        assert_eq!(clock().step(2, true, true, 1, 0), SKIP);
        assert_eq!(clock().step(2, false, true, 2, 0), SKIP);
        assert_eq!(clock().step(25001, false, true, 0, 0), SKIP);
        let mut c = clock();
        assert_eq!(c.step(2, false, true, 1, 0), OUT);
        assert_eq!(c.step(3, true, true, 1, 1), BACK);
        assert_eq!(c.step(4, true, true, 1, 2), RETRY);
        assert_eq!(c.step(5, true, true, 1, 1), HOME);
        let mut c = clock();
        c.phase = OPEN;
        assert_eq!(c.step(2, true, false, 1, 0), CLOSE);
        assert_eq!(c.step(3, true, true, 1, 0), BACK);
    }
}
