//! One application-owned registry and child supervisor for Husky and Doberman.
//! The dog chooses argv and the public snapshot projection; every process and
//! event uses the same lifetime, capacity, stop and generation rules (#2743).

use crate::core_command::{canonical_project, doggies_command, now_ms};
use crate::secrets::{SecretCapability, SecretStore};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::io::{BufRead, BufReader, Write};
use std::process::{Command as StdCommand, Stdio};
use std::sync::{
    atomic::{AtomicU64, Ordering},
    mpsc, Mutex,
};
use std::time::{Duration, Instant};
use tauri::Manager;

const IDLE_MS: u64 = 15 * 60 * 1000;
const MAX_CHATS: usize = 4;
const STOP_GRACE: Duration = Duration::from_secs(7);
const CLOSE_GRACE: Duration = Duration::from_secs(30);
const CLOSED_RETENTION_MS: u64 = 15 * 60 * 1000;
const MAX_VIEW_BYTES: usize = 128 * 1024;
static GENERATION: AtomicU64 = AtomicU64::new(1);

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
enum Dog {
    Husky,
    Doberman,
}
impl Dog {
    fn name(self) -> &'static str {
        match self {
            Self::Husky => "husky",
            Self::Doberman => "doberman",
        }
    }
}
type JobKey = (Dog, String, String);

#[derive(Default)]
pub struct ConversationJobs(Mutex<HashMap<JobKey, Job>>);

#[derive(Clone, Serialize)]
#[serde(rename_all = "camelCase")]
struct Turn {
    request_id: String,
    turn_key: Option<String>,
    view: Value,
    prompt: String,
    text: String,
    started_at: u64,
    received_at: u64,
    sent: bool,
    status: String,
    activity: Option<Value>,
    /// provider の再試行の知らせ（#3103）。次の応答・tool 活動・ターン終了で消す。
    retry: Option<Value>,
    result: Option<Value>,
    stop_requested: bool,
}
struct Job {
    dog: Dog,
    job_id: String,
    backend: String,
    generation: u64,
    project_dir: String,
    // The path the desktop sent, returned unchanged so it matches the project registry
    // (Windows canonicalization yields `\\?\C:\...`, #3126). Identity uses `project_dir`.
    requested_project_dir: String,
    view: Value,
    revision: u64,
    chat_key: Option<String>,
    pid: u32,
    runlog_dir: Option<String>,
    connection: String,
    turns: Vec<Turn>,
    can_send: bool,
    ended: bool,
    end_reason: Option<String>,
    title: Option<String>,
    warnings: Vec<Value>,
    error: Option<String>,
    /// 元の会話には続けられない理由の名前（Issue #383。子の `error` の `fork_reason`）。画面が分岐の操作を出す。
    fork_reason: Option<String>,
    closed_at: Option<u64>,
    stdin: Option<mpsc::Sender<Value>>,
    requests: HashSet<String>,
    last_used: u64,
    closing_at: Option<Instant>,
    stop_at: Option<Instant>,
    /// response_text_delta accepted since the last count line (#3437). Each delta is not logged;
    /// the count goes on the next response_text_done or turn-end line, or on close.
    unlogged_deltas: u64,
    /// 最新の文脈の消費（#136）。回ではなく会話に持ち、次の依頼の間も残す。
    /// 未受信は None、取得に失敗した回の後は `{"percentage": null}`（前の値は残さない）。犬に依らずスナップショットの
    /// 共通部に載せ、出すかどうかは画面が決める（Husky だけが表示する）。
    context_usage: Option<Value>,
}
impl Job {
    fn busy(&self) -> bool {
        self.turns
            .last()
            .is_some_and(|t| matches!(t.status.as_str(), "submitted" | "streaming"))
    }
    fn snapshot(&self) -> Value {
        let common = json!({
            "jobId": self.job_id, "generation": self.generation, "projectDir": self.requested_project_dir,
            "backend": self.backend,
            "revision": self.revision, "chatKey": self.chat_key, "pid": self.pid,
            "runlogDir": self.runlog_dir, "connection": self.connection, "title": self.title,
            "warnings": self.warnings, "error": self.error, "forkReason": self.fork_reason, "closedAt": self.closed_at,
            "endReason": self.end_reason, "contextUsage": self.context_usage,
        });
        let mut object = common.as_object().expect("snapshot object").clone();
        match self.dog {
            Dog::Husky => {
                object.insert("view".into(), self.view.clone());
                object.insert("turn".into(), self.turns.last().map(|t| json!({
                    "requestId": t.request_id, "turnKey": t.turn_key, "view": t.view,
                    "status": if t.status == "completed" || t.status == "stopped" || t.status == "not_sent" { "ready" } else if t.status == "failed" || t.status == "unconfirmed" { "error" } else { &t.status },
                    "text": t.text, "activity": t.activity, "retry": t.retry, "result": t.result, "stopRequested": t.stop_requested,
                })).unwrap_or(Value::Null));
            }
            Dog::Doberman => {
                object.insert("turns".into(), Value::Array(self.turns.iter().map(|t| json!({
                    "turnKey": t.turn_key, "prompt": t.prompt, "text": t.text,
                    "startedAt": t.started_at, "receivedAt": t.received_at, "sent": t.sent,
                    "status": t.status, "activity": t.activity, "result": t.result,
                    "stopRequested": t.stop_requested,
                })).collect()));
                object.insert("canSend".into(), json!(self.can_send));
                object.insert("ended".into(), json!(self.ended));
            }
        }
        Value::Object(object)
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HuskyStartRequest {
    job_id: String,
    repo_root: String,
    project_dir: String,
    chat_key: Option<String>,
    fixture_home: Option<String>,
    view: Value,
    backend: Option<String>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct DobermanStartRequest {
    job_id: String,
    repo_root: String,
    project_dir: String,
    chat_key: String,
    require_existing: bool,
    backend: String,
    fixture_home: Option<String>,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HuskyPromptRequest {
    project_dir: String,
    job_id: String,
    request_id: String,
    text: String,
    view: Value,
    generation: u64,
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct DobermanPromptRequest {
    project_dir: String,
    job_id: String,
    turn_key: String,
    text: String,
    #[serde(default)]
    review_minutes: bool,
    #[serde(default)]
    context_proposal: bool,
    proposal_revision: Option<String>,
    generation: u64,
}
struct Start {
    dog: Dog,
    job_id: String,
    repo_root: String,
    project_dir: String,
    chat_key: Option<String>,
    require_existing: bool,
    backend: String,
    fixture_home: Option<String>,
    view: Value,
}
fn bounded_id(value: &str) -> Result<(), String> {
    if value.is_empty() || value.len() > 1024 || value.chars().any(char::is_control) {
        return Err("invalid request ID".into());
    }
    Ok(())
}
fn validate_key(key: &str, prefix: &str) -> Result<(), String> {
    if !key.strip_prefix(prefix).is_some_and(|tail| {
        tail.len() == 32
            && tail
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
    }) {
        return Err("invalid conversation/turn key".into());
    }
    Ok(())
}
fn check_view(view: &Value) -> Result<(), String> {
    if serde_json::to_vec(view).map_err(|e| e.to_string())?.len() > MAX_VIEW_BYTES {
        return Err("view is too large".into());
    }
    Ok(())
}
fn capabilities(backend: &str) -> Result<Vec<SecretCapability>, String> {
    match backend {
        "claude" => Ok(vec![SecretCapability::Claude]),
        "codex" => Ok(vec![SecretCapability::Codex]),
        _ => Err("unsupported backend".into()),
    }
}
#[tauri::command]
pub async fn start_husky_chat(
    app: tauri::AppHandle,
    secrets: tauri::State<'_, SecretStore>,
    request: HuskyStartRequest,
) -> Result<Value, String> {
    bounded_id(&request.job_id)?;
    check_view(&request.view)?;
    if let Some(key) = &request.chat_key {
        validate_key(key, "sk1-")?;
    }
    let backend = request.backend.unwrap_or_else(|| "claude".into());
    let env = secrets.resolve(&capabilities(&backend)?, "husky chat")?;
    tauri::async_runtime::spawn_blocking(move || {
        start(
            app,
            Start {
                dog: Dog::Husky,
                job_id: request.job_id,
                repo_root: request.repo_root,
                project_dir: request.project_dir,
                chat_key: request.chat_key,
                require_existing: false,
                backend,
                fixture_home: request.fixture_home,
                view: request.view,
            },
            env,
        )
    })
    .await
    .map_err(|e| e.to_string())?
}
#[tauri::command]
pub async fn start_doberman_chat(
    app: tauri::AppHandle,
    secrets: tauri::State<'_, SecretStore>,
    request: DobermanStartRequest,
) -> Result<Value, String> {
    bounded_id(&request.job_id)?;
    validate_key(&request.chat_key, "sk1-")?;
    let env = secrets.resolve(&capabilities(&request.backend)?, "doberman chat")?;
    tauri::async_runtime::spawn_blocking(move || {
        start(
            app,
            Start {
                dog: Dog::Doberman,
                job_id: request.job_id,
                repo_root: request.repo_root,
                project_dir: request.project_dir,
                chat_key: Some(request.chat_key),
                require_existing: request.require_existing,
                backend: request.backend,
                fixture_home: request.fixture_home,
                view: Value::Null,
            },
            env,
        )
    })
    .await
    .map_err(|e| e.to_string())?
}
fn argv(request: &Start, project: &str) -> Vec<String> {
    let mut args = vec![request.dog.name().into(), "chat".into(), "--json".into()];
    if request.dog == Dog::Doberman {
        args.push("--close-on-eof".into());
    }
    if let Some(key) = &request.chat_key {
        args.extend(["--chat-key".into(), key.clone()]);
        if request.dog == Dog::Husky || request.require_existing {
            args.push("--require-existing".into());
        }
    }
    args.extend([
        "--backend".into(),
        request.backend.clone(),
        "--".into(),
        project.into(),
    ]);
    args
}
fn active_count(jobs: &HashMap<JobKey, Job>) -> usize {
    jobs.values().filter(|j| j.connection != "closed").count()
}

fn fixture_home_env(home: Option<&str>, debug: bool) -> HashMap<String, String> {
    match home.filter(|home| debug && !home.is_empty()) {
        Some(home) => [
            ("HOME".into(), home.into()),
            ("USERPROFILE".into(), home.into()),
        ]
        .into(),
        None => HashMap::new(),
    }
}

#[tauri::command]
pub fn resolve_fixture_home_env(fixture_home: Option<String>) -> HashMap<String, String> {
    let env = fixture_home_env(fixture_home.as_deref(), cfg!(debug_assertions));
    if !env.is_empty() {
        crate::lifecycle::emit(
            json!({"source":"native", "event":"fixture_home", "env_names":"HOME,USERPROFILE"}),
        );
    }
    env
}
fn eviction_candidate(jobs: &HashMap<JobKey, Job>) -> Option<JobKey> {
    if jobs.values().any(|j| j.connection == "closing") {
        return None;
    }
    jobs.iter()
        .filter(|(_, j)| j.connection == "ready" && !j.busy())
        .min_by_key(|(_, j)| j.last_used)
        .map(|(key, _)| key.clone())
}
/// 同じ会話のジョブが見つかったときの扱い。
#[derive(Debug)]
enum Reuse {
    /// 生きているジョブをそのまま使う。
    Snapshot(Value),
    /// 閉じ終わるのを待ってから決め直す。
    Wait,
    /// 終了済みなので新しく起動する。
    Spawn,
}
/// 見つかった同じ会話のジョブをどう扱うか。両方の検索経路がこの 1 か所で決める。
/// 接続先が違うとき（Issue #435）、元の会話に続けてよいかは子が判定し分岐を案内する（Issue #383）ので、
/// ここでは同じ会話を 2 つの接続先で同時に動かさないことだけを守る。
/// 終了済みは置き換え、待機中は閉じて閉じ終わりを待ち、実行中だけ断る。
fn reuse(job: &mut Job, backend: &str) -> Result<Reuse, String> {
    if job.backend != backend && job.connection != "closing" {
        let action = if job.connection == "closed" {
            "replace"
        } else if job.busy() {
            "refused_busy"
        } else {
            "close"
        };
        log::warn!(
            "conversation backend_changed dog={} job_id={} from={} to={backend} connection={} action={action}",
            job.dog.name(),
            job.job_id,
            job.backend,
            job.connection
        );
        match action {
            "refused_busy" => {
                return Err("この会話は実行中です。終わってから送ってください。".into())
            }
            "close" => request_close(job, "backend_changed"),
            _ => {}
        }
    }
    Ok(match job.connection.as_str() {
        "closed" => Reuse::Spawn,
        "closing" => Reuse::Wait,
        _ => Reuse::Snapshot(job.snapshot()),
    })
}
fn start(
    app: tauri::AppHandle,
    mut request: Start,
    mut env: HashMap<String, String>,
) -> Result<Value, String> {
    let project = canonical_project(&request.project_dir)?;
    env.extend(resolve_fixture_home_env(request.fixture_home.clone()));
    let key = (request.dog, project.clone(), request.job_id.clone());
    let state = app.state::<ConversationJobs>();
    let deadline = Instant::now() + CLOSE_GRACE + Duration::from_secs(2);
    let mut jobs = loop {
        let mut jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
        jobs.retain(|_, job| {
            job.closed_at
                .is_none_or(|at| now_ms().saturating_sub(at) < CLOSED_RETENTION_MS)
        });
        let mut found = match jobs.get_mut(&key) {
            Some(job) => {
                if request.chat_key.is_none() {
                    request.chat_key = job.chat_key.clone();
                }
                if job.chat_key != request.chat_key {
                    return Err("chat belongs to another project".into());
                }
                reuse(job, &request.backend)?
            }
            None => Reuse::Spawn,
        };
        if let (Reuse::Spawn, Some(chat_key)) = (&found, &request.chat_key) {
            if let Some(job) = jobs.values_mut().find(|j| {
                j.dog == request.dog
                    && j.project_dir == project
                    && j.chat_key.as_ref() == Some(chat_key)
                    && j.connection != "closed"
            }) {
                found = reuse(job, &request.backend)?;
            }
        }
        match found {
            Reuse::Snapshot(snapshot) => return Ok(snapshot),
            Reuse::Wait => {}
            Reuse::Spawn if active_count(&jobs) < MAX_CHATS => break jobs,
            Reuse::Spawn => {
                if let Some(id) = eviction_candidate(&jobs) {
                    request_close(jobs.get_mut(&id).expect("idle candidate"), "capacity");
                } else if !jobs.values().any(|j| j.connection == "closing") {
                    log::warn!(
                        "conversation capacity_refused dog={} job_id={} limit={MAX_CHATS}",
                        request.dog.name(),
                        request.job_id
                    );
                    return Err(
                        "4つの会話が使用中です。いずれかの作業を停止してから送信してください。"
                            .into(),
                    );
                }
            }
        }
        if Instant::now() >= deadline {
            return Err("会話の終了を待っています".into());
        }
        drop(jobs);
        std::thread::sleep(Duration::from_millis(50));
    };
    let mut command: StdCommand =
        doggies_command(&app, &request.repo_root, argv(&request, &project))?
            .envs(&env)
            .into();
    command
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    std::os::unix::process::CommandExt::process_group(&mut command, 0);
    let mut child = command.spawn().map_err(|e| {
        log::error!(
            "conversation spawn_failed dog={} job_id={} error={e}",
            request.dog.name(),
            request.job_id
        );
        e.to_string()
    })?;
    // 接続先を変えて置き換えたジョブのターンも引き継ぎ、会話の表示を欠かさない（Issue #435）。
    let prior_turns = jobs
        .get(&key)
        .map(|job| job.turns.clone())
        .unwrap_or_default();
    let requests = prior_turns.iter().map(|t| t.request_id.clone()).collect();
    let generation = GENERATION.fetch_add(1, Ordering::Relaxed);
    let (input_tx, input_rx) = mpsc::channel::<Value>();
    let input = child.stdin.take().expect("piped child stdin");
    let job = Job {
        dog: request.dog,
        job_id: request.job_id.clone(),
        backend: request.backend,
        generation,
        project_dir: project,
        // A second start for a live job returns that job's snapshot above, so the first path stays.
        // stellar:debt(test) start() needs an AppHandle, so this is checked by reading only. upgrade: test start through a registry seam
        requested_project_dir: request.project_dir,
        view: request.view,
        revision: 1,
        chat_key: request.chat_key,
        pid: child.id(),
        runlog_dir: None,
        connection: "starting".into(),
        turns: prior_turns,
        can_send: true,
        ended: false,
        end_reason: None,
        title: None,
        warnings: vec![],
        error: None,
        closed_at: None,
        stdin: Some(input_tx),
        requests,
        last_used: now_ms(),
        closing_at: None,
        stop_at: None,
        unlogged_deltas: 0,
        context_usage: None,
        fork_reason: None,
    };
    let snapshot = job.snapshot();
    log::info!(
        "conversation spawned dog={} job_id={} pid={} generation={generation}",
        request.dog.name(),
        job.job_id,
        job.pid
    );
    jobs.insert(key.clone(), job);
    drop(jobs);
    let writer_app = app.clone();
    let writer_key = key.clone();
    std::thread::spawn(move || {
        let mut input = input;
        for command in input_rx {
            let result = writeln!(input, "{command}").and_then(|_| input.flush());
            log::info!(
                "conversation stdin dog={} job_id={} command={} ok={}",
                writer_key.0.name(),
                writer_key.2,
                command["type"],
                result.is_ok()
            );
            if let Err(error) = result {
                with_job(&writer_app, &writer_key, generation, |job| {
                    job.error = Some(format!("会話への送信に失敗しました: {error}"));
                    mark_unconfirmed(job);
                    job.connection = "closing".into();
                    job.revision += 1;
                    job.closing_at.get_or_insert(Instant::now());
                    job.stdin.take();
                });
                break;
            }
            if command["type"] == "close" {
                break;
            }
        }
    });
    if let Some(stderr) = child.stderr.take() {
        let id = key.clone();
        std::thread::spawn(move || {
            for line in BufReader::new(stderr).split(b'\n').map_while(Result::ok) {
                log::warn!(
                    "conversation stderr dog={} job_id={} {}",
                    id.0.name(),
                    id.2,
                    String::from_utf8_lossy(&line)
                );
            }
        });
    }
    let (sender, receiver) = mpsc::channel();
    if let Some(stdout) = child.stdout.take() {
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).split(b'\n') {
                if sender.send(line).is_err() {
                    break;
                }
            }
        });
    }
    std::thread::spawn(move || supervise(app, key, generation, child, receiver));
    Ok(snapshot)
}
fn with_job(app: &tauri::AppHandle, key: &JobKey, generation: u64, update: impl FnOnce(&mut Job)) {
    if let Ok(mut jobs) = app.state::<ConversationJobs>().0.lock() {
        if let Some(job) = jobs.get_mut(key).filter(|j| j.generation == generation) {
            update(job);
        }
    }
}
fn supervise(
    app: tauri::AppHandle,
    key: JobKey,
    generation: u64,
    mut child: std::process::Child,
    receiver: mpsc::Receiver<std::io::Result<Vec<u8>>>,
) {
    let mut exited = None;
    let mut pipes_closed = false;
    let mut killed = false;
    loop {
        match receiver.recv_timeout(Duration::from_millis(50)) {
            Ok(Ok(line)) => with_job(&app, &key, generation, |job| apply_stdout(job, &line)),
            Ok(Err(error)) => log::error!(
                "conversation stdout_failed dog={} job_id={} error={error}",
                key.0.name(),
                key.2
            ),
            Err(mpsc::RecvTimeoutError::Disconnected) => {
                pipes_closed = true;
                std::thread::sleep(Duration::from_millis(50));
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {}
        }
        if exited.is_none() {
            match child.try_wait() {
                Ok(Some(status)) => {
                    log::info!(
                        "conversation exited dog={} job_id={} status={status}",
                        key.0.name(),
                        key.2
                    );
                    exited = Some(Instant::now());
                    with_job(&app, &key, generation, |job| {
                        job.stdin.take();
                        job.connection = "closing".into();
                        job.revision += 1;
                    });
                }
                Err(error) => {
                    log::error!(
                        "conversation wait_failed dog={} job_id={} error={error}",
                        key.0.name(),
                        key.2
                    );
                    with_job(&app, &key, generation, |job| {
                        request_close(job, "wait_failed")
                    });
                }
                Ok(None) => {}
            }
        }
        with_job(&app, &key, generation, |job| {
            if idle_expired(job, now_ms()) {
                request_close(job, "idle");
            }
            if !killed
                && (job.stop_at.is_some_and(|at| at.elapsed() >= STOP_GRACE)
                    || job.closing_at.is_some_and(|at| at.elapsed() >= CLOSE_GRACE)
                    || exited.is_some_and(|at| at.elapsed() >= CLOSE_GRACE))
            {
                let reason = if job.stop_at.is_some() {
                    "stop_timeout"
                } else {
                    "close_timeout"
                };
                let result = crate::proc::kill_process_group(job.pid);
                log::warn!(
                    "conversation killed dog={} job_id={} reason={reason} result={result}",
                    key.0.name(),
                    key.2
                );
                killed = true;
            }
        });
        if exited.is_some() && (pipes_closed || killed) {
            break;
        }
    }
    with_job(&app, &key, generation, settle_closed);
}
/// The process is gone. A reason the child already reported (e.g. a stop before the LLM, #3296)
/// stays; the generic text only fills in when the child said nothing.
fn settle_closed(job: &mut Job) {
    if job.busy() {
        job.error.get_or_insert_with(|| {
            "結果を確認できません。同じ会話を明示的に再開してください。".into()
        });
        mark_unconfirmed(job);
    }
    if !job.ended && job.error.is_none() {
        job.error = Some("終了記録を確認できません".into());
    }
    if job.unlogged_deltas > 0 {
        log::info!(
            "conversation deltas_unlogged dog={} job_id={} deltas={}",
            job.dog.name(),
            job.job_id,
            job.unlogged_deltas
        );
        job.unlogged_deltas = 0;
    }
    job.connection = "closed".into();
    job.closed_at = Some(now_ms());
    job.revision += 1;
}
fn idle_expired(job: &Job, now: u64) -> bool {
    job.connection == "ready" && !job.busy() && now.saturating_sub(job.last_used) >= IDLE_MS
}
fn mark_unconfirmed(job: &mut Job) {
    if let Some(turn) = job
        .turns
        .last_mut()
        .filter(|t| matches!(t.status.as_str(), "submitted" | "streaming"))
    {
        turn.status = "unconfirmed".into();
    }
}
fn write_command(job: &mut Job, command: Value) -> Result<(), String> {
    let result = job
        .stdin
        .as_ref()
        .ok_or("chat input is closed".to_string())
        .and_then(|input| input.send(command.clone()).map_err(|e| e.to_string()));
    log::info!(
        "conversation stdin_queued dog={} job_id={} command={} ok={}",
        job.dog.name(),
        job.job_id,
        command["type"],
        result.is_ok()
    );
    if let Err(error) = &result {
        job.error = Some(format!("会話への送信に失敗しました: {error}"));
        job.revision += 1;
    }
    result
}
fn request_stop(job: &mut Job) -> Result<(), String> {
    if job.connection == "closed" || job.closing_at.is_some() || !job.busy() {
        return Ok(());
    }
    let turn = job.turns.last_mut().expect("busy turn");
    turn.stop_requested = true;
    let key = turn.turn_key.clone();
    job.last_used = now_ms();
    job.revision += 1;
    job.stop_at.get_or_insert(Instant::now());
    write_command(job, json!({"type":"stop", "turn_key":key}))
}
fn request_close(job: &mut Job, reason: &str) {
    if job.connection == "closed" || job.closing_at.is_some() {
        return;
    }
    log::info!(
        "conversation close_requested dog={} job_id={} reason={reason}",
        job.dog.name(),
        job.job_id
    );
    if job.busy() {
        job.stop_at.get_or_insert(Instant::now());
    }
    let _ = write_command(job, json!({"type":"close"}));
    job.connection = "closing".into();
    job.revision += 1;
    job.closing_at = Some(Instant::now());
    job.stdin.take();
}
/// The INFO line for one stdout event, or None when it is not logged on its own (#3437).
/// Streamed fragments arrive hundreds per turn and are already in the child's RunLog, so only
/// their count is logged: always on response_text_done (one text block), and on the turn-end
/// events only while fragments are still uncounted (a stop or failure before the block closed).
fn event_log_line(job: &mut Job, event: &str, turn_key: &str) -> Option<String> {
    if event == "response_text_delta" {
        return None;
    }
    let mut line = format!(
        "conversation event dog={} job_id={} event={event} turn_key={turn_key}",
        job.dog.name(),
        job.job_id
    );
    let counts = match event {
        "response_text_done" => true,
        "response_finished" | "turn_completed" | "turn_stopped" | "turn_failed"
        | "turn_rejected" | "command_rejected" => job.unlogged_deltas > 0,
        _ => false,
    };
    if counts {
        line.push_str(&format!(" deltas={}", job.unlogged_deltas));
        job.unlogged_deltas = 0;
    }
    Some(line)
}
fn apply_stdout(job: &mut Job, bytes: &[u8]) {
    let Ok(value) = serde_json::from_slice::<Value>(bytes) else {
        log::warn!(
            "conversation invalid_stdout dog={} job_id={} bytes={}",
            job.dog.name(),
            job.job_id,
            bytes.len()
        );
        return;
    };
    let event = value["event"].as_str().unwrap_or("missing");
    let payload = &value["payload"];
    if let Some(key) = payload["chat_key"].as_str() {
        if job.chat_key.as_deref().is_some_and(|saved| saved != key) {
            log::warn!(
                "conversation mismatched_chat dog={} job_id={}",
                job.dog.name(),
                job.job_id
            );
            return;
        }
    }
    if let Some(line) = event_log_line(job, event, payload["turn_key"].as_str().unwrap_or("-")) {
        log::info!("{line}");
    }
    match event {
        "stream_started" => job.runlog_dir = payload["runlog_dir"].as_str().map(String::from),
        "chat_started" => {
            if job.chat_key.is_none() {
                job.chat_key = payload["chat_key"].as_str().map(String::from);
            }
        }
        "ready" => {
            if job.connection != "closing" {
                job.connection = "ready".into();
            }
            job.last_used = now_ms();
        }
        "chat_titled" => job.title = payload["title"].as_str().map(String::from),
        "metadata_write_failed" => {
            job.can_send = false;
            job.error = Some(format!(
                "会話の継続情報を保存できません: {}",
                payload["reason"]
            ));
        }
        "error" | "chat_error" => {
            job.can_send = false;
            job.fork_reason = payload["fork_reason"].as_str().map(String::from);
            // 子は依頼を読む前に止めた（Issue #383）。待っていた依頼は未送信として、画面が下書きに戻す。
            if job.fork_reason.is_some() {
                if let Some(turn) = job
                    .turns
                    .last_mut()
                    .filter(|t| matches!(t.status.as_str(), "submitted" | "streaming"))
                {
                    turn.status = "not_sent".into();
                    turn.result = Some(json!({"outcome": "not_sent", "stop_result": "not_sent"}));
                }
            }
            job.error = Some(
                payload["message"]
                    .as_str()
                    .or(payload["reason"].as_str())
                    .unwrap_or("chat_error")
                    .into(),
            );
        }
        "chat_ended" => {
            job.ended = true;
            job.end_reason = payload["reason"].as_str().map(String::from);
        }
        "preflight_warning" => {
            if job.warnings.len() < 32 {
                job.warnings.push(payload.clone());
            } else {
                log::warn!(
                    "conversation warning_dropped dog={} job_id={}",
                    job.dog.name(),
                    job.job_id
                );
            }
        }
        _ => {
            let Some(turn) = job.turns.last_mut() else {
                return;
            };
            let Some(turn_key) = payload["turn_key"].as_str() else {
                return;
            };
            if turn
                .turn_key
                .as_deref()
                .is_some_and(|saved| saved != turn_key)
                || !matches!(turn.status.as_str(), "submitted" | "streaming")
            {
                log::warn!(
                    "conversation stale_turn dog={} job_id={} event={event}",
                    job.dog.name(),
                    job.job_id
                );
                return;
            }
            if turn.turn_key.is_none() {
                turn.turn_key = Some(turn_key.into());
            }
            match event {
                "turn_queued" => {}
                "prompt_sent" => {
                    turn.sent = true;
                    turn.status = "streaming".into();
                }
                "tool_activity" => {
                    turn.activity = Some(payload.clone());
                    turn.retry = None;
                }
                "turn_retrying" => {
                    turn.retry = Some(json!({
                        "attempt": payload["attempt"], "maxAttempts": payload["max_attempts"],
                        "cause": payload["cause"],
                    }))
                }
                "response_text_delta" => {
                    turn.text.push_str(payload["text"].as_str().unwrap_or(""));
                    turn.retry = None;
                    job.unlogged_deltas += 1;
                }
                "response_text_done" => {}
                "context_usage" => {
                    let percentage = payload["percentage"]
                        .as_f64()
                        .filter(|_| payload["available"] == true);
                    job.context_usage = Some(json!({ "percentage": percentage }));
                }
                "response_finished" => {
                    if let Some(text) = payload["text"].as_str() {
                        turn.text = text.into();
                    }
                }
                "turn_stop_requested" => turn.stop_requested = true,
                "turn_completed" | "turn_stopped" | "turn_failed" | "turn_rejected"
                | "command_rejected" => {
                    turn.status = if event == "turn_rejected"
                        || event == "command_rejected"
                        || payload["stop_result"] == "not_sent"
                    {
                        "not_sent".into()
                    } else {
                        payload["outcome"].as_str().unwrap_or("failed").into()
                    };
                    if let Some(text) = payload["text"].as_str() {
                        turn.text = text.into();
                    }
                    turn.result = Some(payload.clone());
                    turn.activity = None;
                    turn.retry = None;
                    job.last_used = now_ms();
                    job.stop_at = None;
                }
                _ => return,
            }
            turn.received_at = now_ms();
        }
    }
    job.revision += 1;
}
fn get_mut<'a>(
    jobs: &'a mut HashMap<JobKey, Job>,
    dog: Dog,
    project: &str,
    id: &str,
) -> Result<&'a mut Job, String> {
    jobs.get_mut(&(dog, project.into(), id.into()))
        .ok_or("会話が見つかりません".into())
}
#[derive(Default)]
struct PromptPurpose {
    review_minutes: bool,
    context_proposal: bool,
    proposal_revision: Option<String>,
}

fn submit_prompt(
    job: &mut Job,
    request_id: String,
    turn_key: Option<String>,
    text: String,
    view: Value,
    purpose: PromptPurpose,
    generation: u64,
) -> Result<Value, String> {
    if job.generation != generation {
        return Err("stale_generation".into());
    }
    if job.requests.contains(&request_id) {
        return Err("duplicate_turn".into());
    }
    if text.trim().is_empty() {
        return Err("empty prompt".into());
    }
    if job.busy()
        || !job.can_send
        || matches!(job.connection.as_str(), "closing" | "closed")
        || job.error.is_some()
    {
        return Err("会話は送信できる状態ではありません".into());
    }
    job.requests.insert(request_id.clone());
    job.turns.push(Turn {
        request_id,
        turn_key: turn_key.clone(),
        view,
        prompt: text.clone(),
        text: String::new(),
        started_at: now_ms(),
        received_at: now_ms(),
        sent: false,
        status: "submitted".into(),
        activity: None,
        retry: None,
        result: None,
        stop_requested: false,
    });
    job.last_used = now_ms();
    job.revision += 1;
    if let Err(error) = write_command(
        job,
        json!({"type":"prompt", "turn_key":turn_key, "text":text, "review_minutes":purpose.review_minutes, "context_proposal":purpose.context_proposal, "proposal_revision":purpose.proposal_revision}),
    ) {
        mark_unconfirmed(job);
        request_close(job, "stdin_failed");
        return Err(error);
    }
    Ok(job.snapshot())
}
#[tauri::command]
pub fn send_husky_prompt(
    state: tauri::State<'_, ConversationJobs>,
    request: HuskyPromptRequest,
) -> Result<Value, String> {
    bounded_id(&request.request_id)?;
    check_view(&request.view)?;
    let project = canonical_project(&request.project_dir)?;
    let mut jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
    submit_prompt(
        get_mut(&mut jobs, Dog::Husky, &project, &request.job_id)?,
        request.request_id,
        None,
        request.text,
        request.view,
        PromptPurpose::default(),
        request.generation,
    )
}
#[tauri::command]
pub fn send_doberman_prompt(
    state: tauri::State<'_, ConversationJobs>,
    request: DobermanPromptRequest,
) -> Result<Value, String> {
    validate_key(&request.turn_key, "tk1-")?;
    let project = canonical_project(&request.project_dir)?;
    let mut jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
    submit_prompt(
        get_mut(&mut jobs, Dog::Doberman, &project, &request.job_id)?,
        request.turn_key.clone(),
        Some(request.turn_key),
        request.text,
        Value::Null,
        PromptPurpose {
            review_minutes: request.review_minutes,
            context_proposal: request.context_proposal,
            proposal_revision: request.proposal_revision,
        },
        request.generation,
    )
}
fn stop(
    state: &ConversationJobs,
    dog: Dog,
    project_dir: String,
    job_id: String,
    generation: u64,
) -> Result<(), String> {
    let project = canonical_project(&project_dir)?;
    let mut jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
    let job = get_mut(&mut jobs, dog, &project, &job_id)?;
    if job.generation != generation {
        return Err("stale_generation".into());
    }
    request_stop(job)
}
#[tauri::command]
pub fn stop_husky_turn(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
    job_id: String,
    generation: u64,
) -> Result<(), String> {
    stop(&state, Dog::Husky, project_dir, job_id, generation)
}
#[tauri::command]
pub fn stop_doberman_turn(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
    job_id: String,
    generation: u64,
) -> Result<(), String> {
    stop(&state, Dog::Doberman, project_dir, job_id, generation)
}
fn close(
    state: &ConversationJobs,
    dog: Dog,
    project_dir: String,
    job_id: String,
    generation: u64,
) -> Result<(), String> {
    let project = canonical_project(&project_dir)?;
    let mut jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
    let job = get_mut(&mut jobs, dog, &project, &job_id)?;
    if job.generation != generation {
        return Err("stale_generation".into());
    }
    request_close(job, "user");
    Ok(())
}
#[tauri::command]
pub fn close_husky_chat(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
    job_id: String,
    generation: u64,
) -> Result<(), String> {
    close(&state, Dog::Husky, project_dir, job_id, generation)
}
#[tauri::command]
pub fn close_doberman_chat(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
    job_id: String,
    generation: u64,
) -> Result<(), String> {
    close(&state, Dog::Doberman, project_dir, job_id, generation)
}
fn list(
    state: &ConversationJobs,
    dog: Dog,
    project: Option<&str>,
    known: Option<&HashMap<String, (u64, u64)>>,
) -> Result<Vec<Value>, String> {
    let jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
    Ok(jobs
        .values()
        .filter(|j| {
            j.dog == dog
                && project.is_none_or(|p| j.project_dir == p)
                && known.and_then(|k| k.get(&j.job_id)) != Some(&(j.generation, j.revision))
        })
        .map(Job::snapshot)
        .collect())
}
#[tauri::command]
pub fn list_husky_jobs(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
) -> Result<Vec<Value>, String> {
    let project = canonical_project(&project_dir)?;
    list(&state, Dog::Husky, Some(&project), None)
}
#[tauri::command]
pub fn list_doberman_jobs(
    state: tauri::State<'_, ConversationJobs>,
    known: Option<HashMap<String, (u64, u64)>>,
) -> Result<Vec<Value>, String> {
    list(&state, Dog::Doberman, None, known.as_ref())
}
fn get(
    state: &ConversationJobs,
    dog: Dog,
    project_dir: String,
    job_id: String,
) -> Result<Value, String> {
    let project = canonical_project(&project_dir)?;
    let mut jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
    Ok(get_mut(&mut jobs, dog, &project, &job_id)?.snapshot())
}
#[tauri::command]
pub fn get_husky_job(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
    job_id: String,
) -> Result<Value, String> {
    get(&state, Dog::Husky, project_dir, job_id)
}
#[tauri::command]
pub fn get_doberman_job(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
    job_id: String,
) -> Result<Value, String> {
    get(&state, Dog::Doberman, project_dir, job_id)
}
#[tauri::command]
pub fn forget_doberman_chat(
    state: tauri::State<'_, ConversationJobs>,
    project_dir: String,
    job_id: String,
    generation: u64,
) -> Result<(), String> {
    let project = canonical_project(&project_dir)?;
    let key = (Dog::Doberman, project, job_id);
    let mut jobs = state.0.lock().map_err(|_| "chat registry unavailable")?;
    if let Some(job) = jobs.get(&key) {
        if job.generation != generation {
            return Err("stale_generation".into());
        }
        if job.connection != "closed" {
            return Err("conversation_not_closed".into());
        }
    }
    jobs.remove(&key);
    Ok(())
}
pub fn shutdown(state: &ConversationJobs) {
    if let Ok(mut jobs) = state.0.lock() {
        for job in jobs.values_mut() {
            request_close(job, "app_exit");
        }
    }
    let deadline = Instant::now() + CLOSE_GRACE;
    let mut forced = false;
    loop {
        if let Ok(jobs) = state.0.lock() {
            if jobs.values().all(|j| j.connection == "closed") {
                return;
            }
            if !forced && Instant::now() >= deadline {
                for job in jobs.values().filter(|j| j.connection != "closed") {
                    log::warn!(
                        "conversation killed dog={} job_id={} reason=app_exit_timeout result={}",
                        job.dog.name(),
                        job.job_id,
                        crate::proc::kill_process_group(job.pid)
                    );
                }
                forced = true;
            }
            if forced && Instant::now() >= deadline + Duration::from_secs(2) {
                return;
            }
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fixture_home_is_only_injected_in_debug() {
        let env = fixture_home_env(Some("fixture"), true);
        assert_eq!(env.get("HOME").map(String::as_str), Some("fixture"));
        assert_eq!(env.get("USERPROFILE").map(String::as_str), Some("fixture"));
        assert!(fixture_home_env(Some("fixture"), false).is_empty());
        assert!(fixture_home_env(None, true).is_empty());
    }

    fn job(dog: Dog, id: &str) -> Job {
        let (tx, _rx) = mpsc::channel();
        Job {
            dog,
            job_id: id.into(),
            backend: "claude".into(),
            generation: 1,
            project_dir: "/project".into(),
            requested_project_dir: "/project".into(),
            view: json!({"chatId":"row"}),
            revision: 1,
            chat_key: Some(format!("sk1-{}", "a".repeat(32))),
            pid: 1,
            runlog_dir: None,
            connection: "ready".into(),
            turns: vec![],
            can_send: true,
            ended: false,
            end_reason: None,
            title: None,
            warnings: vec![],
            error: None,
            closed_at: None,
            stdin: Some(tx),
            requests: HashSet::new(),
            last_used: 100,
            closing_at: None,
            stop_at: None,
            unlogged_deltas: 0,
            context_usage: None,
            fork_reason: None,
        }
    }
    fn turn() -> Turn {
        Turn {
            request_id: "request".into(),
            turn_key: Some(format!("tk1-{}", "b".repeat(32))),
            view: json!({"text":"request"}),
            prompt: "request".into(),
            text: String::new(),
            started_at: 1,
            received_at: 1,
            sent: false,
            status: "submitted".into(),
            activity: None,
            retry: None,
            result: None,
            stop_requested: false,
        }
    }
    fn event(job: &mut Job, name: &str, mut fields: Value) {
        fields["chat_key"] = json!(job.chat_key);
        fields["turn_key"] = json!(format!("tk1-{}", "b".repeat(32)));
        apply_stdout(
            job,
            &serde_json::to_vec(&json!({"event":name,"payload":fields})).unwrap(),
        );
    }
    #[test]
    fn backend_selects_its_own_secret_capability() {
        assert_eq!(capabilities("codex").unwrap(), vec![SecretCapability::Codex]);
        assert_eq!(capabilities("claude").unwrap(), vec![SecretCapability::Claude]);
        assert!(capabilities("unknown").is_err());
    }

    #[test]
    fn capacity_and_idle_are_shared_across_dogs() {
        let mut jobs = HashMap::new();
        for index in 0..MAX_CHATS {
            let dog = if index % 2 == 0 {
                Dog::Husky
            } else {
                Dog::Doberman
            };
            let mut j = job(dog, &index.to_string());
            j.turns.push(turn());
            jobs.insert((dog, "/project".into(), index.to_string()), j);
        }
        assert_eq!(active_count(&jobs), MAX_CHATS);
        assert!(eviction_candidate(&jobs).is_none());
        jobs.get_mut(&(Dog::Husky, "/project".into(), "0".into()))
            .unwrap()
            .connection = "closed".into();
        assert_eq!(active_count(&jobs), MAX_CHATS - 1);
        let mut idle = job(Dog::Doberman, "idle");
        assert!(idle_expired(&idle, 100 + IDLE_MS));
        idle.turns.push(turn());
        assert!(!idle_expired(&idle, 100 + IDLE_MS));
    }
    #[test]
    fn identity_separates_dog_project_and_job() {
        let mut jobs = HashMap::from([
            (
                (Dog::Husky, "/project".into(), "same".into()),
                job(Dog::Husky, "same"),
            ),
            (
                (Dog::Doberman, "/project".into(), "same".into()),
                job(Dog::Doberman, "same"),
            ),
        ]);
        assert!(get_mut(&mut jobs, Dog::Husky, "/other", "same").is_err());
        assert!(get_mut(&mut jobs, Dog::Doberman, "/project", "same").is_ok());
        assert_eq!(jobs.len(), 2);
    }
    #[test]
    fn snapshot_returns_requested_path_while_identity_stays_canonical() {
        let mut j = job(Dog::Doberman, "row");
        j.project_dir = r"\\?\C:\project".into();
        j.requested_project_dir = r"C:\project".into();
        assert_eq!(j.snapshot()["projectDir"], r"C:\project");
        let mut jobs =
            HashMap::from([((Dog::Doberman, r"\\?\C:\project".into(), "row".into()), j)]);
        assert!(get_mut(&mut jobs, Dog::Doberman, r"\\?\C:\project", "row").is_ok());
        assert!(get_mut(&mut jobs, Dog::Doberman, r"C:\project", "row").is_err());
    }
    #[test]
    fn generation_duplicate_and_busy_guard_one_send() {
        let mut j = job(Dog::Doberman, "row");
        let (tx, rx) = mpsc::channel();
        j.stdin = Some(tx);
        let key = format!("tk1-{}", "b".repeat(32));
        assert!(submit_prompt(
            &mut j,
            key.clone(),
            Some(key.clone()),
            "hello".into(),
            Value::Null,
            PromptPurpose::default(),
            0
        )
        .is_err());
        assert!(submit_prompt(
            &mut j,
            key.clone(),
            Some(key.clone()),
            "hello".into(),
            Value::Null,
            PromptPurpose {
                context_proposal: true,
                ..Default::default()
            },
            1
        )
        .is_ok());
        let sent = rx.recv().unwrap();
        assert_eq!(sent["context_proposal"], json!(true));
        assert_eq!(sent["review_minutes"], json!(false));
        assert!(submit_prompt(
            &mut j,
            key,
            None,
            "again".into(),
            Value::Null,
            PromptPurpose::default(),
            1
        )
        .is_err());
        assert_eq!(j.turns.len(), 1);
    }
    #[test]
    fn stop_before_ready_targets_current_turn() {
        let (tx, rx) = mpsc::channel();
        let mut j = job(Dog::Husky, "row");
        j.connection = "starting".into();
        j.stdin = Some(tx);
        j.turns.push(turn());
        request_stop(&mut j).unwrap();
        assert!(j.turns[0].stop_requested && j.stop_at.is_some());
        assert_eq!(rx.recv().unwrap()["turn_key"], json!(j.turns[0].turn_key));
        assert_eq!(STOP_GRACE, Duration::from_secs(7));
        assert_eq!(CLOSE_GRACE, Duration::from_secs(30));
    }
    #[test]
    fn standard_event_transition_ignores_foreign_and_stale_turns() {
        let mut j = job(Dog::Doberman, "row");
        j.turns.push(turn());
        let before = j.revision;
        apply_stdout(&mut j, br#"{"event":"response_text_delta","payload":{"chat_key":"foreign","turn_key":"tk1-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","text":"bad"}}"#);
        apply_stdout(
            &mut j,
            br#"{"event":"response_text_delta","payload":{"turn_key":"foreign","text":"bad"}}"#,
        );
        assert_eq!(j.revision, before);
        event(&mut j, "response_text_delta", json!({"text":"part"}));
        event(&mut j, "response_text_done", json!({"text":"part"}));
        assert_eq!(j.turns[0].text, "part");
        event(
            &mut j,
            "turn_completed",
            json!({"text":"part final", "outcome":"completed", "history_persisted":true}),
        );
        assert_eq!(j.turns[0].text, "part final");
        assert!(!j.busy());
        let revision = j.revision;
        event(&mut j, "response_text_delta", json!({"text":"late"}));
        assert_eq!(j.revision, revision);
    }
    #[test]
    fn metadata_failure_and_process_loss_never_confirm_unknown_result() {
        let mut j = job(Dog::Doberman, "row");
        j.turns.push(turn());
        event(
            &mut j,
            "metadata_write_failed",
            json!({"reason":"disk_full"}),
        );
        assert!(!j.can_send && j.busy());
        mark_unconfirmed(&mut j);
        assert_eq!(j.turns[0].status, "unconfirmed");
        event(&mut j, "turn_completed", json!({"text":"late"}));
        assert_eq!(j.turns[0].status, "unconfirmed");
    }
    #[test]
    fn close_keeps_the_reason_the_child_reported() {
        // #3296: the child stops before the LLM and reports why on the wire; the first prompt is
        // still submitted, so the close must not replace that reason with the generic text.
        let reason = "会話を始められません。プロジェクトのパスが長すぎます（Windows の 260 文字の上限）。プロジェクトを浅い場所へ移してください。";
        let mut j = job(Dog::Husky, "row");
        j.turns.push(turn());
        event(&mut j, "error", json!({"message": reason}));
        settle_closed(&mut j);
        assert_eq!(j.error.as_deref(), Some(reason));
        assert_eq!(j.turns[0].status, "unconfirmed");
        assert_eq!(j.connection, "closed");

        let mut silent = job(Dog::Husky, "row");
        silent.turns.push(turn());
        settle_closed(&mut silent);
        assert_eq!(
            silent.error.as_deref(),
            Some("結果を確認できません。同じ会話を明示的に再開してください。")
        );
        assert_eq!(silent.turns[0].status, "unconfirmed");
    }
    #[test]
    fn public_snapshots_keep_each_pane_shape() {
        let mut husky = job(Dog::Husky, "row");
        husky.turns.push(turn());
        event(&mut husky, "response_text_delta", json!({"text":"途中"}));
        let mut doberman = job(Dog::Doberman, "row");
        doberman.turns.push(turn());
        assert_eq!(husky.snapshot()["turn"]["requestId"], "request");
        assert_eq!(husky.snapshot()["turn"]["text"], "途中");
        assert!(husky.snapshot().get("turns").is_none());
        assert_eq!(doberman.snapshot()["turns"][0]["prompt"], "request");
        assert!(doberman.snapshot().get("turn").is_none());
    }
    #[test]
    fn a_refused_open_carries_why_the_conversation_must_fork() {
        // Issue #383: 子が元の会話への追記を拒んだ理由の名前を、両犬のスナップショットに載せる。
        for dog in [Dog::Husky, Dog::Doberman] {
            let mut j = job(dog, "row");
            j.turns.push(turn());
            assert!(j.snapshot()["forkReason"].is_null());
            event(&mut j, "error", json!({"message": "続けられません", "fork_reason": "other_client"}));
            assert_eq!(j.snapshot()["forkReason"], "other_client");
            assert_eq!(j.turns[0].status, "not_sent"); // 待っていた依頼は送られていない（下書きに戻る）
            settle_closed(&mut j);
            assert_eq!(j.turns[0].status, "not_sent");
            assert_eq!(j.snapshot()["error"], "続けられません");
            event(&mut j, "error", json!({"message": "別の失敗"}));
            assert!(j.snapshot()["forkReason"].is_null());
        }
    }
    #[test]
    fn one_decision_reuses_waits_or_spawns_and_refuses_only_while_running() {
        // 両方の検索経路が同じ判断を通る。Issue #435: 接続先が違っても断らずに子を起動し、
        // 分岐の判定を子（Issue #383）に任せる。
        let mut same = job(Dog::Husky, "row");
        assert!(matches!(reuse(&mut same, "claude"), Ok(Reuse::Snapshot(_))));
        assert_eq!(same.connection, "ready");
        same.connection = "closing".into();
        assert!(matches!(reuse(&mut same, "claude"), Ok(Reuse::Wait)));
        same.connection = "closed".into();
        assert!(matches!(reuse(&mut same, "claude"), Ok(Reuse::Spawn)));

        let mut closed = job(Dog::Husky, "row");
        closed.connection = "closed".into();
        assert!(matches!(reuse(&mut closed, "codex"), Ok(Reuse::Spawn)));

        for dog in [Dog::Husky, Dog::Doberman] {
            let mut idle = job(dog, "row");
            assert!(matches!(reuse(&mut idle, "codex"), Ok(Reuse::Wait)));
            assert_eq!(idle.connection, "closing");
            assert!(idle.closing_at.is_some());
            assert!(matches!(reuse(&mut idle, "codex"), Ok(Reuse::Wait))); // 閉じ終わりを待つ
        }

        let mut running = job(Dog::Husky, "row");
        running.turns.push(turn());
        let refused = reuse(&mut running, "codex").unwrap_err();
        assert_eq!(
            refused,
            "この会話は実行中です。終わってから送ってください。"
        );
        assert_eq!(running.connection, "ready");
        assert!(running.closing_at.is_none());
    }
    #[test]
    fn retry_shows_until_the_next_response_or_turn_end() {
        let mut j = job(Dog::Husky, "row");
        j.turns.push(turn());
        let retrying = json!({"attempt":2, "max_attempts":10, "cause":"no_response"});
        event(&mut j, "turn_retrying", retrying.clone());
        assert_eq!(
            j.snapshot()["turn"]["retry"],
            json!({"attempt":2, "maxAttempts":10, "cause":"no_response"})
        );
        event(&mut j, "response_text_delta", json!({"text":"戻った"}));
        assert!(j.snapshot()["turn"]["retry"].is_null());
        event(&mut j, "turn_retrying", retrying.clone());
        event(&mut j, "tool_activity", json!({"tool":"Read"}));
        assert!(j.snapshot()["turn"]["retry"].is_null());
        for end in ["turn_completed", "turn_failed"] {
            let mut j = job(Dog::Husky, "row");
            j.turns.push(turn());
            event(&mut j, "turn_retrying", retrying.clone());
            event(&mut j, end, json!({"outcome":"completed"}));
            assert!(j.snapshot()["turn"]["retry"].is_null(), "{end}");
        }
        let mut doberman = job(Dog::Doberman, "row");
        doberman.turns.push(turn());
        event(&mut doberman, "turn_retrying", retrying);
        assert!(doberman.snapshot()["turns"][0].get("retry").is_none());
    }
    #[test]
    fn context_usage_stays_across_turns_and_unknown_drops_the_old_value() {
        let mut j = job(Dog::Husky, "row");
        assert!(j.snapshot()["contextUsage"].is_null());
        j.turns.push(turn());
        event(&mut j, "context_usage", json!({"available":true, "percentage":42.3}));
        assert_eq!(j.snapshot()["contextUsage"], json!({"percentage":42.3}));
        event(&mut j, "turn_completed", json!({"outcome":"completed"}));
        j.turns.push(turn());
        event(&mut j, "prompt_sent", json!({}));
        assert_eq!(j.snapshot()["contextUsage"], json!({"percentage":42.3}));
        event(&mut j, "context_usage", json!({"available":false, "cause":"TimeoutError"}));
        assert_eq!(j.snapshot()["contextUsage"], json!({"percentage":null}));
        let mut doberman = job(Dog::Doberman, "row");
        doberman.turns.push(turn());
        event(&mut doberman, "context_usage", json!({"available":true, "percentage":10.0}));
        assert_eq!(doberman.snapshot()["contextUsage"], json!({"percentage":10.0}));
    }
    #[test]
    fn response_deltas_are_counted_and_logged_once_at_done() {
        let tk = format!("tk1-{}", "b".repeat(32));
        let mut j = job(Dog::Husky, "row");
        j.turns.push(turn());
        for _ in 0..50 {
            event(&mut j, "response_text_delta", json!({"text":"x"}));
        }
        assert_eq!(j.unlogged_deltas, 50);
        assert_eq!(j.turns[0].text, "x".repeat(50));
        assert_eq!(event_log_line(&mut j, "response_text_delta", &tk), None);
        let done = event_log_line(&mut j, "response_text_done", &tk).unwrap();
        assert_eq!(
            done,
            format!("conversation event dog=husky job_id=row event=response_text_done turn_key={tk} deltas=50")
        );
        assert_eq!(j.unlogged_deltas, 0);
        let empty = event_log_line(&mut j, "response_text_done", &tk).unwrap();
        assert!(empty.ends_with(" deltas=0"), "{empty}");
        // A fragment for a stale turn is warned about, not counted into the next block.
        apply_stdout(
            &mut j,
            br#"{"event":"response_text_delta","payload":{"turn_key":"foreign","text":"bad"}}"#,
        );
        assert_eq!(j.unlogged_deltas, 0);
    }
    #[test]
    fn other_events_keep_one_line_each() {
        let mut j = job(Dog::Doberman, "row");
        for name in [
            "turn_started",
            "tool_activity",
            "response_finished",
            "turn_completed",
            "ready",
        ] {
            assert_eq!(
                event_log_line(&mut j, name, "tk"),
                Some(format!(
                    "conversation event dog=doberman job_id=row event={name} turn_key=tk"
                ))
            );
        }
    }
    #[test]
    fn deltas_without_done_are_logged_once_at_turn_end() {
        for end in ["turn_completed", "turn_failed"] {
            let mut j = job(Dog::Husky, "row");
            j.turns.push(turn());
            for _ in 0..5 {
                event(&mut j, "response_text_delta", json!({"text":"x"}));
            }
            let line = event_log_line(&mut j, end, "tk").unwrap();
            assert!(
                line.ends_with(&format!("event={end} turn_key=tk deltas=5")),
                "{line}"
            );
            assert!(!event_log_line(&mut j, end, "tk")
                .unwrap()
                .contains("deltas="));
        }
        let mut j = job(Dog::Husky, "row");
        j.turns.push(turn());
        event(&mut j, "response_text_delta", json!({"text":"x"}));
        assert!(event_log_line(&mut j, "response_finished", "tk")
            .unwrap()
            .ends_with(" deltas=1"));
        assert!(!event_log_line(&mut j, "turn_completed", "tk")
            .unwrap()
            .contains("deltas="));
        // The process is gone before any turn-end event: the close logs and clears the count.
        event(&mut j, "response_text_delta", json!({"text":"y"}));
        assert_eq!(j.unlogged_deltas, 1);
        settle_closed(&mut j);
        assert_eq!(j.unlogged_deltas, 0);
    }
    #[test]
    fn ready_after_close_does_not_reopen() {
        let mut j = job(Dog::Husky, "row");
        request_close(&mut j, "user");
        event(&mut j, "ready", json!({}));
        assert_eq!(j.connection, "closing");
    }
}
