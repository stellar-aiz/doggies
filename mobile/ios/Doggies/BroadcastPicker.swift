import ReplayKit
import SwiftUI

/// 画面配信の開始ボタン。押すと OS の配信シートが開き、Doggies の拡張で配信（= 録音）を始める。
///
/// マイクの音は、シート下部のマイクボタンをユーザーが on にしたときだけ拡張に届く。
struct BroadcastPicker: UIViewRepresentable {
    static let extensionBundleID = "com.stellar-aiz.doggies.ios.broadcast"
    /// 中のボタンは作ったときの frame で配置されるので、.zero で作ると SwiftUI の .frame を
    /// 付けてもボタンが出ない（Simulator で確認）
    static let size: CGFloat = 60

    func makeUIView(context: Context) -> RPSystemBroadcastPickerView {
        let picker = RPSystemBroadcastPickerView(frame: CGRect(x: 0, y: 0, width: Self.size, height: Self.size))
        picker.preferredExtension = Self.extensionBundleID
        picker.showsMicrophoneButton = true
        return picker
    }

    func updateUIView(_ uiView: RPSystemBroadcastPickerView, context: Context) {}
}
