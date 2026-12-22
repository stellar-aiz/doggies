//! Windows' default devices and the apps playing to each device, for the log
//! (#345). Queried on a COM thread of its own so it cannot delay PCM reads,
//! like the endpoint monitor in `capture`.
//!
//! Once a second it reads every session's meter on every active playback
//! device; every [`SNAPSHOT_EVERY`] it builds an [`inspect::Snapshot`] and logs
//! it when it differs from the last one logged (the first always is). What a
//! query could not read is logged with the reason, never left out.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use windows::core::{Interface, HSTRING, PWSTR};
use windows::Win32::Foundation::CloseHandle;
use windows::Win32::Media::Audio::Endpoints::{IAudioEndpointVolume, IAudioMeterInformation};
use windows::Win32::Media::Audio::{
    eCapture, eCommunications, eConsole, eRender, AudioSessionStateActive,
    AudioSessionStateExpired, EDataFlow, ERole, IAudioSessionControl, IAudioSessionControl2,
    IAudioSessionManager2, IMMDevice, IMMDeviceEnumerator, ISimpleAudioVolume, MMDeviceEnumerator,
    DEVICE_STATE_ACTIVE,
};
use windows::Win32::System::Com::{CoCreateInstance, CoTaskMemFree, CLSCTX_ALL};
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
};

use crate::inspect::{ChangeFilter, Endpoint, PeakWindow, Session, Snapshot};

/// How often a snapshot is built and compared with the last one logged.
const SNAPSHOT_EVERY: Duration = Duration::from_secs(30);
/// How often the session meters are read between snapshots.
const POLL: Duration = Duration::from_secs(1);

/// The thread that logs snapshots while the recording runs. Stopping it logs
/// one last snapshot when anything changed since the last one.
pub struct Inspector {
    stop: Arc<AtomicBool>,
    thread: Option<thread::JoinHandle<()>>,
}

impl Inspector {
    pub fn start() -> Option<Self> {
        let stop = Arc::new(AtomicBool::new(false));
        let thread_stop = Arc::clone(&stop);
        let thread = thread::Builder::new()
            .name("systap-inspector".into())
            .spawn(move || run(&thread_stop));
        match thread {
            Ok(thread) => Some(Self {
                stop,
                thread: Some(thread),
            }),
            Err(error) => {
                eprintln!(
                    "[systap:sessions] error={:?}",
                    format!("inspector thread: {error}")
                );
                None
            }
        }
    }
}

impl Drop for Inspector {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
        if let Some(thread) = self.thread.take() {
            thread.thread().unpark();
            let _ = thread.join();
        }
    }
}

/// Names looked up once per device id and process id: the meters are read
/// every second, the names do not change while a session lives.
#[derive(Default)]
struct Names {
    devices: HashMap<String, Result<String, String>>,
    processes: HashMap<u32, Result<String, String>>,
}

impl Names {
    fn device(&mut self, device: &IMMDevice, id: &str) -> Result<String, String> {
        self.devices
            .entry(id.to_string())
            .or_insert_with(|| device_name(device))
            .clone()
    }

    fn process(&mut self, pid: u32) -> Result<String, String> {
        self.processes
            .entry(pid)
            .or_insert_with(|| process_name(pid))
            .clone()
    }
}

fn run(stop: &AtomicBool) {
    if let Err(e) = wasapi::initialize_mta().ok() {
        eprintln!(
            "[systap:sessions] error={:?}",
            format!("COM initialization failed: {e}")
        );
        return;
    }
    let enumerator = match device_enumerator() {
        Ok(enumerator) => enumerator,
        Err(e) => {
            eprintln!("[systap:sessions] error={e:?}");
            return;
        }
    };
    let mut cache = Names::default();
    let mut filter = ChangeFilter::default();
    let mut window = PeakWindow::default();
    let mut last_snapshot: Option<Instant> = None;
    loop {
        let stopping = stop.load(Ordering::Acquire);
        let sessions = sessions(&enumerator, &mut cache, &mut window);
        let due = last_snapshot.is_none_or(|at| at.elapsed() >= SNAPSHOT_EVERY);
        if due || stopping {
            let (sessions, errors) = sessions;
            let sessions = sessions
                .into_iter()
                .map(|mut s| {
                    if let Some(peak) = window.peak(&s.device, s.pid) {
                        s.peak = Ok(peak);
                    }
                    s
                })
                .collect();
            let defaults = defaults(&enumerator);
            let snapshot = Snapshot {
                defaults,
                sessions,
                errors,
            };
            if filter.changed(&snapshot) {
                for line in snapshot.lines(wall_now()) {
                    eprintln!("{line}");
                }
            }
            window.clear();
            // A process id can be reused by another process: look names up
            // again for each snapshot.
            cache.processes.clear();
            last_snapshot = Some(Instant::now());
        }
        if stopping {
            return;
        }
        thread::park_timeout(POLL);
    }
}

fn defaults(enumerator: &IMMDeviceEnumerator) -> Vec<Endpoint> {
    let mut out = Vec::new();
    for (flow, flow_name) in [(eRender, "render"), (eCapture, "capture")] {
        for (role, role_name) in [(eConsole, "Console"), (eCommunications, "Communications")] {
            out.push(endpoint(enumerator, flow, flow_name, role, role_name));
        }
    }
    out
}

fn endpoint(
    enumerator: &IMMDeviceEnumerator,
    flow: EDataFlow,
    flow_name: &'static str,
    role: ERole,
    role_name: &'static str,
) -> Endpoint {
    let device =
        unsafe { enumerator.GetDefaultAudioEndpoint(flow, role) }.map_err(|e| e.to_string());
    let id = device.as_ref().map_err(Clone::clone).and_then(device_id);
    let name = device.as_ref().map_err(Clone::clone).and_then(device_name);
    let volume = device.as_ref().map_err(Clone::clone).and_then(|d| {
        unsafe { d.Activate::<IAudioEndpointVolume>(CLSCTX_ALL, None) }.map_err(|e| e.to_string())
    });
    Endpoint {
        flow: flow_name,
        role: role_name,
        muted: volume.as_ref().map_err(Clone::clone).and_then(|v| {
            unsafe { v.GetMute() }
                .map(|b| b.as_bool())
                .map_err(|e| e.to_string())
        }),
        volume: volume
            .as_ref()
            .map_err(Clone::clone)
            .and_then(|v| unsafe { v.GetMasterVolumeLevelScalar() }.map_err(|e| e.to_string())),
        id,
        name,
    }
}

/// Calls `f` with each active playback device, its index and its id. A device
/// that could not be listed or opened is an error.
fn each_playback_device(
    enumerator: &IMMDeviceEnumerator,
    errors: &mut Vec<String>,
    mut f: impl FnMut(u32, &IMMDevice, Result<String, String>),
) {
    let collection = match unsafe { enumerator.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE) } {
        Ok(collection) => collection,
        Err(e) => {
            errors.push(format!("playback device enumeration failed: {e}"));
            return;
        }
    };
    let count = match unsafe { collection.GetCount() } {
        Ok(count) => count,
        Err(e) => {
            errors.push(format!("playback device count failed: {e}"));
            return;
        }
    };
    for index in 0..count {
        let Ok(device) = (unsafe { collection.Item(index) }) else {
            errors.push(format!("playback device {index} could not be opened"));
            continue;
        };
        let id = device_id(&device);
        f(index, &device, id);
    }
}

/// Windows の既定（Console）は候補の目印。アプリの音を追う実際の取得先は
/// 収音開始後の [systap:target] で別に知らせる。
pub fn list_playback_devices() -> Result<(), String> {
    wasapi::initialize_mta()
        .ok()
        .map_err(|e| format!("COM initialization failed: {e}"))?;
    let enumerator = device_enumerator()?;
    let default = unsafe { enumerator.GetDefaultAudioEndpoint(eRender, eConsole) }
        .ok()
        .and_then(|d| device_id(&d).ok());
    let mut errors = Vec::new();
    let mut listed = 0;
    let mut skipped = 0;
    each_playback_device(&enumerator, &mut errors, |_, device, id| {
        let Ok(id) = id else {
            skipped += 1;
            return;
        };
        let peak = unsafe { device.Activate::<IAudioMeterInformation>(CLSCTX_ALL, None) }
            .and_then(|meter| unsafe { meter.GetPeakValue() })
            .ok();
        let name = device_name(device).unwrap_or_else(|_| id.clone());
        if let Some(row) =
            crate::inspect::playback_row(&id, &name, default.as_ref() == Some(&id), peak)
        {
            println!("{row}");
            listed += 1;
        } else {
            skipped += 1;
        }
    });
    if skipped > 0 {
        errors.push(format!("playback devices without usable IDs: {skipped}"));
    }
    if listed == 0 && !errors.is_empty() {
        return Err(errors.join("; "));
    }
    for error in errors {
        eprintln!("[systap:device] {error}");
    }
    Ok(())
}

/// The audio sessions on `device`.
fn session_controls(device: &IMMDevice) -> windows::core::Result<Vec<IAudioSessionControl>> {
    let manager = unsafe { device.Activate::<IAudioSessionManager2>(CLSCTX_ALL, None) }?;
    let sessions = unsafe { manager.GetSessionEnumerator() }?;
    let count = unsafe { sessions.GetCount() }?;
    Ok((0..count)
        .filter_map(|index| unsafe { sessions.GetSession(index) }.ok())
        .collect())
}

fn session_pid(control: &IAudioSessionControl) -> u32 {
    control
        .cast::<IAudioSessionControl2>()
        .and_then(|c| unsafe { c.GetProcessId() })
        .unwrap_or(0)
}

fn session_peak(control: &IAudioSessionControl) -> Result<f32, String> {
    control
        .cast::<IAudioMeterInformation>()
        .and_then(|m| unsafe { m.GetPeakValue() })
        .map_err(|e| e.to_string())
}

/// Every audible session's meter right now, as `(device id, pid, peak)`, for choosing
/// the device to record (#408). What could not be read is an error, with the
/// reason; a session whose meter could not be read is left out.
pub fn session_peaks(enumerator: &IMMDeviceEnumerator) -> (Vec<(String, u32, f32)>, Vec<String>) {
    let mut out = Vec::new();
    let mut errors = Vec::new();
    let mut failed = Vec::new();
    each_playback_device(enumerator, &mut errors, |index, device, id| {
        let id = match id {
            Ok(id) => id,
            Err(e) => {
                failed.push(format!("playback device {index} has no id: {e}"));
                return;
            }
        };
        match session_controls(device) {
            Ok(controls) => {
                // Read four times a second: an inaudible session is left
                // before its process id is asked for.
                for control in controls {
                    if let Ok(peak) = session_peak(&control) {
                        if peak >= crate::inspect::AUDIBLE_PEAK {
                            out.push((id.clone(), session_pid(&control), peak));
                        }
                    }
                }
            }
            Err(e) => failed.push(format!("session enumeration failed on {id:?}: {e}")),
        }
    });
    errors.extend(failed);
    (out, errors)
}

/// A COM device enumerator for [`session_peaks`], on the calling thread.
pub fn device_enumerator() -> Result<IMMDeviceEnumerator, String> {
    unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }
        .map_err(|e| format!("device enumeration failed: {e}"))
}

/// Every session on every active playback device, with the meter read now
/// added to `window`. Devices whose sessions could not be listed are errors.
fn sessions(
    enumerator: &IMMDeviceEnumerator,
    cache: &mut Names,
    window: &mut PeakWindow,
) -> (Vec<Session>, Vec<String>) {
    let mut out = Vec::new();
    let mut errors = Vec::new();
    let mut failed = Vec::new();
    each_playback_device(enumerator, &mut errors, |index, device, id| {
        let label = match id {
            Ok(id) => cache.device(device, &id).unwrap_or(id),
            Err(e) => format!("device {index} ({e})"),
        };
        match session_controls(device) {
            Ok(controls) => {
                for control in controls {
                    out.push(session(&control, &label, cache, window));
                }
            }
            Err(e) => failed.push(format!("session enumeration failed on {label:?}: {e}")),
        }
    });
    errors.extend(failed);
    (out, errors)
}

fn session(
    control: &IAudioSessionControl,
    label: &str,
    cache: &mut Names,
    window: &mut PeakWindow,
) -> Session {
    let state = match unsafe { control.GetState() } {
        Ok(s) if s == AudioSessionStateActive => "active",
        Ok(s) if s == AudioSessionStateExpired => "expired",
        Ok(_) => "inactive",
        Err(_) => "unknown",
    };
    let pid = session_pid(control);
    let volume = control
        .cast::<ISimpleAudioVolume>()
        .map_err(|e| e.to_string());
    let peak = session_peak(control);
    if let Ok(peak) = peak {
        window.observe(label, pid, peak);
    }
    Session {
        process: cache.process(pid),
        pid,
        state,
        device: label.to_string(),
        muted: volume.as_ref().map_err(Clone::clone).and_then(|v| {
            unsafe { v.GetMute() }
                .map(|b| b.as_bool())
                .map_err(|e| e.to_string())
        }),
        volume: volume
            .as_ref()
            .map_err(Clone::clone)
            .and_then(|v| unsafe { v.GetMasterVolume() }.map_err(|e| e.to_string())),
        peak,
    }
}

fn device_id(device: &IMMDevice) -> Result<String, String> {
    let id = unsafe { device.GetId() }.map_err(|e| e.to_string())?;
    let text = unsafe { id.to_string() }.map_err(|e| e.to_string());
    unsafe { CoTaskMemFree(Some(id.0.cast())) };
    text
}

fn device_name(device: &IMMDevice) -> Result<String, String> {
    wasapi::Device::from_immdevice(device.clone())
        .and_then(|device| device.get_friendlyname())
        .map_err(|e| e.to_string())
}

/// The device with this id. Not `wasapi::DeviceEnumerator::get_device`: in
/// 0.23 it hands `GetDevice` a pointer into a temporary `HSTRING` freed
/// before the call reads it, and opening by id failed at random with
/// 0x80070002 (#408). The id is kept alive here for the call.
pub fn device_by_id(id: &str) -> Result<wasapi::Device, String> {
    let enumerator = device_enumerator()?;
    let wide = HSTRING::from(id);
    let device = unsafe { enumerator.GetDevice(&wide) }.map_err(|e| e.to_string())?;
    wasapi::Device::from_immdevice(device).map_err(|e| e.to_string())
}

/// The executable's file name. Session 0 (system sounds) has no process.
fn process_name(pid: u32) -> Result<String, String> {
    if pid == 0 {
        return Err("system sounds (no process)".into());
    }
    let handle = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) }
        .map_err(|e| e.to_string())?;
    let mut buffer = [0u16; 1024];
    let mut len = buffer.len() as u32;
    let result = unsafe {
        QueryFullProcessImageNameW(
            handle,
            PROCESS_NAME_WIN32,
            PWSTR(buffer.as_mut_ptr()),
            &mut len,
        )
    };
    let _ = unsafe { CloseHandle(handle) };
    result.map_err(|e| e.to_string())?;
    let path = String::from_utf16_lossy(&buffer[..len as usize]);
    Ok(path.rsplit('\\').next().unwrap_or(&path).to_string())
}

fn wall_now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}
