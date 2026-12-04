"""codex-cli 由来の Seatbelt base policy（**vendored 逐語。手で編集しない**）。#1544。

macOS の ``(deny default)`` は、``file-read*`` だけでなく ``process-exec`` / ``sysctl-read`` /
``mach-lookup`` / ``pseudo-tty`` まで一括で閉じる。素朴に書くと modern binary が dyld init 中に
abort する（#940 / #1518 の UAT が macOS 26.5.1 で再現）。成立させるには「何を開ければ現代の
プロセスが起動できるか」という長い allow-set が要り、それは Apple 非公開で point release ごとに
動く。**この allow-set を自前で逆算しないための vendored 資産**が本モジュールである。

## 取込元（2026-08-04 取得）

- ``BASE_POLICY`` … https://raw.githubusercontent.com/openai/codex/refs/heads/main/codex-rs/sandboxing/src/seatbelt_base_policy.sbpl
- ``PLATFORM_DEFAULTS`` … https://raw.githubusercontent.com/openai/codex/refs/heads/main/codex-rs/sandboxing/src/restricted_read_only_platform_defaults.sbpl

いずれも Chrome の sandbox policy が原型（原本の冒頭コメント参照）。

## upstream 逐語 / doggies 追加の境界

**このモジュールは upstream の逐語だけを持つ。** doggies 固有の allow（readable / writable root、
network、資格情報 dir の backstop deny）は 1 行も入れず、すべて ``seatbelt.build_profile`` が組む。
将来 upstream を取り込み直す人は、**このファイルを丸ごと差し替えれば済む**（自分たちの追加が
紛れ込んでいないことを diff せずに前提にしてよい）。

唯一の例外が「取り込まなかった行」で、これは **削除せず ``; [doggies:除外]`` 接頭辞でコメント化**
してある。行を消してしまうと再取込時の diff が「upstream が消した行」と区別できなくなるため、
その場に理由付きで残す方を選んでいる。**台帳（``EXCLUDED_RULES``）は本文から導出する**ので、除外の
増減は本文 1 箇所を触るだけで済み、台帳との食い違いが起こらない。

## 取り込み直す手順

1. 上記 2 つの URL から原本を取得する
2. ``BASE_POLICY`` は ``(version 1)`` の行だけ落として貼り替える（``build_profile`` が先頭に置くため）
3. ``PLATFORM_DEFAULTS`` は貼り替えたうえで、除外したい行の直前に理由行を、行自身に
   ``; [doggies:除外] `` 接頭辞を付ける（2 行 1 組。``_excluded_rules`` がこの形を読む）
4. ``uv run pytest tests/services/confinement/`` を通す。少なくとも
   ``test_profile_does_not_import_the_upstream_tmp_scratch_rules`` が台帳と生成 profile の整合を見る

取込スクリプトと再現性を検査する CI ジョブは**作っていない**。対象が単一ファイルで、丸ごと貼り替えが正しい
操作である以上、スクリプトと CI ジョブを足す価値が費用に見合わないと判断した（YAGNI）。
代償として **upstream の更新は自動検知されない**（この判断を見直すなら、まずここを読むこと）。

## 借りたもの / 借りなかったもの

借りたのは **base policy の「形」（``(deny default)`` + 最小 allow-set）だけ**である。codex の
readable root の既定値（全ディスク read 可）は借りない — codex は「自分のマシンで自分のコードを
触る単独開発者」を前提に read 制限を意図的に捨てているが、doggies のユーザーは 1 台に複数
クライアントの機密を置くコンサルタントで、**read 隔離こそが製品価値**である（Issue #1544 意思決定 #2）。
"""

from __future__ import annotations


#: ``session_tmp`` 以外の tmp。upstream が scratch space として read/write 可にしている root で、
#: 「取り込んでいない」ことを検査するテスト（Issue #1544 AC-7）が分母にする。除外ルールの台帳
#: （``EXCLUDED_RULES``）とは別物: あちらは「upstream のこの行を殺した」、こちらは「この root への
#: write は**どんな綴りでも**現れてはならない」で、後者は我々が別の書き方で足し直す事故も捕まえる。
EXCLUDED_SCRATCH_ROOTS: tuple[str, ...] = ("/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp")

_EXCLUSION_MARKER = "; [doggies:除外] "

#: ``seatbelt_base_policy.sbpl`` 逐語（``(version 1)`` だけ外してある。宣言順の都合で
#: ``build_profile`` が先頭に置くため）。``(deny default)`` はこの中にある。
BASE_POLICY = """\
; inspired by Chrome's sandbox policy:
; https://source.chromium.org/chromium/chromium/src/+/main:sandbox/policy/mac/common.sb;l=273-319;drc=7b3962fe2e5fc9e2ee58000dc8fbf3429d84d3bd
; https://source.chromium.org/chromium/chromium/src/+/main:sandbox/policy/mac/renderer.sb;l=64;drc=7b3962fe2e5fc9e2ee58000dc8fbf3429d84d3bd

; start with closed-by-default
(deny default)

; child processes inherit the policy of their parent
(allow process-exec)
(allow process-fork)
(allow signal (target same-sandbox))

; process-info
(allow process-info* (target same-sandbox))

(allow file-write-data
  (require-all
    (path "/dev/null")
    (vnode-type CHARACTER-DEVICE)))

; sysctls permitted.
(allow sysctl-read
  (sysctl-name "hw.activecpu")
  (sysctl-name "hw.busfrequency_compat")
  (sysctl-name "hw.byteorder")
  (sysctl-name "hw.cacheconfig")
  (sysctl-name "hw.cachelinesize_compat")
  (sysctl-name "hw.cpufamily")
  (sysctl-name "hw.cpufrequency_compat")
  (sysctl-name "hw.cputype")
  (sysctl-name "hw.l1dcachesize_compat")
  (sysctl-name "hw.l1icachesize_compat")
  (sysctl-name "hw.l2cachesize_compat")
  (sysctl-name "hw.l3cachesize_compat")
  (sysctl-name "hw.logicalcpu_max")
  (sysctl-name "hw.machine")
  (sysctl-name "hw.model")
  (sysctl-name "hw.memsize")
  (sysctl-name "hw.ncpu")
  (sysctl-name "hw.nperflevels")
  ; Chrome locks these CPU feature detection down a bit more tightly,
  ; but mostly for fingerprinting concerns which isn't an issue for codex.
  (sysctl-name-prefix "hw.optional.arm.")
  (sysctl-name-prefix "hw.optional.armv8_")
  (sysctl-name "hw.packages")
  (sysctl-name "hw.pagesize_compat")
  (sysctl-name "hw.pagesize")
  (sysctl-name "hw.physicalcpu")
  (sysctl-name "hw.physicalcpu_max")
  (sysctl-name "hw.logicalcpu")
  (sysctl-name "hw.cpufrequency")
  (sysctl-name "hw.tbfrequency_compat")
  (sysctl-name "hw.vectorunit")
  (sysctl-name "machdep.cpu.brand_string")
  (sysctl-name "kern.argmax")
  (sysctl-name "kern.hostname")
  (sysctl-name "kern.maxfilesperproc")
  (sysctl-name "kern.maxproc")
  (sysctl-name "kern.osproductversion")
  (sysctl-name "kern.osrelease")
  (sysctl-name "kern.ostype")
  (sysctl-name "kern.osvariant_status")
  (sysctl-name "kern.osversion")
  (sysctl-name "kern.secure_kernel")
  (sysctl-name "kern.usrstack64")
  (sysctl-name "kern.version")
  (sysctl-name "sysctl.proc_cputype")
  (sysctl-name "vm.loadavg")
  (sysctl-name-prefix "hw.perflevel")
  (sysctl-name-prefix "kern.proc.pgrp.")
  (sysctl-name-prefix "kern.proc.pid.")
  (sysctl-name-prefix "net.routetable.")
)

; Allow Java to read some CPU info. This is misclassified as a "write" because
; userspace passes a memory buffer to the sysctl, but conceptually it is a read.
(allow sysctl-write
  (sysctl-name "kern.grade_cputype"))

; IOKit
(allow iokit-open
  (iokit-registry-entry-class "RootDomainUserClient")
)

; needed to look up user info, see https://crbug.com/792228
(allow mach-lookup
  (global-name "com.apple.system.opendirectoryd.libinfo")
)

; Needed for python multiprocessing on MacOS for the SemLock
(allow ipc-posix-sem)

; Needed for PyTorch/libomp on macOS to register OpenMP runtimes.
(allow ipc-posix-shm-read-data
  ipc-posix-shm-write-create
  ipc-posix-shm-write-unlink
  (ipc-posix-name-regex #"^/__KMP_REGISTERED_LIB_[0-9]+$"))

(allow mach-lookup
  (global-name "com.apple.PowerManagement.control")
)

; allow openpty()
(allow pseudo-tty)
(allow file-read* file-write* file-ioctl (literal "/dev/ptmx"))
(allow file-read* file-write*
  (require-all
    (regex #"^/dev/ttys[0-9]+")
    (extension "com.apple.sandbox.pty")))
; PTYs created before entering seatbelt may lack the extension; allow ioctl
; on those slave ttys so interactive shells detect a TTY and remain functional.
(allow file-ioctl (regex #"^/dev/ttys[0-9]+"))

; allow readonly user preferences
(allow ipc-posix-shm-read* (ipc-posix-name-prefix "apple.cfprefs."))
(allow mach-lookup
  (global-name "com.apple.cfprefsd.daemon")
  (global-name "com.apple.cfprefsd.agent")
  (local-name "com.apple.cfprefsd.agent"))
(allow user-preference-read)
"""

#: ``restricted_read_only_platform_defaults.sbpl`` 逐語（除外行は ``; [doggies:除外]`` でコメント化）。
PLATFORM_DEFAULTS = """\
; macOS platform defaults included when a split filesystem policy requests `:minimal`.

; Read access to standard system paths
(allow file-read* file-test-existence
  (subpath "/Library/Apple")
  (subpath "/Library/Filesystems/NetFSPlugins")
  (subpath "/Library/Preferences/Logging")
  (subpath "/private/var/db/DarwinDirectory/local/recordStore.data")
  (subpath "/private/var/db/timezone")
  (subpath "/usr/lib")
  (subpath "/usr/share")
  (subpath "/Library/Preferences")
  (subpath "/var/db")
  (subpath "/private/var/db"))

; Map system frameworks + dylibs for loader.
(allow file-map-executable
  (subpath "/Library/Apple/System/Library/Frameworks")
  (subpath "/Library/Apple/System/Library/PrivateFrameworks")
  (subpath "/Library/Apple/usr/lib")
  (subpath "/System/Library/Extensions")
  (subpath "/System/Library/Frameworks")
  (subpath "/System/Library/PrivateFrameworks")
  (subpath "/System/Library/SubFrameworks")
  (subpath "/System/iOSSupport/System/Library/Frameworks")
  (subpath "/System/iOSSupport/System/Library/PrivateFrameworks")
  (subpath "/System/iOSSupport/System/Library/SubFrameworks")
  (subpath "/usr/lib"))

; System Framework and AppKit resources
(allow file-read* file-test-existence
  (subpath "/Library/Apple/System/Library/Frameworks")
  (subpath "/Library/Apple/System/Library/PrivateFrameworks")
  (subpath "/Library/Apple/usr/lib")
  (subpath "/System/Library/Frameworks")
  (subpath "/System/Library/PrivateFrameworks")
  (subpath "/System/Library/SubFrameworks")
  (subpath "/System/iOSSupport/System/Library/Frameworks")
  (subpath "/System/iOSSupport/System/Library/PrivateFrameworks")
  (subpath "/System/iOSSupport/System/Library/SubFrameworks")
  (subpath "/usr/lib"))

; Allow guarded vnodes.
(allow system-mac-syscall (mac-policy-name "vnguard"))

; Determine whether a container is expected.
(allow system-mac-syscall
  (require-all
    (mac-policy-name "Sandbox")
    (mac-syscall-number 67)))

; Allow resolution of standard system symlinks.
(allow file-read-metadata file-test-existence
  (literal "/etc")
  (literal "/tmp")
  (literal "/var")
  (literal "/private/etc/localtime"))

; Allow stat'ing of firmlink parent path components.
(allow file-read-metadata file-test-existence
  (path-ancestors "/System/Volumes/Data/private"))

; Allow processes to get their current working directory.
(allow file-read* file-test-existence
  (literal "/"))

; Allow FSIOC_CAS_BSDFLAGS as alternate chflags.
(allow system-fsctl (fsctl-command FSIOC_CAS_BSDFLAGS))

; Allow access to standard special files.
(allow file-read* file-test-existence
  (literal "/dev/autofs_nowait")
  (literal "/dev/random")
  (literal "/dev/urandom")
  (literal "/private/etc/master.passwd")
  (literal "/private/etc/passwd")
  (literal "/private/etc/protocols")
  (literal "/private/etc/services"))

; Allow null/zero read/write.
(allow file-read* file-test-existence file-write-data
  (literal "/dev/null")
  (literal "/dev/zero"))

; Allow read/write access to the file descriptors.
(allow file-read-data file-test-existence file-write-data
  (subpath "/dev/fd"))

; Provide access to debugger helpers.
(allow file-read* file-test-existence file-write-data file-ioctl
  (literal "/dev/dtracehelper"))

; Scratch space so tools can create temp files.
; [doggies:除外] scratch: session_tmp 以外の tmp を write 可にする
; [doggies:除外] (allow file-read* file-test-existence file-write* (subpath "/tmp"))
; [doggies:除外] scratch: 同上
; [doggies:除外] (allow file-read* file-write* (subpath "/private/tmp"))
; [doggies:除外] scratch: 同上
; [doggies:除外] (allow file-read* file-write* (subpath "/var/tmp"))
; [doggies:除外] scratch: 同上
; [doggies:除外] (allow file-read* file-write* (subpath "/private/var/tmp"))

; Allow reading standard config directories.
(allow file-read* (subpath "/etc"))
(allow file-read* (subpath "/private/etc"))

(allow file-read* file-test-existence
  (literal "/System/Library/CoreServices")
  (literal "/System/Library/CoreServices/.SystemVersionPlatform.plist")
  (literal "/System/Library/CoreServices/SystemVersion.plist"))

; Some processes read /var metadata during startup.
(allow file-read-metadata (subpath "/var"))
(allow file-read-metadata (subpath "/private/var"))

; IOKit access for root domain services.
(allow iokit-open
  (iokit-registry-entry-class "RootDomainUserClient"))

; macOS Standard library queries opendirectoryd at startup
(allow mach-lookup (global-name "com.apple.system.opendirectoryd.libinfo"))

; Allow IPC to analytics, logging, trust, and other system agents.
(allow mach-lookup
  (global-name "com.apple.analyticsd")
  (global-name "com.apple.analyticsd.messagetracer")
  (global-name "com.apple.appsleep")
  (global-name "com.apple.bsd.dirhelper")
  (global-name "com.apple.cfprefsd.agent")
  (global-name "com.apple.cfprefsd.daemon")
  (global-name "com.apple.diagnosticd")
  (global-name "com.apple.dt.automationmode.reader")
  (global-name "com.apple.espd")
  (global-name "com.apple.logd")
  (global-name "com.apple.logd.events")
  (global-name "com.apple.runningboard")
  (global-name "com.apple.secinitd")
  (global-name "com.apple.system.DirectoryService.libinfo_v1")
  (global-name "com.apple.system.logger")
  (global-name "com.apple.system.notification_center")
  (global-name "com.apple.system.opendirectoryd.membership")
  (global-name "com.apple.trustd")
  (global-name "com.apple.trustd.agent")
  (global-name "com.apple.xpc.activity.unmanaged")
  (local-name "com.apple.cfprefsd.agent"))

; Allow IPC to the syslog socket for logging.
; [doggies:除外] doggies 側の (allow network*) に包含
; [doggies:除外] (allow network-outbound (literal "/private/var/run/syslog"))

; macOS Notifications
(allow ipc-posix-shm-read*
  (ipc-posix-name "apple.shm.notification_center"))

; Regulatory domain support.
(allow file-read*
  (literal "/private/var/db/eligibilityd/eligibility.plist"))

; Audio and power management services.
; [doggies:除外] 不要（音声捕捉は host broker 側）
; [doggies:除外] (allow mach-lookup (global-name "com.apple.audio.audiohald"))
; [doggies:除外] 不要（同上）
; [doggies:除外] (allow mach-lookup (global-name "com.apple.audio.AudioComponentRegistrar"))
(allow mach-lookup (global-name "com.apple.PowerManagement.control"))

; Allow reading the minimum system runtime so exec works.
(allow file-read-data (subpath "/bin"))
(allow file-read-metadata (subpath "/bin"))
(allow file-read-data (subpath "/sbin"))
(allow file-read-metadata (subpath "/sbin"))
(allow file-read-data (subpath "/usr/bin"))
(allow file-read-metadata (subpath "/usr/bin"))
(allow file-read-data (subpath "/usr/sbin"))
(allow file-read-metadata (subpath "/usr/sbin"))
(allow file-read-data (subpath "/usr/libexec"))
(allow file-read-metadata (subpath "/usr/libexec"))

(allow file-read* (subpath "/Library/Preferences"))
(allow file-read* (subpath "/opt/homebrew/lib"))
(allow file-read* (subpath "/usr/local/lib"))
; [doggies:除外] 不要（凍結配布の runtime root は sys.prefix で名指し済み）
; [doggies:除外] (allow file-read* (subpath "/Applications"))

; Terminal basics and device handles.
(allow file-read* (regex "^/dev/fd/(0|1|2)$"))
(allow file-write* (regex "^/dev/fd/(1|2)$"))
(allow file-read* file-write* (literal "/dev/null"))
(allow file-read* file-write* (literal "/dev/tty"))
(allow file-read-metadata (literal "/dev"))
(allow file-read-metadata (regex "^/dev/.*$"))
(allow file-read-metadata (literal "/dev/stdin"))
(allow file-read-metadata (literal "/dev/stdout"))
(allow file-read-metadata (literal "/dev/stderr"))
(allow file-read-metadata (regex "^/dev/tty[^/]*$"))
(allow file-read-metadata (regex "^/dev/pty[^/]*$"))
(allow file-read* file-write* (regex "^/dev/ttys[0-9]+$"))
(allow file-read* file-write* (literal "/dev/ptmx"))
(allow file-ioctl (regex "^/dev/ttys[0-9]+$"))

; Allow metadata traversal for firmlink parents.
(allow file-read-metadata (literal "/System/Volumes") (vnode-type DIRECTORY))
(allow file-read-metadata (literal "/System/Volumes/Data") (vnode-type DIRECTORY))
(allow file-read-metadata (literal "/System/Volumes/Data/Users") (vnode-type DIRECTORY))

; App sandbox extensions
; [doggies:除外] 不要（app-sandbox extension を発行されないプロセス）
; [doggies:除外] (allow file-read* (extension "com.apple.app-sandbox.read"))
; [doggies:除外] 不要（同上）
; [doggies:除外] (allow file-read* file-write* (extension "com.apple.app-sandbox.read-write"))
"""


def _excluded_rules() -> tuple[tuple[str, str], ...]:
    """取り込まなかった upstream ルールと理由を **本文から導出**する（``(ルール, 理由)`` の組）。

    本文とは別に台帳をリテラルで持つと、除外を増減した人が片方だけ直す。実際にこのモジュールの
    初版がそれをやっており、理由文が本文と台帳で食い違っていた。導出にしておくと、本文に
    ``; [doggies:除外]`` を足しただけで台帳（＝テストの分母）に自動で載る — 「除外したのに検査
    されていないルール」という穴も同時に塞がる。

    形式は 2 行 1 組（理由 → ルール）。ルール行は ``(`` で始まる（SBPL の S 式）ことで理由行と
    見分ける。
    """
    rules: list[tuple[str, str]] = []
    reason = ""
    for line in PLATFORM_DEFAULTS.splitlines():
        if not line.startswith(_EXCLUSION_MARKER):
            continue
        body = line.removeprefix(_EXCLUSION_MARKER)
        if body.startswith("("):
            rules.append((body, reason))
        else:
            reason = body
    return tuple(rules)


#: 取り込まなかった upstream ルールの台帳（本文由来）。テストがこれを分母に「生成 profile へ
#: 活きた形では現れない」ことを検査する（Issue #1544 AC-7）。
EXCLUDED_RULES: tuple[tuple[str, str], ...] = _excluded_rules()
