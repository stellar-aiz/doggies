import AVFoundation
import CoreMedia

/// ReplayKit から届く 1 音源分の音声を、16kHz モノラル 16-bit の wav に書き出す（#2359）。
///
/// - 出力形式は PC の `shepherd ingest` / whisper がそのまま読む形（#1557）。比較のために PC へ
///   持って行けるようにする
/// - 届く音声の形式は途中で変わりうる（イヤホンの抜き差し等）ので、形式が変わるたびに
///   変換器だけを作り直し、出力ファイルは 1 本のまま書き続ける
/// - 音が届かない区間（無音で配信が止まる等）は無音で埋め、ファイル上の時刻を配信開始からの
///   経過時刻に揃える。2 音源の文字起こしを時刻で並べるための前提
/// - 1〜2 時間呼ばれ続けるので、バッファと形式は使い回し、形式が変わったときだけ作り直す
final class AudioStreamWriter {
    private static var outputSettings: [String: Any] {
        [
            AVFormatIDKey: kAudioFormatLinearPCM,
            AVSampleRateKey: 16_000,
            AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 16,
            AVLinearPCMIsFloatKey: false,
            AVLinearPCMIsBigEndianKey: false,
        ]
    }
    /// これより長く音が途切れたら無音で埋める
    private static let gapTolerance = 0.1

    let source: AudioSource
    private let file: AVAudioFile
    private let log: SessionLog
    private var writtenFrames: AVAudioFramePosition = 0

    private var inputDescription: CMFormatDescription?
    private var converter: AVAudioConverter?
    private var inputBuffer: AVAudioPCMBuffer?
    private var outputBuffer: AVAudioPCMBuffer?
    private lazy var silence: AVAudioPCMBuffer? = makeSilence()
    /// 同じ失敗をコールバックのたびに書かない（1 秒に数十回呼ばれる）
    private var reportedFailures: Set<String> = []

    var writtenSeconds: Double { Double(writtenFrames) / file.processingFormat.sampleRate }

    init(source: AudioSource, sessionDirectory: URL, log: SessionLog) throws {
        self.source = source
        self.log = log
        file = try AVAudioFile(
            forWriting: sessionDirectory.appending(path: source.fileName),
            settings: Self.outputSettings,
            commonFormat: .pcmFormatFloat32,
            interleaved: false)
    }

    /// `origin` は配信開始時刻（最初に届いたサンプルの時刻。2 音源で共通）。
    func append(_ sampleBuffer: CMSampleBuffer, origin: CMTime) {
        guard let description = sampleBuffer.formatDescription else { return }
        if description != inputDescription {
            prepare(for: description)
        }
        let frameCount = AVAudioFrameCount(sampleBuffer.numSamples)
        guard frameCount > 0, let converter, let input = inputBuffer(capacity: frameCount, format: converter.inputFormat)
        else { return }
        input.frameLength = frameCount
        let status = CMSampleBufferCopyPCMDataIntoAudioBufferList(
            sampleBuffer, at: 0, frameCount: Int32(frameCount), into: input.mutableAudioBufferList)
        guard status == noErr else {
            fail("PCM の取り出しに失敗 status=\(status)")
            return
        }

        let gap = (sampleBuffer.presentationTimeStamp - origin).seconds - writtenSeconds
        if gap > Self.gapTolerance {
            writeSilence(seconds: gap)
        }
        convert(input, with: converter)
    }

    private func prepare(for description: CMFormatDescription) {
        inputDescription = description
        let format = AVAudioFormat(cmAudioFormatDescription: description)
        note("入力形式 \(format)")
        converter = AVAudioConverter(from: format, to: file.processingFormat)
        inputBuffer = nil
        outputBuffer = nil
        if converter == nil {
            fail("変換器を作れない \(format)")
        }
    }

    private func convert(_ input: AVAudioPCMBuffer, with converter: AVAudioConverter) {
        let capacity = AVAudioFrameCount(
            (Double(input.frameLength) * file.processingFormat.sampleRate / input.format.sampleRate).rounded(.up)) + 1
        guard let output = outputBuffer(capacity: capacity) else { return }

        var consumed = false
        var error: NSError?
        converter.convert(to: output, error: &error) { _, inputStatus in
            if consumed {
                inputStatus.pointee = .noDataNow
                return nil
            }
            consumed = true
            inputStatus.pointee = .haveData
            return input
        }
        if let error {
            fail("変換に失敗 \(error)")
            return
        }
        writeToFile(output)
    }

    private func writeSilence(seconds: Double) {
        guard let silence else { return }
        var remaining = AVAudioFrameCount(seconds * file.processingFormat.sampleRate)
        while remaining > 0 {
            silence.frameLength = min(remaining, silence.frameCapacity)
            writeToFile(silence)
            remaining -= silence.frameLength
        }
    }

    private func writeToFile(_ buffer: AVAudioPCMBuffer) {
        guard buffer.frameLength > 0 else { return }
        do {
            try file.write(from: buffer)
            writtenFrames += AVAudioFramePosition(buffer.frameLength)
        } catch {
            fail("書き込みに失敗 \(error)")
        }
    }

    // MARK: - 使い回すバッファ

    private func inputBuffer(capacity: AVAudioFrameCount, format: AVAudioFormat) -> AVAudioPCMBuffer? {
        if let inputBuffer, inputBuffer.frameCapacity >= capacity { return inputBuffer }
        inputBuffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: capacity)
        return inputBuffer
    }

    private func outputBuffer(capacity: AVAudioFrameCount) -> AVAudioPCMBuffer? {
        if let outputBuffer, outputBuffer.frameCapacity >= capacity { return outputBuffer }
        outputBuffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: capacity)
        return outputBuffer
    }

    /// 1 秒分の無音。長い空白は 1 秒ずつ書く（空白の長さでメモリを食わない）
    private func makeSilence() -> AVAudioPCMBuffer? {
        let format = file.processingFormat
        let frames = AVAudioFrameCount(format.sampleRate)
        guard let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: frames) else { return nil }
        buffer.frameLength = frames
        buffer.floatChannelData?[0].update(repeating: 0, count: Int(frames))
        return buffer
    }

    // MARK: - ログ

    private func note(_ message: String) {
        log.write("\(source.rawValue): \(message)")
    }

    private func fail(_ message: String) {
        guard reportedFailures.insert(message).inserted else { return }
        note("\(message)（以降、同じ失敗は記録しない）")
    }
}
