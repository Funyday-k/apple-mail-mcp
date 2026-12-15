//! Required native operations for the bulk MCP. All paths originate from Mail's index.
mod files;
mod mime;

use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;
use rayon::prelude::*;
use sha2::{Digest, Sha256};
use std::{collections::HashMap, path::PathBuf, sync::OnceLock};

type Row = (u64, String);
type Record = (String, Option<String>);
type Parsed = (String, bool, Vec<String>, Vec<mime::TextPart>);
type Delta = (Vec<String>, Vec<String>, Vec<String>);

fn pool() -> PyResult<&'static rayon::ThreadPool> {
    static WORKERS: OnceLock<Result<rayon::ThreadPool, rayon::ThreadPoolBuildError>> =
        OnceLock::new();
    WORKERS
        .get_or_init(|| rayon::ThreadPoolBuilder::new().num_threads(4).build())
        .as_ref()
        .map_err(|_| PyRuntimeError::new_err("Could not create mail worker pool"))
}

#[pyfunction]
fn scan(py: Python<'_>, root: PathBuf, scope: String, rows: Vec<Row>) -> PyResult<Vec<Record>> {
    let workers = pool()?;
    Ok(py.detach(|| {
        workers.install(|| {
            rows.par_iter()
                .map(|(id, gid)| match files::locate(&root, &scope, *id, gid) {
                    Ok(Some(f)) => (
                        if f.parts.is_some() { "partial" } else { "full" }.into(),
                        Some(f.key),
                    ),
                    Ok(None) => ("missing".into(), None),
                    Err(_) => ("unavailable".into(), None),
                })
                .collect()
        })
    }))
}

fn parse_one(
    root: &std::path::Path,
    scope: &str,
    id: u64,
    gid: &str,
    expected: &str,
    body: bool,
) -> Result<Parsed, &'static str> {
    let check = || {
        let f = files::locate(root, scope, id, gid)
            .map_err(|_| "unavailable")?
            .ok_or("changed")?;
        if f.key != expected {
            return Err("changed");
        }
        Ok(f)
    };
    let f = check()?;
    let buf = files::read(&f.path).map_err(|_| "unavailable")?;
    let raw = files::unframe(&buf).map_err(|_| "unavailable")?;
    let m = mime::parse(raw, f.parts.as_ref(), body).map_err(|_| "unavailable")?;
    check()?;
    Ok((
        if f.parts.is_some() { "partial" } else { "full" }.into(),
        m.reply,
        m.types,
        m.text,
    ))
}

#[pyfunction]
fn parse_batch(
    py: Python<'_>,
    root: PathBuf,
    scope: String,
    rows: Vec<(u64, String, String)>,
    body: bool,
) -> PyResult<Vec<Parsed>> {
    let workers = pool()?;
    Ok(py.detach(|| {
        workers.install(|| {
            rows.par_iter()
                .map(|(id, gid, key)| {
                    parse_one(&root, &scope, *id, gid, key, body)
                        .unwrap_or_else(|s| (s.into(), false, vec![], vec![]))
                })
                .collect()
        })
    }))
}

#[pyfunction]
fn fingerprints(py: Python<'_>, rows: Vec<(String, Option<String>)>) -> PyResult<Vec<String>> {
    let workers = pool()?;
    Ok(py.detach(|| {
        workers.install(|| {
            rows.par_iter()
                .map(|(row, key)| {
                    let mut hash = Sha256::new();
                    hash.update(row.as_bytes());
                    hash.update([0]);
                    if let Some(k) = key {
                        hash.update(k.as_bytes());
                    }
                    format!("{:x}", hash.finalize())
                })
                .collect()
        })
    }))
}

#[pyfunction]
fn changes(py: Python<'_>, before: Vec<(String, String)>, current: Vec<(String, String)>) -> Delta {
    py.detach(|| {
        let old: HashMap<_, _> = before.iter().map(|(k, v)| (k, v)).collect();
        let new: HashMap<_, _> = current.iter().map(|(k, v)| (k, v)).collect();
        let mut added = vec![];
        let mut modified = vec![];
        for (k, v) in &current {
            match old.get(k) {
                None => added.push(k.clone()),
                Some(value) if *value != v => modified.push(k.clone()),
                _ => {}
            }
        }
        let removed = before
            .iter()
            .filter(|(k, _)| !new.contains_key(k))
            .map(|(k, _)| k.clone())
            .collect();
        (added, removed, modified)
    })
}

#[pymodule]
fn _mail_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan, m)?)?;
    m.add_function(wrap_pyfunction!(parse_batch, m)?)?;
    m.add_function(wrap_pyfunction!(fingerprints, m)?)?;
    m.add_function(wrap_pyfunction!(changes, m)?)?;
    Ok(())
}
