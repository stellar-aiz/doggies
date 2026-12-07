## 原音の保存不完全（#2484）

`audio_recording_incomplete` は録音の保存失敗または capture status 異常。
`frames_received` と `frames_written`、`capture_statuses`、`error_type` を照合する。
差があれば保存前後で失った可能性がある。値が無いことを正常の証明にしない。
`audio_wav_saved` は WAV 確定後に出る。STT の失敗と録音失敗を区別する。
不完全でも残った音声・転写から議事録を生成するため、議事録の存在だけで
録音の完全性を判断しない。
