// AI エージェントパネルの停止ボタン（#1005）から呼ばれる、doggies プロセスツリーの
// 強制終了 primitive。dog 非依存の共有 primitive として renderer の spawnDoggies から
// invoke され、実バックエンドを叩く全ての犬（今は husky order のみ）が使い回す。
//
// なぜ「ツリー」なのか: デスクトップアプリが直接握るのは真下の子（dev は `uv run
// doggies`、配布ビルドは doggies sidecar）だけで、その先 doggies が spawn する
// `claude` CLI 孫プロセスの手綱は持たない。子だけを kill すると claude が孤児化して
// トークンを消費し続ける（#1005 落とし穴②）。tauri-plugin-shell の `Child.kill()` は
// 単一 pid にしか SIGKILL を送らずプロセスグループ kill も持たないため、ここで pid を
// 根とするプロセスツリー全体を落とす。
//
// 先に子孫の名簿（snapshot）を取ってから kill する順序が重要: 根を先に殺すと孫が
// 別の親（launchd 等）へ reparent されて取り逃すが、snapshot 済みの pid を直接
// 撃てば取りこぼさない。

/// `pid` に SIGTERM を送り、graceful shutdown を要求する（#1045）。
///
/// shepherd listen/join は SIGTERM handler を持ち、**会議セッション中に**受信すれば
/// セッションを畳んで post-meeting（議事録生成）まで走ってから自然終了する。
/// SIGKILL と違い子孫の snapshot は不要: 根の doggies プロセス自身が teardown で
/// systap / worker 等の子を畳む。
///
/// ただし **これは会議セッション中に限った前提**である（#1728）。停止要求のあと listen は
/// 議事録生成まで走るが、その区間に SIGTERM が着弾すると議事録の Slack 投稿と `summary.json` の
/// 確定が失われる。よって会議の「終了」は host 停止センチネル（`doggies shepherd stop`）だけを
/// graceful 経路とし、**時間経過を根拠にこれや `kill_process_tree` へエスカレーションしない**
/// （renderer 側 lib/shepherd.ts が正）。本コマンドが listen 経路で使われるのは、まだセッションが
/// 確定せずセンチネルを書けない起動直後に限る。
#[tauri::command]
pub fn terminate_process(pid: u32) -> Result<(), String> {
    #[cfg(unix)]
    {
        // ESRCH（既に終了）は成功扱い（冪等）。EPERM 等は文字列で返す。
        let rc = unsafe { libc::kill(pid as libc::pid_t, libc::SIGTERM) };
        if rc == 0 || std::io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH) {
            Ok(())
        } else {
            Err(std::io::Error::last_os_error().to_string())
        }
    }
    #[cfg(windows)]
    {
        // Windows に SIGTERM 相当は無い。taskkill（/F なし）で WM_CLOSE 相当の
        // graceful 終了を要求する（コンソールプロセスには効かないことがあるが、
        // その場合はユーザーの「強制終了」＝ kill_process_tree が出口になる）。
        std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string()])
            .output()
            .map_err(|e| e.to_string())?;
        Ok(())
    }
    #[cfg(not(any(unix, windows)))]
    {
        let _ = pid;
        Err("terminate_process is not supported on this platform".to_string())
    }
}

/// `pid` を根とするプロセスツリー（自身 + 全子孫）を強制終了する。
///
/// 既に終了している pid や、kill 途中で消えた pid は無視する（冪等・best-effort）。
/// 停止ボタンは「押した瞬間に全部落とす」ハード kill なので、個別 pid の失敗で
/// 全体を中断しない。
#[tauri::command]
pub fn kill_process_tree(pid: u32) -> Result<(), String> {
    #[cfg(unix)]
    {
        let targets = collect_tree_unix(pid)?;
        // 子孫を先に、根を最後に落とす（根が消えても取りこぼさないよう snapshot 済み）。
        for &target in &targets {
            // SIGKILL。ESRCH（既に終了）等は握りつぶす。
            unsafe {
                libc::kill(target as libc::pid_t, libc::SIGKILL);
            }
        }
        Ok(())
    }
    #[cfg(windows)]
    {
        // taskkill /T が子プロセスツリーごと、/F で強制終了する。
        std::process::Command::new("taskkill")
            .args(["/F", "/T", "/PID", &pid.to_string()])
            .output()
            .map_err(|e| e.to_string())?;
        Ok(())
    }
    #[cfg(not(any(unix, windows)))]
    {
        let _ = pid;
        Err("kill_process_tree is not supported on this platform".to_string())
    }
}

/// 新しいプロセスグループで起動した子（pgid == pid）をグループごと SIGKILL し、結果を名前で返す
/// （#2673）。ps の snapshot と違い、kill の直前に生まれた子孫も取りこぼさない。ターミナル版
/// Husky の `kill_tree` と同じ方式で、Windows は `taskkill /F /T` のまま。
pub(crate) fn kill_process_group(pid: u32) -> String {
    #[cfg(unix)]
    {
        if unsafe { libc::killpg(pid as libc::pid_t, libc::SIGKILL) } == 0 {
            return "sent".into();
        }
        let error = std::io::Error::last_os_error();
        if error.raw_os_error() == Some(libc::ESRCH) {
            "already_gone".into()
        } else {
            format!("failed:{error}")
        }
    }
    #[cfg(not(unix))]
    {
        match kill_process_tree(pid) {
            Ok(()) => "sent".into(),
            Err(error) => format!("failed:{error}"),
        }
    }
}

/// `ps` の (pid, ppid) 一覧から `root` を根とする子孫を BFS で集め、子孫→根の順に
/// 並べて返す。
#[cfg(unix)]
fn collect_tree_unix(root: u32) -> Result<Vec<u32>, String> {
    // `ps -Ao pid=,ppid=` は全プロセスの pid と親 pid だけを、ヘッダ無しで出す。
    let output = std::process::Command::new("ps")
        .args(["-Ao", "pid=,ppid="])
        .output()
        .map_err(|e| e.to_string())?;
    let table = String::from_utf8_lossy(&output.stdout);

    // ppid -> [child pid...] の隣接リストを作る。
    let mut children: std::collections::HashMap<u32, Vec<u32>> = std::collections::HashMap::new();
    for line in table.lines() {
        let mut it = line.split_whitespace();
        if let (Some(pid), Some(ppid)) = (it.next(), it.next()) {
            if let (Ok(pid), Ok(ppid)) = (pid.parse::<u32>(), ppid.parse::<u32>()) {
                children.entry(ppid).or_default().push(pid);
            }
        }
    }

    // root から子孫を幅優先で集める。self-parent 等の循環に備え visited で防御する。
    let mut descendants: Vec<u32> = Vec::new();
    let mut queue: std::collections::VecDeque<u32> = std::collections::VecDeque::new();
    let mut visited: std::collections::HashSet<u32> = std::collections::HashSet::new();
    queue.push_back(root);
    visited.insert(root);
    while let Some(current) = queue.pop_front() {
        if let Some(kids) = children.get(&current) {
            for &kid in kids {
                if visited.insert(kid) {
                    descendants.push(kid);
                    queue.push_back(kid);
                }
            }
        }
    }

    // 子孫を先に、根を最後に。
    descendants.push(root);
    Ok(descendants)
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::io::Read;
    use std::process::{ChildStdout, Command, Stdio};
    use std::thread::sleep;
    use std::time::Duration;

    // pid が生存しているか（kill(pid, 0) が成功するか）。ゾンビ（reap 前の defunct）は
    // まだ「存在」扱いで success を返す点に注意。テストでは直接の子を wait() で reap し、
    // 孫は親 sh の死で launchd に reparent されて自動 reap される。
    fn alive(pid: u32) -> bool {
        unsafe { libc::kill(pid as libc::pid_t, 0) == 0 }
    }

    // 対象が消えるまで少し待つ（SIGKILL → OS の回収は非同期なため）。
    fn wait_dead(pid: u32) -> bool {
        for _ in 0..100 {
            if !alive(pid) {
                return true;
            }
            sleep(Duration::from_millis(20));
        }
        !alive(pid)
    }

    // `echo $!` が出力する孫プロセスの pid を 1 行読む。この読み取り自体が
    // 「孫の spawn 完了」の同期点になる（snapshot 前に孫が存在することを保証）。
    fn read_pid_line(out: &mut ChildStdout) -> u32 {
        let mut buf = String::new();
        let mut byte = [0u8; 1];
        while !buf.contains('\n') {
            if out.read(&mut byte).unwrap_or(0) == 0 {
                break;
            }
            buf.push(byte[0] as char);
        }
        buf.trim().parse().expect("grandchild pid")
    }

    // sh（子）→ sleep（孫）の 2 段ツリーを作る。単一コマンドの `sh -c 'sleep …'` は
    // sh が exec で自身を置き換え孫が生まれないため、`&`+`wait` の複数文で sh を
    // 親として残す。`echo $!` は孫の pid を返す。
    fn spawn_two_level_tree() -> (std::process::Child, u32, u32) {
        let mut child = Command::new("sh")
            .args(["-c", "sleep 300 & echo $!; wait"])
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let sh_pid = child.id();
        let grandchild_pid = read_pid_line(child.stdout.as_mut().unwrap());
        (child, sh_pid, grandchild_pid)
    }

    #[test]
    fn collect_tree_includes_root_and_grandchild() {
        let (mut child, sh_pid, grandchild_pid) = spawn_two_level_tree();

        let tree = collect_tree_unix(sh_pid).unwrap();
        assert!(
            tree.contains(&sh_pid),
            "tree must contain root sh: {tree:?}"
        );
        assert!(
            tree.contains(&grandchild_pid),
            "tree must contain grandchild sleep {grandchild_pid}: {tree:?}"
        );

        kill_process_tree(sh_pid).unwrap();
        let _ = child.wait();
    }

    #[test]
    fn terminate_process_sends_sigterm_and_is_idempotent() {
        // #1045: 会議の「終了」ボタンは SIGTERM で graceful 停止を要求する。
        let mut child = Command::new("sleep").arg("300").spawn().unwrap();
        let pid = child.id();
        assert!(alive(pid), "sleep should be alive before terminate");

        terminate_process(pid).unwrap();
        let _ = child.wait();
        assert!(wait_dead(pid), "sleep must exit on SIGTERM");

        // 既に終了した pid（ESRCH）でも Ok を返す（冪等）。
        terminate_process(pid).unwrap();
    }

    #[test]
    fn kill_process_group_reaps_the_whole_group() {
        // #2673: 新しいグループで起動した子は、孫ごとグループ単位で落ちる。
        use std::os::unix::process::CommandExt;
        let mut child = Command::new("sh")
            .args(["-c", "sleep 300 & echo $!; wait"])
            .stdout(Stdio::piped())
            .process_group(0)
            .spawn()
            .unwrap();
        let sh_pid = child.id();
        let grandchild_pid = read_pid_line(child.stdout.as_mut().unwrap());

        assert_eq!(kill_process_group(sh_pid), "sent");
        let _ = child.wait();
        assert!(
            wait_dead(grandchild_pid),
            "grandchild must die with its group"
        );
        assert_eq!(kill_process_group(sh_pid), "already_gone");
    }

    #[test]
    fn kill_process_tree_reaps_grandchild() {
        // #1005 の核心: 子だけでなく孫まで確実に落として孤児化させないこと。
        let (mut child, sh_pid, grandchild_pid) = spawn_two_level_tree();
        assert!(
            alive(grandchild_pid),
            "grandchild sleep should be alive before kill"
        );

        kill_process_tree(sh_pid).unwrap();
        // 直接の子 sh を reap する（本番では plugin-shell の SharedChild が担う役割）。
        let _ = child.wait();

        // 孫が確実に消えている = 孤児化しない、が本 Issue の主張。
        assert!(
            wait_dead(grandchild_pid),
            "grandchild sleep must be reaped (no orphan)"
        );
    }
}
