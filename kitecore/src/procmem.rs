//! Top-bar RAM meter: one process snapshot (without the GIL) for the app's
//! process tree (this process + the WebView2 helpers) and system memory.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use std::collections::{HashMap, HashSet};
use std::mem::{size_of, zeroed};

use windows_sys::Win32::Foundation::{CloseHandle, FILETIME, HANDLE, INVALID_HANDLE_VALUE};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::ProcessStatus::{
    K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS, PROCESS_MEMORY_COUNTERS_EX2,
};
use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
use windows_sys::Win32::System::Threading::{GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};

use crate::pyfloat::{py_round, py_round0, py_sum};

struct Proc {
    ppid: u32,
    name: String,
}

/// An open handle, closed when dropped.
struct Handle(HANDLE);

impl Drop for Handle {
    fn drop(&mut self) {
        unsafe { CloseHandle(self.0) };
    }
}

fn open(pid: u32) -> Option<Handle> {
    let h = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    (!h.is_null()).then_some(Handle(h))
}

/// Every running process: pid -> parent + name.
fn snapshot() -> HashMap<u32, Proc> {
    let mut out = HashMap::new();
    let raw = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) };
    if raw == INVALID_HANDLE_VALUE {
        return out;
    }
    let snap = Handle(raw);
    let mut e: PROCESSENTRY32W = unsafe { zeroed() };
    e.dwSize = size_of::<PROCESSENTRY32W>() as u32;
    let mut more = unsafe { Process32FirstW(snap.0, &mut e) } != 0;
    while more {
        let len = e.szExeFile.iter().position(|&c| c == 0).unwrap_or(e.szExeFile.len());
        let name = String::from_utf16_lossy(&e.szExeFile[..len]);
        out.insert(e.th32ProcessID, Proc { ppid: e.th32ParentProcessID, name });
        more = unsafe { Process32NextW(snap.0, &mut e) } != 0;
    }
    out
}

/// When the process started (100 ns units); None if it can't be opened.
fn started(pid: u32) -> Option<u64> {
    let h = open(pid)?;
    let mut t: [FILETIME; 4] = unsafe { zeroed() };
    let [created, exited, kernel, user] = &mut t;
    let ok = unsafe { GetProcessTimes(h.0, created, exited, kernel, user) } != 0;
    ok.then(|| ((created.dwHighDateTime as u64) << 32) | created.dwLowDateTime as u64)
}

/// Private working set in bytes, the figure Task Manager shows (memory shared
/// between the processes isn't counted several times); the whole working set
/// on a Windows without that counter; 0 if the process vanished.
fn proc_bytes(pid: u32) -> u64 {
    let Some(h) = open(pid) else { return 0 };
    let mut ex: PROCESS_MEMORY_COUNTERS_EX2 = unsafe { zeroed() };
    let size = size_of::<PROCESS_MEMORY_COUNTERS_EX2>() as u32;
    ex.cb = size;
    let p = (&mut ex as *mut PROCESS_MEMORY_COUNTERS_EX2).cast::<PROCESS_MEMORY_COUNTERS>();
    if unsafe { K32GetProcessMemoryInfo(h.0, p, size) } != 0 && ex.PrivateWorkingSetSize > 0 {
        return ex.PrivateWorkingSetSize as u64;
    }
    let mut pmc: PROCESS_MEMORY_COUNTERS = unsafe { zeroed() };
    let size = size_of::<PROCESS_MEMORY_COUNTERS>() as u32;
    pmc.cb = size;
    if unsafe { K32GetProcessMemoryInfo(h.0, &mut pmc, size) } != 0 {
        return pmc.WorkingSetSize as u64;
    }
    0
}

/// `root` and everything it started. Windows keeps a dead parent's pid in its
/// children and reuses pids, so a "child" older than its parent isn't one.
fn descendants(root: u32, procs: &HashMap<u32, Proc>) -> Vec<u32> {
    let mut children: HashMap<u32, Vec<u32>> = HashMap::new();
    for (&pid, p) in procs {
        children.entry(p.ppid).or_default().push(pid);
    }
    let mut seen = HashSet::from([root]);
    let mut out = Vec::new();
    let mut stack = vec![root];
    while let Some(pid) = stack.pop() {
        out.push(pid);
        let Some(kids) = children.get(&pid) else { continue };
        let born = started(pid);
        for &kid in kids {
            let real = matches!((born, started(kid)), (Some(a), Some(b)) if b >= a);
            if real && seen.insert(kid) {
                stack.push(kid);
            }
        }
    }
    out
}

struct Report {
    procs: Vec<(u32, String, f64)>,
    total: u64,
    avail: u64,
}

const MB: f64 = 1024.0 * 1024.0;

fn scan(self_pid: u32) -> Report {
    let procs = snapshot();
    let mut list: Vec<(u32, String, f64)> = descendants(self_pid, &procs)
        .into_iter()
        .map(|p| {
            let name = procs.get(&p).map(|x| x.name.clone()).unwrap_or_else(|| "?".into());
            (p, name, py_round(proc_bytes(p) as f64 / MB, 1))
        })
        .filter(|x| x.2 > 0.0)
        .collect();
    list.sort_by(|a, b| b.2.total_cmp(&a.2));

    let mut m: MEMORYSTATUSEX = unsafe { zeroed() };
    m.dwLength = size_of::<MEMORYSTATUSEX>() as u32;
    let (mut total, mut avail) = (0, 0);
    if unsafe { GlobalMemoryStatusEx(&mut m) } != 0 {
        (total, avail) = (m.ullTotalPhys, m.ullAvailPhys);
    }
    Report { procs: list, total, avail }
}

/// Everything /api/mem returns, as a dict ready for jsonify.
#[pyfunction]
pub fn mem_report<'py>(py: Python<'py>, self_pid: u32) -> PyResult<Bound<'py, PyDict>> {
    let r = py.detach(|| scan(self_pid));
    let procs = PyList::empty(py);
    for (pid, name, mb) in &r.procs {
        let d = PyDict::new(py);
        d.set_item("pid", pid)?;
        d.set_item("name", name)?;
        d.set_item("mb", mb)?;
        procs.append(d)?;
    }
    let out = PyDict::new(py);
    out.set_item("app_mb", py_round(py_sum(r.procs.iter().map(|p| p.2)), 1))?;
    out.set_item("procs", procs)?;
    out.set_item("sys_total_mb", py_round0(r.total as f64 / MB) as i64)?;
    out.set_item("sys_used_mb", py_round0((r.total - r.avail) as f64 / MB) as i64)?;
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sees_itself_and_a_child_it_started() {
        let mut child = std::process::Command::new("ping")
            .args(["-n", "30", "127.0.0.1"])
            .stdout(std::process::Stdio::null())
            .spawn()
            .unwrap();
        let r = scan(std::process::id());
        let has = |pid: u32| r.procs.iter().any(|p| p.0 == pid && p.2 > 0.0);
        let (me, kid) = (has(std::process::id()), has(child.id()));
        child.kill().unwrap();
        child.wait().unwrap();
        assert!(me && kid);
        assert!(r.total > r.avail && r.avail > 0);
    }

    #[test]
    fn unknown_pid_reports_nothing() {
        assert!(scan(u32::MAX - 3).procs.is_empty());
    }
}
