import SwiftUI

/// 試作（#2359）の画面。配信で録音し、録音ごとに端末内で文字起こしする。
struct ContentView: View {
    @Environment(\.scenePhase) private var scenePhase
    @State private var sessions: [URL] = []

    var body: some View {
        NavigationStack {
            List {
                Section("録音") {
                    HStack {
                        BroadcastPicker().frame(width: BroadcastPicker.size, height: BroadcastPicker.size)
                        Text("配信を始めると、端末から出る音とマイクの音を別々に録音する。マイクは配信シートで on にする")
                            .font(.footnote)
                    }
                }
                Section("録音一覧") {
                    if RecordingStore.recordingsDirectory == nil {
                        Text(RecordingStoreError.appGroupUnavailable.localizedDescription)
                            .foregroundStyle(.red)
                    } else if sessions.isEmpty {
                        Text("まだ録音が無い").foregroundStyle(.secondary)
                    }
                    ForEach(sessions, id: \.self) { dir in
                        NavigationLink(dir.lastPathComponent) { RecordingDetailView(sessionDirectory: dir) }
                    }
                }
            }
            .navigationTitle("Doggies")
            .refreshable { reload() }
        }
        .onAppear(perform: reload)
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { reload() }
        }
    }

    private func reload() {
        sessions = RecordingStore.sessions()
    }
}

#Preview {
    ContentView()
}
