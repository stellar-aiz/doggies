# mobile

スマートフォン向けの Doggies アプリ。プラットフォームごとにツールのルートを分ける。

| ディレクトリ | 役割 |
|---|---|
| `ios/` | iOS アプリ（Swift 6 + SwiftUI）。Xcode で `ios/Doggies.xcodeproj` を開く |

Android（Kotlin）を作るときは `android/` を Gradle のルートとして足す。iOS とロジックは共有しない（#2349）。両者で揃えるのは doggies に渡す形式の約束だけで、正本は Python 側にある。

## iOS

| ディレクトリ | ターゲット | 役割 |
|---|---|---|
| `ios/Doggies/` | Doggies（アプリ） | 画面。録音一覧と端末内の文字起こし（SpeechTranscriber） |
| `ios/DoggiesBroadcast/` | DoggiesBroadcast（Broadcast Upload Extension） | 画面配信から音声だけを受け、端末から出る音を `remote.wav`、マイクの音を `onsite.wav` に書く |
| `ios/Shared/` | 両方 | App Group 上の録音の置き場（`Recordings/{YYYYMMDD-HHMMSS}/`） |

どのディレクトリもフォルダ同期（synchronized group）なので、ファイルを置けば Xcode がそのまま拾う。XcodeGen / Tuist は使わない。対応 OS は iOS 26 以上（SpeechAnalyzer が 26 から）。

録音と文字起こしは試作（#2359）で、通話アプリの音が録れるか・日本語の精度が足りるかを実機で確かめるためのもの。

Simulator 向けビルド（署名なし）:

```sh
xcodebuild -project mobile/ios/Doggies.xcodeproj -scheme Doggies \
  -destination 'generic/platform=iOS Simulator' CODE_SIGNING_ALLOWED=NO build
```

実機で動かすときは Xcode の Signing & Capabilities で、Doggies と DoggiesBroadcast の両方に各自の Team を選び、App Group `group.com.stellar-aiz.doggies.ios` を有効にする（Team 側で登録が要る）。Team は repo に commit しない。

実機での確かめ方（#2359）:

1. アプリの録音ボタンを押し、配信シートで Doggies を選ぶ。マイクはシート下部のボタンで on にする
2. Teams 等で通話し、終わったらコントロールセンターかステータスバーの赤い表示から配信を止める
3. アプリの録音一覧から開き、「端末で文字起こしする」。結果は `transcript.txt` に保存され、所要時間と電池の減りが画面と `broadcast.log` に出る
4. 「共有」で wav・`transcript.txt`・`broadcast.log` を書き出す。wav は PC の `doggies shepherd ingest` にそのまま渡せる（whisper との比較用）

`broadcast.log` には配信の開始・終了、60 秒ごとの経過とメモリ、音声形式の変化が残る。拡張が落ちたときは最後の行が手がかりになる。

launch screen の画像は `Doggies/Assets.xcassets/Splash.imageset/` にあり、`assets/brand/doggies.png` からの派生（作り直し手順は [`assets/brand/README.md`](../assets/brand/README.md)）。
