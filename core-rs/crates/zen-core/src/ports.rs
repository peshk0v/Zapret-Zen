//! Port-range arithmetic used by the VPN-priority safeguard
//! (`ProcessManager._exclude_udp_ports_from_command`).

/// Inclusive port range.
pub type PortRange = (u16, u16);

pub fn parse_port_ranges(value: &str) -> Vec<PortRange> {
    let mut ranges = Vec::new();
    let mut seen = std::collections::BTreeSet::new();
    for raw in value.split([' ', ',', ';', '\t', '\n', '\r']) {
        let token = raw.trim();
        if token.is_empty() {
            continue;
        }
        let (left, right) = match token.split_once('-') {
            Some((left, right)) => (left, right),
            None => (token, token),
        };
        let (Ok(mut start), Ok(mut end)) = (left.parse::<i32>(), right.parse::<i32>()) else {
            continue;
        };
        if start > end {
            std::mem::swap(&mut start, &mut end);
        }
        if start < 1 || end > 65535 {
            continue;
        }
        let item = (start as u16, end as u16);
        if seen.insert(item) {
            ranges.push(item);
        }
    }
    ranges
}

pub fn format_port_ranges(ranges: &[PortRange]) -> String {
    ranges
        .iter()
        .map(|(start, end)| {
            if start == end {
                start.to_string()
            } else {
                format!("{start}-{end}")
            }
        })
        .collect::<Vec<_>>()
        .join(",")
}

pub fn subtract_port_ranges(ranges: &[PortRange], excluded: &[PortRange]) -> Vec<PortRange> {
    let mut result = Vec::new();
    for &(start, end) in ranges {
        let mut segments = vec![(start, end)];
        for &(ex_start, ex_end) in excluded {
            let mut next = Vec::new();
            for (seg_start, seg_end) in segments {
                if ex_end < seg_start || ex_start > seg_end {
                    next.push((seg_start, seg_end));
                    continue;
                }
                if seg_start < ex_start {
                    next.push((seg_start, ex_start.saturating_sub(1)));
                }
                if ex_end < seg_end {
                    next.push((ex_end.saturating_add(1), seg_end));
                }
            }
            segments = next;
        }
        result.extend(segments.into_iter().filter(|(start, end)| start <= end));
    }
    result
}

/// Rewrite `--wf-udp-out=`, `--wf-udp=` and `--filter-udp=` arguments so they no
/// longer cover the excluded ports. Falls back to `12` (an always-free port)
/// when nothing is left, matching the Python behaviour.
pub fn exclude_udp_ports(args: &[String], excluded: &[PortRange]) -> Vec<String> {
    const PREFIXES: [&str; 3] = ["--wf-udp-out=", "--wf-udp=", "--filter-udp="];
    if excluded.is_empty() {
        return args.to_vec();
    }
    args.iter()
        .map(|arg| {
            let Some(prefix) = PREFIXES.iter().find(|prefix| arg.starts_with(**prefix)) else {
                return arg.clone();
            };
            let value = &arg[prefix.len()..];
            let parsed = parse_port_ranges(value);
            if parsed.is_empty() {
                return arg.clone();
            }
            let filtered = subtract_port_ranges(&parsed, excluded);
            let value = if filtered.is_empty() {
                "12".to_string()
            } else {
                format_port_ranges(&filtered)
            };
            format!("{prefix}{value}")
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    #[test]
    fn parses_and_sorts_single_and_ranges() {
        assert_eq!(
            parse_port_ranges("443, 1000-1010;500"),
            vec![(443, 443), (1000, 1010), (500, 500)]
        );
        assert_eq!(parse_port_ranges("0,70000,abc"), vec![]);
        assert_eq!(parse_port_ranges("1010-1000"), vec![(1000, 1010)]);
    }

    #[test]
    fn formats_compactly() {
        assert_eq!(
            format_port_ranges(&[(443, 443), (1000, 1010)]),
            "443,1000-1010"
        );
    }

    #[test]
    fn subtracts_middle_and_edges() {
        assert_eq!(
            subtract_port_ranges(&[(100, 200)], &[(150, 160)]),
            vec![(100, 149), (161, 200)]
        );
        assert_eq!(
            subtract_port_ranges(&[(100, 200)], &[(1, 100)]),
            vec![(101, 200)]
        );
        assert_eq!(
            subtract_port_ranges(&[(100, 200)], &[(200, 300)]),
            vec![(100, 199)]
        );
        assert_eq!(subtract_port_ranges(&[(100, 200)], &[(100, 200)]), vec![]);
    }

    #[test]
    fn rewrites_only_udp_filter_args() {
        let input = args(&[
            "--filter-tcp=443",
            "--wf-udp-out=443-500",
            "--filter-udp=1000",
        ]);
        let output = exclude_udp_ports(&input, &[(443, 450)]);
        assert_eq!(output[0], "--filter-tcp=443");
        assert_eq!(output[1], "--wf-udp-out=451-500");
        assert_eq!(output[2], "--filter-udp=1000");
    }

    #[test]
    fn empty_result_falls_back_to_free_port() {
        let output = exclude_udp_ports(&args(&["--wf-udp=443"]), &[(443, 443)]);
        assert_eq!(output[0], "--wf-udp=12");
    }
}
