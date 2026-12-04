import CoreMedia
import Darwin
import ReplayKit
import os

/// 画面配信（ReplayKit の Broadcast Upload Extension）から音声だけを受けて保存する（#2359）。
///
/// 端末から出る音（`audioApp`）を `remote.wav`、マイクの音（`audioMic`）を `onsite.wav` に
/// 分けて書く。映像は捨てる。文字起こしは本体アプリが録音後に行う（拡張はメモリが小さい）。
final class SampleHandler: RPBroadcastSampleHandler {
    /// 何秒おきに経過とメモリを broadcast.log に残すか
    private static let heartbeatInterval = 60

    private let lock = NSLock()
    private var log: SessionLog?
    private var writers: [AudioSource: AudioStreamWriter] = [:]
    private var origin: CMTime?
    /// 音声の到着とは独立に回す。音が来なくなった（拡張が止まりかけた）ときこそ記録を残したい
    private var heartbeat: DispatchSourceTimer?

    override func broadcastStarted(withSetupInfo setupInfo: [String: NSObject]?) {
        do {
            let dir = try RecordingStore.makeSessionDirectory()
            let log = SessionLog(sessionDirectory: dir)
            log.write("配信開始 dir=\(dir.lastPathComponent) \(Self.memory())")
            var writers: [AudioSource: AudioStreamWriter] = [:]
            for source in AudioSource.allCases {
                writers[source] = try AudioStreamWriter(source: source, sessionDirectory: dir, log: log)
            }
            lock.withLock {
                self.log = log
                self.writers = writers
            }
            startHeartbeat()
        } catch {
            finishBroadcastWithError(error)
        }
    }

    override func processSampleBuffer(_ sampleBuffer: CMSampleBuffer, with sampleBufferType: RPSampleBufferType) {
        let source: AudioSource
        switch sampleBufferType {
        case .audioApp: source = .remote
        case .audioMic: source = .onsite
        case .video: return
        @unknown default: return
        }
        lock.withLock {
            guard let writer = writers[source] else { return }
            let origin = self.origin ?? sampleBuffer.presentationTimeStamp
            self.origin = origin
            writer.append(sampleBuffer, origin: origin)
        }
    }

    override func broadcastPaused() {
        lock.withLock { log?.write("一時停止") }
    }

    override func broadcastResumed() {
        lock.withLock { log?.write("再開") }
    }

    override func broadcastFinished() {
        heartbeat?.cancel()
        lock.withLock {
            log?.write("配信終了 \(summary()) \(Self.memory())")
            writers = [:]  // AVAudioFile を解放して wav を閉じる
        }
    }

    private func startHeartbeat() {
        let timer = DispatchSource.makeTimerSource(queue: .global(qos: .utility))
        timer.schedule(deadline: .now() + .seconds(Self.heartbeatInterval), repeating: .seconds(Self.heartbeatInterval))
        timer.setEventHandler { [weak self] in
            guard let self else { return }
            lock.withLock { self.log?.write("経過 \(self.summary()) \(Self.memory())") }
        }
        heartbeat = timer
        timer.resume()
    }

    /// lock の内側で呼ぶ。
    private func summary() -> String {
        AudioSource.allCases
            .map { source in "\(source.rawValue)=\(String(format: "%.1f", writers[source]?.writtenSeconds ?? 0))s" }
            .joined(separator: " ")
    }

    /// 使用量（Xcode の Memory gauge と同じ phys_footprint）と、OS に落とされるまでの残り。
    private static func memory() -> String {
        let headroom = String(format: "%.1f", Double(os_proc_available_memory()) / 1_048_576)
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let result = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        let footprint = result == KERN_SUCCESS ? String(format: "%.1f", Double(info.phys_footprint) / 1_048_576) : "?"
        return "memory=\(footprint)MB headroom=\(headroom)MB"
    }
}
