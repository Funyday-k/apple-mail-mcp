//! Read-only Apple Mail shard lookup and partial attachment availability.
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fs::{self, Metadata, OpenOptions};
use std::io::{self, ErrorKind, Read};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::path::{Path, PathBuf};

pub struct FileState {
    pub path: PathBuf,
    pub parts: Option<BTreeMap<String, u64>>,
    pub key: String,
}

fn checked(path: &Path) -> io::Result<Option<Metadata>> {
    match fs::symlink_metadata(path) {
        Ok(m) if m.is_symlink() => Err(ErrorKind::PermissionDenied.into()),
        Ok(m) => Ok(Some(m)),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e),
    }
}

fn shard(root: &Path, id: u64) -> io::Result<PathBuf> {
    let mut dir = root.to_owned();
    for digit in id.to_string().chars().rev().skip(3) {
        dir.push(digit.to_string());
        checked(&dir)?;
    }
    Ok(dir)
}

fn fetched(dir: &Path, id: u64) -> io::Result<BTreeMap<String, u64>> {
    let mut result = BTreeMap::new();
    let parent = dir.join("Attachments");
    let root = parent.join(id.to_string());
    if checked(&parent)?.is_none() || checked(&root)?.is_none() {
        return Ok(result);
    }
    for entry in fs::read_dir(root)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if !entry.file_type()?.is_dir() || !name.bytes().all(|b| b.is_ascii_digit() || b == b'.') {
            continue;
        }
        let mut single = None;
        for child in fs::read_dir(entry.path())? {
            let child = child?;
            if child.file_name().as_encoded_bytes().starts_with(b".") {
                continue;
            }
            if single.is_some() || !child.file_type()?.is_file() {
                single = None;
                break;
            }
            single = Some(child.metadata()?.len());
        }
        if let Some(size) = single {
            result.insert(name, size);
        }
    }
    Ok(result)
}

pub fn locate(root: &Path, scope: &str, id: u64, gid: &str) -> io::Result<Option<FileState>> {
    let dir = shard(root, id)?;
    let messages = dir.join("Messages");
    if checked(&messages)?.is_none() {
        return Ok(None);
    }
    for (partial, suffix) in [(false, "emlx"), (true, "partial.emlx")] {
        let path = messages.join(format!("{id}.{suffix}"));
        if let Some(m) = checked(&path)? {
            if !m.is_file() {
                return Err(ErrorKind::InvalidData.into());
            }
            let parts = if partial {
                Some(fetched(&dir, id)?)
            } else {
                None
            };
            let mut h = Sha256::new();
            h.update(format!(
                "native1:{scope}:{id}:{}:{gid}:{partial}:",
                gid.len()
            ));
            for v in [
                m.dev(),
                m.ino(),
                m.len(),
                m.mtime() as u64,
                m.mtime_nsec() as u64,
                m.ctime() as u64,
                m.ctime_nsec() as u64,
            ] {
                h.update(v.to_be_bytes());
            }
            for (part, size) in parts.iter().flatten() {
                h.update(format!("{part}:{size};"));
            }
            return Ok(Some(FileState {
                path,
                parts,
                key: format!("{:x}", h.finalize()),
            }));
        }
    }
    Ok(None)
}

pub fn read(path: &Path) -> io::Result<Vec<u8>> {
    const MAX: u64 = 64 * 1024 * 1024;
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let stat = file.metadata()?;
    if !stat.is_file() || stat.len() > MAX {
        return Err(ErrorKind::InvalidData.into());
    }
    let mut buf = Vec::with_capacity(stat.len() as usize);
    file.take(MAX + 1).read_to_end(&mut buf)?;
    if buf.len() as u64 != stat.len() {
        return Err(ErrorKind::UnexpectedEof.into());
    }
    Ok(buf)
}

pub fn unframe(buf: &[u8]) -> io::Result<&[u8]> {
    if let Some(n) = buf.iter().take(32).position(|&b| b == b'\n') {
        if let Some(size) = std::str::from_utf8(&buf[..n])
            .ok()
            .and_then(|s| s.trim().parse::<usize>().ok())
        {
            return buf[n + 1..]
                .get(..size)
                .ok_or(ErrorKind::UnexpectedEof.into());
        }
    }
    Ok(buf)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn strips_plist_and_detects_truncation() {
        assert_eq!(unframe(b"3    \nabc<plist>").unwrap(), b"abc");
        assert_eq!(unframe(b"Subject: x\n").unwrap(), b"Subject: x\n");
        assert!(unframe(b"5\nabc").is_err());
    }
    #[test]
    fn shard_layout() {
        assert!(shard(Path::new("/nonexistent"), 1277162)
            .unwrap()
            .ends_with("7/7/2/1"));
    }
}
