//! NFQUEUE number allocation for `nfqws2 --qnum=`.
//!
//! Upstream examples use queue 200. Hard-coding it breaks when another
//! interception tool (or a second Zapret Zen instance) already owns the queue,
//! so the allocator walks a small range and asks the platform whether a number
//! is free.

/// First queue number tried, matching the upstream examples.
pub const DEFAULT_QNUM: u16 = 200;
/// Last queue number tried before giving the caller a clear error.
pub const LAST_QNUM: u16 = 299;

/// Picks the first free queue number in an inclusive range.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct QnumAllocator {
    start: u16,
    end: u16,
}

impl Default for QnumAllocator {
    fn default() -> Self {
        Self::new(DEFAULT_QNUM, LAST_QNUM)
    }
}

impl QnumAllocator {
    pub fn new(start: u16, end: u16) -> Self {
        let (start, end) = if start <= end {
            (start, end)
        } else {
            (end, start)
        };
        Self { start, end }
    }

    pub fn range(&self) -> (u16, u16) {
        (self.start, self.end)
    }

    /// Return the first number for which `in_use` is false.
    pub fn allocate<F>(&self, mut in_use: F) -> Option<u16>
    where
        F: FnMut(u16) -> bool,
    {
        (self.start..=self.end).find(|qnum| !in_use(*qnum))
    }

    /// Convenience for callers that already collected the used numbers.
    pub fn allocate_avoiding(&self, used: &[u16]) -> Option<u16> {
        self.allocate(|qnum| used.contains(&qnum))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_range_starts_at_upstream_example() {
        let allocator = QnumAllocator::default();
        assert_eq!(allocator.range(), (200, 299));
        assert_eq!(allocator.allocate_avoiding(&[]), Some(200));
    }

    #[test]
    fn allocation_skips_queues_that_are_already_open() {
        let allocator = QnumAllocator::default();
        assert_eq!(allocator.allocate_avoiding(&[200, 201, 203]), Some(202));
    }

    #[test]
    fn allocation_returns_none_when_the_range_is_exhausted() {
        let allocator = QnumAllocator::new(10, 12);
        assert_eq!(allocator.allocate_avoiding(&[10, 11, 12]), None);
    }

    #[test]
    fn reversed_bounds_are_normalised() {
        let allocator = QnumAllocator::new(12, 10);
        assert_eq!(allocator.range(), (10, 12));
    }
}
