import AppKit
import Foundation

// MARK: - Argument parsing

enum STTBackend: String {
    case pcm
    case whisper
    case native  // macOS 26+ SpeechAnalyzer
}

enum AudioSource: String {
    case system
    case mic
}

struct Config {
    var modelPath: String = ""
    var language: String = "ja"
    var chunkSeconds: Double = 5
    var threads: Int = 4
    var sttBackend: STTBackend = .whisper
    var source: AudioSource = .system
}

func parseArgs() -> Config? {
    var config = Config()
    let args = CommandLine.arguments
    var i = 1
    while i < args.count {
        switch args[i] {
        case "--model":
            i += 1; guard i < args.count else { return nil }
            config.modelPath = args[i]
        case "--language":
            i += 1; guard i < args.count else { return nil }
            config.language = args[i]
        case "--chunk-seconds":
            i += 1; guard i < args.count else { return nil }
            config.chunkSeconds = Double(args[i]) ?? 5
        case "--threads":
            i += 1; guard i < args.count else { return nil }
            config.threads = Int(args[i]) ?? 4
        case "--stt-backend":
            i += 1; guard i < args.count else { return nil }
            guard let b = STTBackend(rawValue: args[i]) else {
                fputs("[systap] error: invalid --stt-backend: \(args[i]) (expected: whisper|native|pcm)\n", stderr)
                return nil
            }
            config.sttBackend = b
        case "--source":
            i += 1; guard i < args.count else { return nil }
            guard let s = AudioSource(rawValue: args[i]) else {
                fputs("[systap] error: invalid --source: \(args[i]) (expected: system|mic)\n", stderr)
                return nil
            }
            config.source = s
        case "--help", "-h":
            printUsage(); return nil
        default:
            fputs("[systap] error: unknown argument: \(args[i])\n", stderr)
            return nil
        }
        i += 1
    }
    // Validation per combination
    switch (config.sttBackend, config.source) {
    case (.whisper, .system):
        guard !config.modelPath.isEmpty else {
            fputs("[systap] error: --model is required for --stt-backend whisper\n", stderr)
            printUsage()
            return nil
        }
    case (.whisper, .mic):
        fputs(
            "[systap] error: --source \(config.source.rawValue) with --stt-backend whisper is not supported\n",
            stderr)
        return nil
    case (.pcm, .system):
        break
    case (.pcm, .mic):
        fputs("[systap] error: pcm supports system only\n", stderr)
        return nil
    case (.native, _):
        // --model not required for native (AssetInventory handles it)
        break
    }
    return config
}

func printUsage() {
    fputs(
        """
        Usage: doggies-systap [options]
        Options:
          --stt-backend <name>    STT backend: whisper | native | pcm (default: whisper)
                                  native requires macOS 26.0+ (SpeechAnalyzer).
          --source <name>         Audio source: system | mic (default: system)
                                  system: ScreenCaptureKit speaker output.
                                  mic: AVAudioEngine microphone input (native only).
          --model <path>          Path to whisper GGML model (required when --stt-backend whisper)
          --language <code>       Language code (default: ja)
          --chunk-seconds <N>     Whisper chunk interval (default: 5; whisper only)
          --threads <N>           Whisper threads (default: 4; whisper only)
        \n
        """, stderr)
}

// MARK: - Main

guard let config = parseArgs() else {
    Foundation.exit(1)
}

// Backend dispatch
switch config.sttBackend {
case .pcm:
    runPCMBackend()
case .whisper:
    runWhisperBackend(config: config)
case .native:
    runNativeBackend(config: config)
}

// MARK: - Whisper backend (existing)

func runWhisperBackend(config: Config) {
    // Check whisper-cli availability
    let whichProcess = Process()
    whichProcess.executableURL = URL(fileURLWithPath: "/usr/bin/env")
    whichProcess.arguments = ["which", "whisper-cli"]
    whichProcess.standardOutput = FileHandle.nullDevice
    whichProcess.standardError = FileHandle.nullDevice
    do {
        try whichProcess.run()
        whichProcess.waitUntilExit()
        if whichProcess.terminationStatus != 0 {
            fputs("[systap] error: whisper-cli not found in PATH\n", stderr)
            Foundation.exit(3)
        }
    } catch {
        fputs("[systap] error: whisper-cli not found in PATH\n", stderr)
        Foundation.exit(3)
    }

    if #available(macOS 13.0, *) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)

        fputs("[systap] starting audio capture (whisper)...\n", stderr)

        let capture = SystemAudioCapture(
            modelPath: config.modelPath,
            language: config.language,
            chunkSeconds: config.chunkSeconds,
            threads: config.threads
        )

        installSignalHandlers(onStop: { capture.stop() })

        Task {
            do {
                try await capture.start { text in
                    print(text)
                    fflush(stdout)
                }
                print("[systap:ready]")
                fflush(stdout)
                fputs("[systap] audio capture active\n", stderr)
            } catch {
                fputs("[systap] error: \(error.localizedDescription)\n", stderr)
                Foundation.exit(2)
            }
        }

        app.run()
    } else {
        fputs("[systap] error: requires macOS 13.0 or later\n", stderr)
        Foundation.exit(1)
    }
}

// MARK: - Native backend (SpeechAnalyzer, macOS 26+)

func runNativeBackend(config: Config) {
    if #available(macOS 26.0, *) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)

        fputs("[systap] starting audio capture (native, source=\(config.source.rawValue))...\n", stderr)

        let capture: NativeCapture
        switch config.source {
        case .system:
            capture = NativeSystemCapture(language: config.language)
        case .mic:
            capture = NativeMicCapture(language: config.language)
        }

        installSignalHandlers(onStop: { capture.stop() })

        Task {
            do {
                try await capture.start { text in
                    print(text)
                    fflush(stdout)
                }
                print("[systap:ready]")
                fflush(stdout)
                fputs("[systap] audio capture active\n", stderr)
            } catch {
                fputs("[systap] error: \(error.localizedDescription)\n", stderr)
                Foundation.exit(2)
            }
        }

        app.run()
    } else {
        fputs("[systap] error: --stt-backend native requires macOS 26.0 or later\n", stderr)
        Foundation.exit(1)
    }
}

// MARK: - Signal handlers (shared)

func installSignalHandlers(onStop: @escaping () -> Void) {
    let stopSource = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
    signal(SIGINT, SIG_IGN)
    stopSource.setEventHandler {
        fputs("[systap] stopping...\n", stderr)
        onStop()
        Foundation.exit(0)
    }
    stopSource.resume()

    let termSource = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    signal(SIGTERM, SIG_IGN)
    termSource.setEventHandler {
        fputs("[systap] stopping...\n", stderr)
        onStop()
        Foundation.exit(0)
    }
    termSource.resume()

    // Keep stopSource/termSource alive for the lifetime of the process.
    _ = stopSource
    _ = termSource
}


// PCM経路はSTTモデルを起動せず、stdinの停止要求で末尾まで排出する。
func runPCMBackend() {
    if #available(macOS 13.0, *) {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let capture = SystemAudioCapture(modelPath: "")
        let finish = {
            capture.stop()
            Foundation.exit(0)
        }
        installSignalHandlers(onStop: { capture.stop() })
        Task {
            do {
                try await capture.start(pcmOutput: true) { _ in }
                fputs("[systap:ready]\n", stderr)
                DispatchQueue.global().async {
                    _ = FileHandle.standardInput.readDataToEndOfFile()
                    DispatchQueue.main.async(execute: finish)
                }
            } catch {
                fputs("[systap] error: \(error.localizedDescription)\n", stderr)
                Foundation.exit(2)
            }
        }
        app.run()
    } else {
        Foundation.exit(1)
    }
}
