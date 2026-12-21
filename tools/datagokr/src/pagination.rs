//! Page-number pagination planning (`pageNo` / `numOfRows`), a documented gap of
//! `scripts/api_extract.py` (docs/source-onboarding-and-intake.md 4.3.4).

/// The pages of one result set: pages `1..=pages`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct PagePlan {
    pub total_count: u64,
    pub num_of_rows: u64,
    pub pages: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PlanError {
    /// `numOfRows` is 0: no page size, no plan.
    ZeroRows,
    /// `max_pages` is 0: a guard of zero pages would refuse every result set.
    ZeroMaxPages,
    /// More pages are needed than allowed. Never truncated silently.
    TooManyPages { needed: u64, max: u64 },
}

impl PlanError {
    pub fn reason(self) -> &'static str {
        match self {
            Self::ZeroRows => "zero_num_of_rows",
            Self::ZeroMaxPages => "zero_max_pages",
            Self::TooManyPages { .. } => "max_pages_exceeded",
        }
    }
}

impl PagePlan {
    /// Plans `ceil(total_count / num_of_rows)` pages; `total_count == 0` plans zero pages.
    pub fn new(total_count: u64, num_of_rows: u64, max_pages: u64) -> Result<Self, PlanError> {
        if num_of_rows == 0 {
            return Err(PlanError::ZeroRows);
        }
        if max_pages == 0 {
            return Err(PlanError::ZeroMaxPages);
        }
        let pages = total_count.div_ceil(num_of_rows);
        if pages > max_pages {
            return Err(PlanError::TooManyPages {
                needed: pages,
                max: max_pages,
            });
        }
        Ok(Self {
            total_count,
            num_of_rows,
            pages,
        })
    }

    /// Page numbers to fetch, 1-based.
    pub fn page_numbers(&self) -> std::ops::RangeInclusive<u64> {
        1..=self.pages
    }

    /// Items a page must hold if the result set does not change while it is read: `num_of_rows`
    /// on every page but the last, the remainder on the last, 0 outside the plan.
    pub fn expected_items_on(&self, page: u64) -> u64 {
        if page == 0 || page > self.pages {
            return 0;
        }
        if page < self.pages {
            self.num_of_rows
        } else {
            self.total_count - self.num_of_rows * (self.pages - 1)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exact_multiple_and_remainder() {
        let p = PagePlan::new(30, 10, 100).unwrap();
        assert_eq!(p.pages, 3);
        assert_eq!(p.expected_items_on(3), 10);
        let p = PagePlan::new(31, 10, 100).unwrap();
        assert_eq!(p.pages, 4);
        assert_eq!(p.expected_items_on(4), 1);
        assert_eq!(p.expected_items_on(1), 10);
        assert_eq!(p.page_numbers().collect::<Vec<_>>(), [1, 2, 3, 4]);
    }

    #[test]
    fn empty_and_single_page() {
        let p = PagePlan::new(0, 10, 1).unwrap();
        assert_eq!(p.pages, 0);
        assert_eq!(p.page_numbers().count(), 0);
        assert_eq!(p.expected_items_on(1), 0);
        let p = PagePlan::new(1, 10, 1).unwrap();
        assert_eq!((p.pages, p.expected_items_on(1)), (1, 1));
        let p = PagePlan::new(10, 10, 1).unwrap();
        assert_eq!((p.pages, p.expected_items_on(1)), (1, 10));
    }

    #[test]
    fn guards() {
        assert_eq!(PagePlan::new(10, 0, 5), Err(PlanError::ZeroRows));
        assert_eq!(PagePlan::new(10, 1, 0), Err(PlanError::ZeroMaxPages));
        assert_eq!(
            PagePlan::new(101, 10, 10),
            Err(PlanError::TooManyPages {
                needed: 11,
                max: 10
            })
        );
        assert!(PagePlan::new(100, 10, 10).is_ok());
    }

    #[test]
    fn huge_values_do_not_overflow() {
        let p = PagePlan::new(u64::MAX, 1, u64::MAX).unwrap();
        assert_eq!(p.pages, u64::MAX);
        assert_eq!(p.expected_items_on(u64::MAX), 1);
        let p = PagePlan::new(u64::MAX, u64::MAX, 1).unwrap();
        assert_eq!(p.expected_items_on(1), u64::MAX);
        assert_eq!(p.expected_items_on(0), 0);
    }
}
