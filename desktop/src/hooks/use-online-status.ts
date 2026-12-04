import * as React from "react"

// OS が通知するオンライン状態（#3103）。navigator.onLine は false なら確実にオフラインだが、
// true は「オンラインかもしれない」に留まる（仮想アダプタ・キャプティブポータル）。表示の
// ヒントにだけ使い、ターンの送信可否や停止の判断には使わない。
export function useOnlineStatus() {
  const [online, setOnline] = React.useState(() => navigator.onLine)

  React.useEffect(() => {
    const onChange = () => setOnline(navigator.onLine)
    window.addEventListener("online", onChange)
    window.addEventListener("offline", onChange)
    onChange()
    return () => {
      window.removeEventListener("online", onChange)
      window.removeEventListener("offline", onChange)
    }
  }, [])

  return online
}
