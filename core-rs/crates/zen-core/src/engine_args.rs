//! Launch the zapret2 engine through an `@command.args` file.
//!
//! The engine accepts `@<config_file>` as its only argument and reads the rest
//! of the command line from that file. This avoids the Windows `CreateProcess`
//! limit (~32767 characters) when composed routing rules make the command
//! line long. Mirrors `src/zapret_zen/services/engine_args.py`.

use std::path::{Path, PathBuf};

use crate::error::{CoreError, Result};

pub const CONFIG_FILENAME: &str = "command.args";
/// Conservative threshold below the Windows `CreateProcess` limit.
#[cfg(target_os = "windows")]
pub const COMMAND_LINE_LIMIT: usize = 28_000;
/// POSIX passes argv directly (`ARG_MAX` is ~2 MiB). The engine's
/// `@command.args` parser, however, reads at most `MAX_CONFIG_FILE_SIZE`
/// (16 KiB in zapret2), so on Linux a long routing command must never be
/// moved into a file: it would be truncated (`wordexp` fails or profiles are
/// silently dropped). Keep a generous direct-argv cap instead.
#[cfg(not(target_os = "windows"))]
pub const COMMAND_LINE_LIMIT: usize = 1_000_000;

fn is_safe_char(ch: char) -> bool {
    ch.is_ascii_alphanumeric() || "_./:=+,@%-".contains(ch)
}

/// Quote one argument for the engine's `wordexp`-based file parser.
pub fn quote_arg(arg: &str) -> String {
    if !arg.is_empty() && arg.chars().all(is_safe_char) {
        return arg.to_string();
    }
    if !arg.contains('\'') {
        return format!("'{arg}'");
    }
    let escaped = arg
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
        .replace('$', "\\$")
        .replace('`', "\\`");
    format!("\"{escaped}\"")
}

/// The file body: one quoted argument per line, trailing newline.
pub fn format_args_file(argv: &[String]) -> String {
    let lines: Vec<String> = argv.iter().map(|arg| quote_arg(arg)).collect();
    let mut text = lines.join("\n");
    if !lines.is_empty() {
        text.push('\n');
    }
    text
}

/// Write `argv` to `path` and return it.
pub fn write_args_file(path: &Path, argv: &[String]) -> Result<PathBuf> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
    }
    std::fs::write(path, format_args_file(argv)).map_err(|error| CoreError::io(path, error))?;
    Ok(path.to_path_buf())
}

/// `[exe, "@<absolute config path>"]` — the only form the engine accepts.
pub fn build_launch_command(executable: &str, args_path: &Path) -> Vec<String> {
    let resolved = std::fs::canonicalize(args_path).unwrap_or_else(|_| args_path.to_path_buf());
    vec![executable.to_string(), format!("@{}", resolved.display())]
}

/// Estimated command-line length (program plus arguments separated by spaces).
pub fn command_line_length(program: &Path, argv: &[String]) -> usize {
    let program_len = program.to_string_lossy().chars().count();
    argv.iter()
        .map(|arg| arg.chars().count() + 1)
        .sum::<usize>()
        + program_len
}

/// When the command line is too long, write `root/command.args` and return the
/// short `[exe, "@file"]` argv. Returns `None` when the argv fits as is.
///
/// On POSIX this never writes a file: argv handles long commands directly,
/// while `nfqws2` reads only the first 16 KiB of `@command.args`.
pub fn maybe_launch_via_file(
    root: &Path,
    executable: &Path,
    argv: &[String],
) -> Result<Option<(Vec<String>, PathBuf)>> {
    #[cfg(not(target_os = "windows"))]
    {
        let length = command_line_length(executable, argv);
        let _ = root;
        if length > COMMAND_LINE_LIMIT {
            return Err(CoreError::InvalidInput(format!(
                "engine command line is too long for argv: {length} characters"
            )));
        }
        return Ok(None);
    }
    #[cfg(target_os = "windows")]
    {
        if command_line_length(executable, argv) <= COMMAND_LINE_LIMIT {
            return Ok(None);
        }
        let args_path = write_args_file(&root.join(CONFIG_FILENAME), argv)?;
        let launch = build_launch_command(&executable.to_string_lossy(), &args_path);
        Ok(Some((launch, args_path)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn safe_arguments_are_not_quoted() {
        assert_eq!(quote_arg("--filter-tcp=443"), "--filter-tcp=443");
        assert_eq!(quote_arg("C:\\bin\\winws2.exe"), "'C:\\bin\\winws2.exe'");
        assert_eq!(quote_arg("two words"), "'two words'");
        assert_eq!(quote_arg(""), "''");
    }

    #[test]
    fn single_quotes_use_double_quoted_escaping() {
        assert_eq!(quote_arg("it's $HOME"), "\"it's \\$HOME\"");
    }

    #[test]
    fn args_file_has_one_argument_per_line() {
        let argv = vec![
            "--filter-tcp=443".to_string(),
            "--hostlist-domains=a.example,b.example".to_string(),
            "--name=route with space".to_string(),
        ];
        let body = format_args_file(&argv);
        assert_eq!(
            body,
            "--filter-tcp=443\n--hostlist-domains=a.example,b.example\n'--name=route with space'\n"
        );
    }

    #[cfg(target_os = "windows")]
    #[test]
    fn long_command_is_switched_to_an_args_file() {
        let root = std::env::temp_dir().join(format!("zen-engine-args-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let argv = vec!["x".repeat(COMMAND_LINE_LIMIT + 10)];
        let exe = Path::new("winws2.exe");
        let result = maybe_launch_via_file(&root, exe, &argv).unwrap();
        let (launch, path) = result.expect("long command must use @command.args");
        assert_eq!(launch.len(), 2);
        assert!(launch[1].starts_with('@'));
        assert!(launch[1].ends_with("command.args"));
        assert!(path.is_file());
        assert_eq!(
            std::fs::read_to_string(path).unwrap(),
            format_args_file(&argv)
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[cfg(not(target_os = "windows"))]
    #[test]
    fn long_command_stays_direct_on_posix() {
        let root =
            std::env::temp_dir().join(format!("zen-engine-args-posix-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        // The real routing command (two .bat presets + base) is ~32 KiB, well
        // above the engine's 16 KiB @command.args limit but fine on argv.
        let argv = vec!["x".repeat(40_000)];
        let exe = Path::new("nfqws2");
        let result = maybe_launch_via_file(&root, exe, &argv).unwrap();
        assert!(result.is_none(), "POSIX must not write @command.args");
        assert!(!root.join(CONFIG_FILENAME).exists());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn short_command_stays_direct() {
        let root =
            std::env::temp_dir().join(format!("zen-engine-args-short-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let argv = vec!["--filter-tcp=443".to_string(), "--name=base".to_string()];
        let result = maybe_launch_via_file(&root, Path::new("winws2.exe"), &argv).unwrap();
        assert!(result.is_none());
        assert!(!root.join(CONFIG_FILENAME).exists());
    }
}
