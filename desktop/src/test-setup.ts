// vitest（jsdom 環境）の共通セットアップ。
//
// jsdom は ResizeObserver を実装していないが、shadcn/ui が使う Radix の useSize
// （Tooltip の Arrow・Switch の Thumb 等）はこれを直に new する。テストがそういう部品を
// 描いた瞬間に ReferenceError が飛び、レンダリングが途中で止まる（クリックが最後まで
// 届かず「押したのに何も起きない」形の失敗になる。#1434 の CI で顕在化）。
//
// タイミング次第で当たったり当たらなかったりする地雷なので、ファイル毎の stub ではなく
// 環境側に一度だけ置く。サイズ変化の通知そのものはどのテストも観測していないため、
// 何もしないダミーで足りる。
class ResizeObserverStub implements ResizeObserver {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}

globalThis.ResizeObserver ??= ResizeObserverStub

// Node 26 は実験的 WebStorage の global `localStorage` を「undefined を返す getter」として
// 先に定義する（`--localstorage-file` 無しでは使えない）。vitest の jsdom 環境は
// globalThis と window が同一で、この getter が jsdom 実装を遮蔽するため、
// `window.localStorage` すら undefined になる（CI の Node 24 には無い挙動。ローカルの
// Node 26 だけ hooks/setup-provider.test.tsx 等が TypeError で落ちていた）。
// 付け替え先の jsdom 実装に到達する手段が無いので、ResizeObserver と同じ流儀で
// in-memory のダミーを環境側に一度だけ置く。テスト間の掃除は各ファイルの beforeEach の責務。
function createLocalStorageStub(): Storage {
  const store = new Map<string, string>()
  return {
    get length() {
      return store.size
    },
    clear: () => {
      store.clear()
    },
    getItem: (key: string) => (store.has(key) ? store.get(key)! : null),
    key: (index: number) => [...store.keys()][index] ?? null,
    removeItem: (key: string) => {
      store.delete(key)
    },
    setItem: (key: string, value: string) => {
      store.set(key, String(value))
    },
  } as Storage
}

if (typeof window !== "undefined" && typeof globalThis.localStorage === "undefined") {
  Object.defineProperty(globalThis, "localStorage", {
    value: createLocalStorageStub(),
    configurable: true,
    writable: true,
  })
}

// Layout preferences use the same mobile boundary in every isolated component test.
if (typeof window !== 'undefined' && !window.matchMedia) {
  window.matchMedia = () => ({ matches: false, media: '', onchange: null, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {}, dispatchEvent: () => true })
}
