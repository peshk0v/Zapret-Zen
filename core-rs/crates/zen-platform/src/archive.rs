//! Minimal ZIP extraction for runtime updates and mod bundles.
//!
//! Only stored (0) and deflate (8) entries are needed; ZIP64 archives are
//! rejected explicitly. Entry paths are sanitized before anything is written,
//! so a malicious archive cannot escape the target directory.

use std::fs::File;
use std::io::{Read, Write};
use std::path::{Component, Path, PathBuf};

use flate2::read::DeflateDecoder;

use crate::{PlatformError, Result};

const EOCD_SIGNATURE: u32 = 0x0605_4b50;
const CENTRAL_SIGNATURE: u32 = 0x0201_4b50;
const LOCAL_SIGNATURE: u32 = 0x0403_4b50;
const ZIP64_MARKER: u32 = 0xffff_ffff;

fn invalid(message: impl Into<String>) -> PlatformError {
    PlatformError::Other(message.into())
}

fn u16_at(bytes: &[u8], index: usize) -> Result<u16> {
    bytes
        .get(index..index + 2)
        .and_then(|slice| slice.try_into().ok())
        .map(u16::from_le_bytes)
        .ok_or_else(|| invalid("truncated ZIP header"))
}

fn u32_at(bytes: &[u8], index: usize) -> Result<u32> {
    bytes
        .get(index..index + 4)
        .and_then(|slice| slice.try_into().ok())
        .map(u32::from_le_bytes)
        .ok_or_else(|| invalid("truncated ZIP header"))
}

fn find_eocd(bytes: &[u8]) -> Result<usize> {
    if bytes.len() < 22 {
        return Err(invalid("ZIP archive is too short"));
    }
    let start = bytes.len().saturating_sub(65_557);
    for index in (start..=bytes.len() - 22).rev() {
        if u32_at(bytes, index).ok() == Some(EOCD_SIGNATURE) {
            return Ok(index);
        }
    }
    Err(invalid("ZIP end of central directory not found"))
}

fn entry_path(name: &str) -> Result<PathBuf> {
    let normalized = name.replace('\\', "/");
    let path = Path::new(&normalized);
    if normalized.is_empty()
        || normalized.starts_with('/')
        || path.components().any(|component| {
            matches!(
                component,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        })
    {
        return Err(invalid(format!("unsafe ZIP entry path: {name}")));
    }
    Ok(path.to_path_buf())
}

/// Extract every regular entry into `target_dir`; returns the file count.
pub fn extract_zip(zip_path: &Path, target_dir: &Path) -> Result<usize> {
    let mut bytes = Vec::new();
    File::open(zip_path)?.read_to_end(&mut bytes)?;
    let eocd = find_eocd(&bytes)?;
    let count = u16_at(&bytes, eocd + 10)? as usize;
    let central_offset = u32_at(&bytes, eocd + 16)? as usize;
    if u16_at(&bytes, eocd + 4)? != 0 || u16_at(&bytes, eocd + 6)? != 0 {
        return Err(invalid("multi-disk ZIP archives are not supported"));
    }
    let mut cursor = central_offset;
    let mut extracted = 0usize;
    for _ in 0..count {
        if u32_at(&bytes, cursor)? != CENTRAL_SIGNATURE {
            return Err(invalid("invalid ZIP central directory"));
        }
        let flags = u16_at(&bytes, cursor + 8)?;
        let method = u16_at(&bytes, cursor + 10)?;
        let compressed_size = u32_at(&bytes, cursor + 20)?;
        let uncompressed_size = u32_at(&bytes, cursor + 24)?;
        let name_len = u16_at(&bytes, cursor + 28)? as usize;
        let extra_len = u16_at(&bytes, cursor + 30)? as usize;
        let comment_len = u16_at(&bytes, cursor + 32)? as usize;
        let local_offset = u32_at(&bytes, cursor + 42)?;
        if compressed_size == ZIP64_MARKER
            || uncompressed_size == ZIP64_MARKER
            || local_offset == ZIP64_MARKER
        {
            return Err(invalid("ZIP64 archives are not supported"));
        }
        if flags & 0x1 != 0 {
            return Err(invalid("encrypted ZIP entries are not supported"));
        }
        let name_start = cursor + 46;
        let name_end = name_start + name_len;
        let name = std::str::from_utf8(
            bytes
                .get(name_start..name_end)
                .ok_or_else(|| invalid("truncated ZIP entry name"))?,
        )
        .map_err(|_| invalid("ZIP entry name is not UTF-8"))?
        .to_string();
        cursor = name_end
            .checked_add(extra_len)
            .and_then(|value| value.checked_add(comment_len))
            .ok_or_else(|| invalid("invalid ZIP central directory size"))?;

        if name.ends_with('/') {
            continue;
        }
        let relative = entry_path(&name)?;
        let local_offset = local_offset as usize;
        if u32_at(&bytes, local_offset)? != LOCAL_SIGNATURE {
            return Err(invalid("invalid ZIP local header"));
        }
        let local_name_len = u16_at(&bytes, local_offset + 26)? as usize;
        let local_extra_len = u16_at(&bytes, local_offset + 28)? as usize;
        let data_start = local_offset
            .checked_add(30)
            .and_then(|value| value.checked_add(local_name_len))
            .and_then(|value| value.checked_add(local_extra_len))
            .ok_or_else(|| invalid("invalid ZIP local header size"))?;
        let data_end = data_start
            .checked_add(compressed_size as usize)
            .ok_or_else(|| invalid("invalid ZIP data size"))?;
        let data = bytes
            .get(data_start..data_end)
            .ok_or_else(|| invalid("truncated ZIP entry data"))?;

        let mut content = Vec::with_capacity(uncompressed_size as usize);
        match method {
            0 => content.extend_from_slice(data),
            8 => {
                DeflateDecoder::new(data)
                    .read_to_end(&mut content)
                    .map_err(|error| invalid(format!("deflate error in {name}: {error}")))?;
            }
            other => {
                return Err(invalid(format!(
                    "unsupported ZIP compression method {other}"
                )));
            }
        }

        let destination = target_dir.join(relative);
        if let Some(parent) = destination.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut file = File::create(&destination)?;
        file.write_all(&content)?;
        extracted += 1;
    }
    Ok(extracted)
}

fn crc32(data: &[u8]) -> u32 {
    let mut crc = 0xffff_ffffu32;
    for byte in data {
        crc ^= u32::from(*byte);
        for _ in 0..8 {
            let mask = (crc & 1).wrapping_neg();
            crc = (crc >> 1) ^ (0xedb8_8320 & mask);
        }
    }
    !crc
}

/// Write a stored (uncompressed) ZIP archive. Used by mod export.
pub fn write_zip(zip_path: &Path, entries: &[(String, Vec<u8>)]) -> Result<()> {
    let mut output: Vec<u8> = Vec::new();
    let mut central: Vec<u8> = Vec::new();
    for (name, data) in entries {
        let relative = entry_path(name)?;
        let name = relative.to_string_lossy().replace('\\', "/");
        let name_bytes = name.as_bytes();
        let offset = output.len() as u32;
        let crc = crc32(data);
        push32(&mut output, LOCAL_SIGNATURE);
        push16(&mut output, 20);
        push16(&mut output, 0);
        push16(&mut output, 0);
        push16(&mut output, 0);
        push16(&mut output, 0);
        push32(&mut output, crc);
        push32(&mut output, data.len() as u32);
        push32(&mut output, data.len() as u32);
        push16(&mut output, name_bytes.len() as u16);
        push16(&mut output, 0);
        output.extend_from_slice(name_bytes);
        output.extend_from_slice(data);

        push32(&mut central, CENTRAL_SIGNATURE);
        push16(&mut central, 20);
        push16(&mut central, 20);
        push16(&mut central, 0);
        push16(&mut central, 0);
        push16(&mut central, 0);
        push16(&mut central, 0);
        push32(&mut central, crc);
        push32(&mut central, data.len() as u32);
        push32(&mut central, data.len() as u32);
        push16(&mut central, name_bytes.len() as u16);
        push16(&mut central, 0);
        push16(&mut central, 0);
        push16(&mut central, 0);
        push16(&mut central, 0);
        push32(&mut central, 0);
        push32(&mut central, offset);
        central.extend_from_slice(name_bytes);
    }
    let central_offset = output.len() as u32;
    let central_size = central.len() as u32;
    output.extend_from_slice(&central);
    push32(&mut output, EOCD_SIGNATURE);
    push16(&mut output, 0);
    push16(&mut output, 0);
    push16(&mut output, entries.len() as u16);
    push16(&mut output, entries.len() as u16);
    push32(&mut output, central_size);
    push32(&mut output, central_offset);
    push16(&mut output, 0);
    if let Some(parent) = zip_path.parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::write(zip_path, output)?;
    Ok(())
}

fn push16(out: &mut Vec<u8>, value: u16) {
    out.extend_from_slice(&value.to_le_bytes());
}

fn push32(out: &mut Vec<u8>, value: u32) {
    out.extend_from_slice(&value.to_le_bytes());
}

#[cfg(test)]
mod tests {
    use std::io::Write;

    use flate2::Compression;
    use flate2::write::DeflateEncoder;

    use super::*;

    fn push16(out: &mut Vec<u8>, value: u16) {
        out.extend_from_slice(&value.to_le_bytes());
    }

    fn push32(out: &mut Vec<u8>, value: u32) {
        out.extend_from_slice(&value.to_le_bytes());
    }

    fn build_zip(entries: &[(&str, &[u8], bool)]) -> Vec<u8> {
        let mut output = Vec::new();
        let mut central = Vec::new();
        for (name, data, deflate) in entries {
            let offset = output.len() as u32;
            let payload = if *deflate {
                let mut encoder = DeflateEncoder::new(Vec::new(), Compression::fast());
                encoder.write_all(data).unwrap();
                encoder.finish().unwrap()
            } else {
                data.to_vec()
            };
            let method = if *deflate { 8u16 } else { 0u16 };
            push32(&mut output, LOCAL_SIGNATURE);
            push16(&mut output, 20);
            push16(&mut output, 0);
            push16(&mut output, method);
            push16(&mut output, 0);
            push16(&mut output, 0);
            push32(&mut output, 0);
            push32(&mut output, payload.len() as u32);
            push32(&mut output, data.len() as u32);
            push16(&mut output, name.len() as u16);
            push16(&mut output, 0);
            output.extend_from_slice(name.as_bytes());
            output.extend_from_slice(&payload);

            push32(&mut central, CENTRAL_SIGNATURE);
            push16(&mut central, 20);
            push16(&mut central, 20);
            push16(&mut central, 0);
            push16(&mut central, method);
            push16(&mut central, 0);
            push16(&mut central, 0);
            push32(&mut central, 0);
            push32(&mut central, payload.len() as u32);
            push32(&mut central, data.len() as u32);
            push16(&mut central, name.len() as u16);
            push16(&mut central, 0);
            push16(&mut central, 0);
            push16(&mut central, 0);
            push16(&mut central, 0);
            push32(&mut central, 0);
            push32(&mut central, offset);
            central.extend_from_slice(name.as_bytes());
        }
        let central_offset = output.len() as u32;
        output.extend_from_slice(&central);
        push32(&mut output, EOCD_SIGNATURE);
        push16(&mut output, 0);
        push16(&mut output, 0);
        push16(&mut output, entries.len() as u16);
        push16(&mut output, entries.len() as u16);
        push32(&mut output, central.len() as u32);
        push32(&mut output, central_offset);
        push16(&mut output, 0);
        output
    }

    fn temp_dir(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("zen-zip-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn extracts_stored_and_deflated_entries() {
        let root = temp_dir("extract");
        let zip = root.join("a.zip");
        std::fs::write(
            &zip,
            build_zip(&[
                ("lists/list.txt", b"example.com\n", false),
                ("bin/readme.txt", b"compressed payload", true),
            ]),
        )
        .unwrap();
        let target = root.join("out");
        assert_eq!(extract_zip(&zip, &target).unwrap(), 2);
        assert_eq!(
            std::fs::read_to_string(target.join("lists/list.txt")).unwrap(),
            "example.com\n"
        );
        assert_eq!(
            std::fs::read_to_string(target.join("bin/readme.txt")).unwrap(),
            "compressed payload"
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn rejects_parent_directory_entries() {
        let root = temp_dir("escape");
        let zip = root.join("evil.zip");
        std::fs::write(&zip, build_zip(&[("../evil.txt", b"x", false)])).unwrap();
        let error = extract_zip(&zip, &root.join("out")).unwrap_err();
        assert!(error.to_string().contains("unsafe ZIP entry path"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn writes_an_archive_that_extracts_back() {
        let root = temp_dir("write");
        let zip = root.join("out.zip");
        write_zip(
            &zip,
            &[
                ("lists/list.txt".to_string(), b"example.com\n".to_vec()),
                ("mod.json".to_string(), b"{\"id\":1}".to_vec()),
            ],
        )
        .unwrap();
        let target = root.join("out");
        assert_eq!(extract_zip(&zip, &target).unwrap(), 2);
        assert_eq!(
            std::fs::read_to_string(target.join("lists/list.txt")).unwrap(),
            "example.com\n"
        );
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn rejects_non_zip_files() {
        let root = temp_dir("garbage");
        let zip = root.join("x.zip");
        std::fs::write(&zip, b"not a zip").unwrap();
        assert!(extract_zip(&zip, &root.join("out")).is_err());
        let _ = std::fs::remove_dir_all(&root);
    }
}
