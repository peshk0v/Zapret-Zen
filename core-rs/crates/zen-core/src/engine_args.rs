//! Launch the zapret2 engine, including a safe `@command.args` fallback.
//!
//! The engine accepts `@<config_file>` as its **only** argument and reads the
//! rest of the command line from that file. That avoids the Windows
//! `CreateProcess` limit (~32767 characters) when a composed routing command
//! line is too long for argv. Mirrors
//! `src/zapret_zen/services/engine_args.py`.
//!
//! Important engine constraints verified against `winws2.exe`:
//! * only one `@file` is accepted and it replaces the entire argv;
//! * the file is read into a 16380-byte buffer (`0x3ffc`), larger files are
//!   rejected with `config file ... is too large`;
//! * the path must be a normal Windows path — the extended-length `\\?\`
//!   prefix returned by `std::fs::canonicalize` is rejected by the engine's
//!   path open routine (observed as `could not load config file '\?\...'`).

use std::fs::File;
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::error::{CoreError, Result};

pub const CONFIG_FILENAME: &str = "command.args";
/// Conservative threshold below the Windows `CreateProcess` limit (32767).
/// Quotes and escaping are accounted for by [`command_line_length`].
#[cfg(target_os = "windows")]
pub const COMMAND_LINE_LIMIT: usize = 32_000;
/// POSIX passes argv directly (`ARG_MAX` is ~2 MiB). The engine's
/// `@command.args` parser reads at most `MAX_CONFIG_FILE_SIZE` (16 KiB in
/// zapret2), so a long routing command must never be moved into a file.
/// Keep a generous direct-argv cap instead.
#[cfg(not(target_os = "windows"))]
pub const COMMAND_LINE_LIMIT: usize = 1_000_000;

/// `MAX_CONFIG_FILE_SIZE` compiled into winws2/nfqws2: files of 16380 bytes or
/// more are rejected by the engine.
pub const ENGINE_CONFIG_MAX_BYTES: usize = 16_380;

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

/// Remove the Windows extended-length prefix (`\\?\`) that the engine cannot
/// open. `\\?\UNC\server\share` is converted back to `\\server\share`.
pub fn strip_verbatim_prefix(path: &str) -> String {
    if let Some(rest) = path.strip_prefix(r"\\?\UNC\") {
        return format!(r"\\{rest}");
    }
    if let Some(rest) = path.strip_prefix(r"\\?\") {
        return rest.to_string();
    }
    path.to_string()
}

fn plain_absolute_path(path: &Path) -> PathBuf {
    let raw = path.to_string_lossy();
    let stripped = PathBuf::from(strip_verbatim_prefix(&raw));
    if stripped.is_absolute() {
        stripped
    } else {
        std::env::current_dir()
            .map(|cwd| cwd.join(&stripped))
            .unwrap_or(stripped)
    }
}

/// Write `argv` to `path` and return it.
///
/// The file is written to a sibling temporary file, flushed, and atomically
/// renamed into place so the engine can never observe a truncated config.
pub fn write_args_file(path: &Path, argv: &[String]) -> Result<PathBuf> {
    let text = format_args_file(argv);
    validate_config_size(path, text.len())?;
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|error| CoreError::io(parent, error))?;
    }
    let file_name = path
        .file_name()
        .and_then(|name| name.to_str())
        .unwrap_or(CONFIG_FILENAME);
    let temp = path.with_file_name(format!(".{file_name}.{}.tmp", std::process::id()));
    let write_result = (|| -> Result<()> {
        let mut file = File::create(&temp).map_err(|error| CoreError::io(&temp, error))?;
        file.write_all(text.as_bytes())
            .map_err(|error| CoreError::io(&temp, error))?;
        file.sync_all()
            .map_err(|error| CoreError::io(&temp, error))?;
        Ok(())
    })();
    if let Err(error) = write_result {
        let _ = std::fs::remove_file(&temp);
        return Err(error);
    }
    // Windows rename does not replace an existing destination. There is no
    // running engine for a freshly generated active directory, so removing a
    // leftover file from an earlier failed attempt is safe.
    if path.exists() {
        if let Err(error) = std::fs::remove_file(path) {
            let _ = std::fs::remove_file(&temp);
            return Err(CoreError::io(path, error));
        }
    }
    if let Err(error) = std::fs::rename(&temp, path) {
        let _ = std::fs::remove_file(&temp);
        return Err(CoreError::io(path, error));
    }
    let metadata = std::fs::metadata(path).map_err(|error| CoreError::io(path, error))?;
    if metadata.len() as usize != text.len() {
        let _ = std::fs::remove_file(path);
        return Err(CoreError::InvalidInput(format!(
            "engine config file was not written completely: {} ({} of {} bytes)",
            path.display(),
            metadata.len(),
            text.len()
        )));
    }
    Ok(path.to_path_buf())
}

fn validate_config_size(path: &Path, size: usize) -> Result<()> {
    if size > ENGINE_CONFIG_MAX_BYTES {
        return Err(CoreError::InvalidInput(format!(
            "engine command file {} is too large: {size} bytes (engine limit {ENGINE_CONFIG_MAX_BYTES} bytes)",
            path.display()
        )));
    }
    Ok(())
}

/// Verify that a config file exists and is within the engine's size limit.
pub fn validate_args_file(path: &Path) -> Result<u64> {
    let metadata = std::fs::metadata(path).map_err(|error| CoreError::io(path, error))?;
    if !metadata.is_file() {
        return Err(CoreError::InvalidInput(format!(
            "engine config path is not a file: {}",
            path.display()
        )));
    }
    validate_config_size(path, metadata.len() as usize)?;
    Ok(metadata.len())
}

/// `[exe, "@<absolute config path>"]` — the only form the engine accepts.
///
/// Never uses `std::fs::canonicalize`: on Windows it returns a `\\?\` verbatim
/// path that winws2 fails to open.
pub fn build_launch_command(executable: &str, args_path: &Path) -> Vec<String> {
    let resolved = plain_absolute_path(args_path);
    vec![executable.to_string(), format!("@{}", resolved.display())]
}

fn windows_quoted_len(arg: &str) -> usize {
    if !arg.is_empty() && !arg.contains([' ', '\t', '"']) {
        return arg.chars().count();
    }
    let mut len = 2usize;
    let mut backslashes = 0usize;
    for ch in arg.chars() {
        match ch {
            '\\' => {
                backslashes += 1;
                len += 1;
            }
            '"' => {
                len += backslashes + 1;
                backslashes = 0;
            }
            _ => {
                backslashes = 0;
                len += 1;
            }
        }
    }
    len + backslashes
}

/// Estimated Windows command-line length (program plus arguments separated by
/// spaces, including CreateProcess quoting overhead).
pub fn command_line_length(program: &Path, argv: &[String]) -> usize {
    let program = program.to_string_lossy();
    let mut len = windows_quoted_len(&program);
    for arg in argv {
        len += 1 + windows_quoted_len(arg);
    }
    len
}

fn replacement_forms(value: &str) -> Vec<String> {
    let trimmed = value.trim_end_matches(['\\', '/']);
    if trimmed.is_empty() {
        return Vec::new();
    }
    let forward = trimmed.replace('\\', "/");
    let back = trimmed.replace('/', "\\");
    let mut forms = Vec::new();
    for item in [trimmed.to_string(), forward, back] {
        if !item.is_empty() && !forms.contains(&item) {
            forms.push(item);
        }
    }
    forms
}

fn replace_ascii_case_insensitive(haystack: &str, needle: &str, replacement: &str) -> String {
    if needle.is_empty() || haystack.is_empty() {
        return haystack.to_string();
    }
    let bytes = haystack.as_bytes();
    let needle = needle.as_bytes();
    let mut output = Vec::with_capacity(bytes.len());
    let mut index = 0usize;
    while index < bytes.len() {
        if index + needle.len() <= bytes.len()
            && bytes[index..index + needle.len()]
                .iter()
                .zip(needle)
                .all(|(left, right)| left.eq_ignore_ascii_case(right))
        {
            output.extend_from_slice(replacement.as_bytes());
            index += needle.len();
        } else {
            output.push(bytes[index]);
            index += 1;
        }
    }
    String::from_utf8(output).unwrap_or_else(|_| haystack.to_string())
}

/// Rewrite absolute active-runtime paths inside arguments to paths relative to
/// the engine working directory (`bin/`).
///
/// Shipped presets reference `%BIN%`, `%LUA%` and `%LISTS%` as absolute paths;
/// repeating the installation path hundreds of times pushes long strategies
/// past the Windows `CreateProcess` limit. The working directory is `bin`, so
/// `bin\\file` becomes `file` and `active_root\\lua\\x.lua` becomes
/// `..\\lua\\x.lua`. This does not change semantics and keeps the command on
/// direct argv.
pub fn compact_runtime_paths(argv: &mut [String], runtime_root: &Path, cwd: &Path) {
    let root_forms = replacement_forms(&runtime_root.to_string_lossy());
    let cwd_forms = replacement_forms(&cwd.to_string_lossy());
    if root_forms.is_empty() || cwd_forms.is_empty() {
        return;
    }
    for arg in argv.iter_mut() {
        let mut text = arg.clone();
        for prefix in &cwd_forms {
            for separator in ['\\', '/'] {
                let needle = format!("{prefix}{separator}");
                text = replace_ascii_case_insensitive(&text, &needle, "");
            }
        }
        for prefix in &root_forms {
            for (separator, replacement) in [('\\', "..\\"), ('/', "../")] {
                let needle = format!("{prefix}{separator}");
                text = replace_ascii_case_insensitive(&text, &needle, replacement);
            }
        }
        *arg = text;
    }
}

/// When the command line is too long, write `root/command.args` and return the
/// short `[exe, "@file"]` argv. Returns `None` when the argv fits as is.
///
/// On POSIX this never writes a file: argv handles long commands directly,
/// while `nfqws2` reads only the first 16 KiB of `@command.args`.
///
/// On Windows the engine configuration file has a hard 16380-byte limit and
/// accepts only one file. A command that exceeds the `CreateProcess` limit can
/// therefore never be represented through `@command.args`; it is rejected
/// before launch with a clear error instead of spawning an engine that will
/// immediately fail.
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
        Ok(None)
    }
    #[cfg(target_os = "windows")]
    {
        let length = command_line_length(executable, argv);
        if length <= COMMAND_LINE_LIMIT {
            return Ok(None);
        }
        let text = format_args_file(argv);
        if text.len() > ENGINE_CONFIG_MAX_BYTES {
            return Err(CoreError::InvalidInput(format!(
                "strategy command line is too long to launch the engine: {length} characters \
                 (Windows limit {COMMAND_LINE_LIMIT}); the engine accepts a single @config file \
                 of at most {ENGINE_CONFIG_MAX_BYTES} bytes, so this command cannot be passed safely"
            )));
        }
        let args_path = root.join(CONFIG_FILENAME);
        let args_path = write_args_file(&args_path, argv)?;
        validate_args_file(&args_path)?;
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

    #[test]
    fn verbatim_prefix_is_removed_from_launch_paths() {
        assert_eq!(
            strip_verbatim_prefix(
                r"\\?\C:\Program Files\Zapret-Zen\merged_runtime\_active_0\command.args"
            ),
            r"C:\Program Files\Zapret-Zen\merged_runtime\_active_0\command.args"
        );
        assert_eq!(
            strip_verbatim_prefix(r"\\?\UNC\server\share\command.args"),
            r"\\server\share\command.args"
        );
        assert_eq!(strip_verbatim_prefix(r"C:\normal\path"), r"C:\normal\path");
    }

    #[test]
    fn runtime_paths_are_compacted_relative_to_bin() {
        let mut argv = vec![
            r#"--lua-init=@"C:\Program Files\Zapret-Zen\merged_runtime\_active_0\lua\zapret-lib.lua""#
                .to_string(),
            r#"--blob=tls:@"c:\program files\zapret-zen\merged_runtime\_active_0\bin\tls.bin""#
                .to_string(),
            "--hostlist=C:/Program Files/Zapret-Zen/merged_runtime/_active_0/lists/list.txt"
                .to_string(),
            "--wf-raw-filter=(ifIdx != 3)".to_string(),
        ];
        compact_runtime_paths(
            &mut argv,
            Path::new(r"C:\Program Files\Zapret-Zen\merged_runtime\_active_0"),
            Path::new(r"C:\Program Files\Zapret-Zen\merged_runtime\_active_0\bin"),
        );
        assert_eq!(argv[0], r#"--lua-init=@"..\lua\zapret-lib.lua""#);
        assert_eq!(argv[1], r#"--blob=tls:@"tls.bin""#);
        assert_eq!(argv[2], "--hostlist=../lists/list.txt");
        assert_eq!(argv[3], "--wf-raw-filter=(ifIdx != 3)");
    }

    #[test]
    fn oversized_args_file_is_rejected_before_writing() {
        let root = std::env::temp_dir().join(format!("zen-engine-args-big-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let argv = vec!["x".repeat(ENGINE_CONFIG_MAX_BYTES + 10)];
        let error = write_args_file(&root.join(CONFIG_FILENAME), &argv).unwrap_err();
        assert!(error.to_string().contains("too large"));
        assert!(!root.join(CONFIG_FILENAME).exists());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn args_file_is_written_completely() {
        let root =
            std::env::temp_dir().join(format!("zen-engine-args-write-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let argv = vec!["--qnum=200".to_string(), "--new".to_string()];
        let path = write_args_file(&root.join(CONFIG_FILENAME), &argv).unwrap();
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            format_args_file(&argv)
        );
        assert_eq!(
            validate_args_file(&path).unwrap(),
            format_args_file(&argv).len() as u64
        );
        // A second write replaces the first atomically.
        let second = vec!["--name=second".to_string()];
        write_args_file(&root.join(CONFIG_FILENAME), &second).unwrap();
        assert_eq!(
            std::fs::read_to_string(&path).unwrap(),
            format_args_file(&second)
        );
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

    #[cfg(target_os = "windows")]
    #[test]
    fn unlaunchable_long_command_is_reported_instead_of_using_a_broken_config() {
        let root =
            std::env::temp_dir().join(format!("zen-engine-args-long-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let argv = vec!["x".repeat(ENGINE_CONFIG_MAX_BYTES + 100)];
        let error = maybe_launch_via_file(&root, Path::new("winws2.exe"), &argv).unwrap_err();
        assert!(error.to_string().contains("too long"));
        assert!(!root.join(CONFIG_FILENAME).exists());
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn windows_command_line_length_accounts_for_quotes() {
        let plain = vec!["--name=base".to_string()];
        let quoted = vec!["--name=base value".to_string()];
        assert!(
            command_line_length(Path::new("C:\\bin\\winws2.exe"), &quoted)
                > command_line_length(Path::new("C:\\bin\\winws2.exe"), &plain)
        );
    }
}
