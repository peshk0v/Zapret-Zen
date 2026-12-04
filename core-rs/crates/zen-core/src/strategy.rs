//! `.bat` strategy parsing, ported from `services/strategy_parser.py`.
//!
//! The core only understands zapret2 (`winws2.exe`); the legacy v1 binary is
//! never used for launching.

pub const WINWS2_EXE: &str = "winws2.exe";

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct StrategyCommand {
    pub argv: Vec<String>,
    pub exe_name: String,
}

/// Split a command line honouring double quotes, like `strategy_parser.split_quoted`.
pub fn split_quoted(text: &str) -> Vec<String> {
    let mut tokens = Vec::new();
    let mut current = String::new();
    let mut in_quotes = false;
    for ch in text.chars() {
        match ch {
            '"' => in_quotes = !in_quotes,
            ' ' | '\t' | '\r' | '\n' if !in_quotes => {
                if !current.is_empty() {
                    tokens.push(std::mem::take(&mut current));
                }
            }
            _ => current.push(ch),
        }
    }
    if !current.is_empty() {
        tokens.push(current);
    }
    tokens
}

/// Join `^`-continued lines and drop comments (`::`, `rem `).
pub fn iter_logical_lines(text: &str) -> Vec<String> {
    let mut logical = Vec::new();
    let mut current: Vec<String> = Vec::new();
    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with("::") {
            continue;
        }
        if line.to_ascii_lowercase().starts_with("rem ") {
            continue;
        }
        if let Some(stripped) = line.strip_suffix('^') {
            current.push(stripped.trim_end().to_string());
            continue;
        }
        current.push(line.to_string());
        logical.push(
            current
                .iter()
                .filter(|part| !part.is_empty())
                .cloned()
                .collect::<Vec<_>>()
                .join(" "),
        );
        current.clear();
    }
    if !current.is_empty() {
        logical.push(
            current
                .iter()
                .filter(|part| !part.is_empty())
                .cloned()
                .collect::<Vec<_>>()
                .join(" "),
        );
    }
    logical.retain(|line| !line.is_empty());
    logical
}

/// Index of the `winws2.exe` token inside an expanded command line.
pub fn find_strategy_argv(tokens: &[String]) -> Option<usize> {
    tokens.iter().position(|token| {
        let lowered = token.to_ascii_lowercase();
        if lowered == WINWS2_EXE {
            return true;
        }
        if !lowered.ends_with(WINWS2_EXE) {
            return false;
        }
        let prefix = &lowered[..lowered.len() - WINWS2_EXE.len()];
        prefix.ends_with('\\') || prefix.ends_with('/') || lowered.starts_with('%')
    })
}

/// Expand `%NAME%`-style variables, case-insensitively, leaving unknown ones intact.
pub fn expand_variables(
    text: &str,
    variables: &std::collections::HashMap<String, String>,
) -> String {
    let mut out = String::with_capacity(text.len());
    let chars: Vec<char> = text.chars().collect();
    let mut index = 0;
    while index < chars.len() {
        if chars[index] != '%' {
            out.push(chars[index]);
            index += 1;
            continue;
        }
        // A variable token looks like %NAME%, %~dp0 or %CD%.
        let mut end = index + 1;
        while end < chars.len() && chars[end] != '%' {
            let ch = chars[end];
            let allowed = ch.is_ascii_alphanumeric() || matches!(ch, '_' | '~');
            if !allowed {
                break;
            }
            end += 1;
        }
        if end >= chars.len() || chars[end] != '%' {
            out.push(chars[index]);
            index += 1;
            continue;
        }
        let token: String = chars[index..=end].iter().collect();
        let key = token.trim_matches('%').to_ascii_uppercase();
        let replacement = variables.get(&token).cloned().or_else(|| {
            variables
                .iter()
                .find(|(name, _)| name.trim_matches('%').eq_ignore_ascii_case(&key))
                .map(|(_, value)| value.clone())
        });
        match replacement {
            Some(value) => out.push_str(&value),
            None => out.push_str(&token),
        }
        index = end + 1;
    }
    out
}

/// Find the `winws2.exe` launch line and return its arguments.
pub fn parse_strategy_text(
    text: &str,
    variables: &std::collections::HashMap<String, String>,
) -> Option<StrategyCommand> {
    for line in iter_logical_lines(text) {
        if !line.to_ascii_lowercase().contains(WINWS2_EXE) {
            continue;
        }
        let expanded = expand_variables(&line, variables);
        let tokens = split_quoted(&expanded);
        let Some(index) = find_strategy_argv(&tokens) else {
            continue;
        };
        let argv = tokens
            .into_iter()
            .skip(index + 1)
            .filter(|token| token != "^")
            .collect();
        return Some(StrategyCommand {
            argv,
            exe_name: WINWS2_EXE.to_string(),
        });
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    fn vars() -> HashMap<String, String> {
        let mut vars = HashMap::new();
        vars.insert("%BIN%".into(), r"C:\zapret\runtime\bin\".into());
        vars.insert("%LISTS%".into(), r"C:\zapret\runtime\lists\".into());
        vars
    }

    #[test]
    fn splits_quoted_tokens() {
        assert_eq!(
            split_quoted(r#"--hostlist="C:\my lists\list.txt" --new"#),
            vec!["--hostlist=C:\\my lists\\list.txt", "--new"]
        );
    }

    #[test]
    fn drops_comments_and_joins_continuations() {
        let text = "@echo off\n:: comment\nrem another\n\"%BIN%winws2.exe\" --a=1 ^\n  --b=2\n";
        let logical = iter_logical_lines(text);
        assert_eq!(logical.len(), 2);
        assert!(logical[1].ends_with("--a=1 --b=2"));
    }

    #[test]
    fn finds_exe_by_path_or_unexpanded_prefix() {
        assert_eq!(
            find_strategy_argv(&["cmd".into(), r"C:\x\bin\WINWS2.EXE".into(), "--a".into()]),
            Some(1)
        );
        assert_eq!(find_strategy_argv(&["%BIN%winws2.exe".into()]), Some(0));
        assert_eq!(find_strategy_argv(&["winws2.exe.bak".into()]), None);
    }

    #[test]
    fn expands_known_variables_and_keeps_unknown() {
        let vars = vars();
        let expanded = expand_variables(r#""%BIN%winws2.exe" "%LISTS%a.txt" "%UNKNOWN%""#, &vars);
        assert_eq!(
            expanded,
            r#""C:\zapret\runtime\bin\winws2.exe" "C:\zapret\runtime\lists\a.txt" "%UNKNOWN%""#
        );
    }

    #[test]
    fn parses_full_bat_strategy() {
        let text = "@echo off\nset \"LOCAL_VERSION=2.1\"\n\"%BIN%winws2.exe\" --filter-tcp=443 --dpi-desync=split2 --hostlist=\"%LISTS%list-general.txt\"\n";
        let parsed = parse_strategy_text(text, &vars()).expect("strategy");
        assert_eq!(parsed.exe_name, WINWS2_EXE);
        assert_eq!(
            parsed.argv,
            vec![
                "--filter-tcp=443",
                "--dpi-desync=split2",
                r"--hostlist=C:\zapret\runtime\lists\list-general.txt",
            ]
        );
    }

    #[test]
    fn returns_none_without_winws2_line() {
        assert!(parse_strategy_text("@echo off\necho hello\n", &vars()).is_none());
    }
}
