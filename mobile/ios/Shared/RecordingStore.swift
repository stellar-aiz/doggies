import Foundation

/// 本体アプリと Broadcast Upload Extension が共有する録音の置き場（#2359）。
///
/// 1 回の配信が `Recordings/{YYYYMMDD-HHMMSS}/` の 1 ディレクトリになる。名前は録音開始時刻で、
/// PC 側の `.doggies/sessions/{ts}/` と同じ規約。中身は音源ごとの wav と `broadcast.log`、
/// 文字起こし後の `transcript.txt`。
enum RecordingStore {
    static let appGroupID = "group.com.stellar-aiz.doggies.ios"
    static let logFileName = "broadcast.log"
    static let transcriptFileName = "transcript.txt"

    /// App Group の共有領域。entitlement が無い（署名なしの Simulator ビルド等）と nil。
    static var recordingsDirectory: URL? {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: appGroupID)?
            .appending(path: "Recordings", directoryHint: .isDirectory)
    }

    static func makeSessionDirectory(startedAt date: Date = .now) throws -> URL {
        guard let root = recordingsDirectory else { throw RecordingStoreError.appGroupUnavailable }
        let dir = root.appending(path: sessionName(for: date), directoryHint: .isDirectory)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir
    }

    /// 新しい順。
    static func sessions() -> [URL] {
        guard let root = recordingsDirectory,
              let entries = try? FileManager.default.contentsOfDirectory(
                at: root, includingPropertiesForKeys: [.isDirectoryKey], options: [.skipsHiddenFiles])
        else { return [] }
        return entries
            .filter { (try? $0.resourceValues(forKeys: [.isDirectoryKey]).isDirectory) == true }
            .sorted { $0.lastPathComponent > $1.lastPathComponent }
    }

    static func sessionName(for date: Date) -> String {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyyMMdd-HHmmss"
        return formatter.string(from: date)
    }
}

enum RecordingStoreError: LocalizedError {
    case appGroupUnavailable

    var errorDescription: String? {
        "App Group（\(RecordingStore.appGroupID)）の共有領域を開けない。署名と App Group の設定を確認する"
    }
}

/// 音源。値は `shepherd listen` の transcript と同じ札（`[onsite]` / `[remote]`）。
enum AudioSource: String, CaseIterable, Sendable {
    /// 端末から出ていく音（Teams 等の相手の声）。ReplayKit の `audioApp`
    case remote
    /// マイクの音（自分と対面の相手の声）。ReplayKit の `audioMic`
    case onsite

    var fileName: String { "\(rawValue).wav" }
    var label: String { "[\(rawValue)]" }
}

/// セッションディレクトリの `broadcast.log` へ 1 行ずつ追記する。
///
/// 拡張はメモリ上限で OS に落とされうるので、何が起きたかは画面ではなくファイルに残す
/// （落ちた時刻・直前のメモリ・音声フォーマットの変化を後から読めるようにする）。
struct SessionLog: Sendable {
    let url: URL

    init(sessionDirectory: URL) {
        url = sessionDirectory.appending(path: RecordingStore.logFileName)
    }

    func write(_ message: String) {
        let line = "\(Date.now.ISO8601Format(.iso8601.time(includingFractionalSeconds: true))) \(message)\n"
        guard let data = line.data(using: .utf8) else { return }
        if let handle = try? FileHandle(forWritingTo: url) {
            defer { try? handle.close() }
            _ = try? handle.seekToEnd()
            try? handle.write(contentsOf: data)
        } else {
            try? data.write(to: url)
        }
    }
}
