import { useLanguageSync } from "@/hooks/useLanguage"
import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useEffect, type CSSProperties } from "react"
import { listen, type UnlistenFn } from "@tauri-apps/api/event"
import { BrowserRouter, Navigate, useLocation } from "react-router-dom"
import { PaneLayoutProvider } from "@/hooks/pane-layout-provider"
import { AppProviders } from "@/AppProviders"
import { useProjects } from "@/hooks/useProjects"
import { Layout } from "@/components/layout"
import { AiAgentPanel } from "@/components/ai-agent-panel"
import { RegistryBootGate } from "@/components/registry-boot-gate"
import { ActivationGate } from "@/components/activation-gate"
import { SetupConsentDialog } from "@/components/setup-consent-dialog"
import { SetupProgressIndicator } from "@/components/setup-progress-indicator"
import WelcomePage from "@/pages/WelcomePage"
import { useTheme } from "@/hooks/useTheme"
import { appendAppLog } from "@/lib/app-log"
import { DevelopmentBadge } from "@/components/development-badge"
import { isDevelopmentBuild } from "@/lib/build-channel"
import { invalidateModels } from "@/lib/models"
import { WindowsWindowControls } from "@/components/windows-window-controls"
import { ZoomIndicator } from "@/components/zoom-indicator"
import { WindowFrame } from "@/components/ui/window-frame"
import { ScrollViewport } from "@/components/ui/pane"
import windowsAppIcon from "../src-tauri/icons/32x32.png"

// 設定は専用 renderer で開く（#1920）。main renderer はプロジェクト画面だけを所有し、
// Layout + 中央 AI ペインを常設して実行中ターンの UI 状態と停止ハンドルを守る（#1395）。
function AppShell() {
  useUiTranslation()
  return (
    <PaneLayoutProvider>
      <Layout title={uiT("プロジェクト")}>
        <div className="flex min-h-0 flex-1 flex-col">
          <AiAgentPanel />
        </div>
      </Layout>
    </PaneLayoutProvider>
  )
}

// #950/#1215: ログイン画面（PrivateRoute/認証）は撤去。操作主体 = OS ユーザのため、
// 管理対象プロジェクトが 0 件の間は WelcomePage（インポート / 新規作成の 2 アクション）が
// LoginPage の代わりにゲートする。「オーガニゼーションルート」の強制フォルダ選択は廃止。
function AppRoutes() {
  const { projects, initialLoaded } = useProjects()
  const { pathname } = useLocation()

  // #1865/#1967: 全画面ゲートが効くのは「**起動時に**レジストリを読めているか」だけ。
  // 読めた後（initialLoaded）は、レジストリの読み込み状態でこの下のツリーを差し替えない。
  // ここで isLoading / error を見ていたため、レジストリを書き換える操作のたびに AppShell が
  // unmount され、実行中ターンの UI 状態と停止ハンドルが失われていた（#1967 / #1941 / #1922）。
  // 読み込み状態は RegistryBootGate の中だけで扱う。
  if (!initialLoaded) return <RegistryBootGate />

  if (projects.length === 0) return <WelcomePage />
  if (pathname !== "/projects") return <Navigate to="/projects" replace />

  return <AppShell />
}

function App() {
  const languageError = useLanguageSync()

  useTheme()
  useEffect(() => {
    let disposed = false
    let unlisten: UnlistenFn | undefined
    void listen('llm-backend-changed', () => {
      if (!disposed) invalidateModels()
    }).then((stop) => {
      if (disposed) stop()
      else unlisten = stop
    }).catch((listenFailure: unknown) => {
      if (disposed) return
      const detail = listenFailure instanceof Error ? listenFailure.message : String(listenFailure)
      void appendAppLog(`[llm-backend-sync] main listener registration failed: ${detail}`).catch(() => {})
    })
    return () => {
      disposed = true
      unlisten?.()
    }
  }, [])
  // macOSは既存Overlay、Windowsは全チャネルで標準枠を置き換える一段。
  const usesOverlayTitlebar = import.meta.env.TAURI_ENV_PLATFORM === "darwin"
  const usesWindowsTitlebar = import.meta.env.TAURI_ENV_PLATFORM === "windows"
  const draggableTitlebar = usesOverlayTitlebar || usesWindowsTitlebar
  const appFrameStyle = {
    "--titlebar-height": usesOverlayTitlebar ? "28px" : usesWindowsTitlebar ? "32px" : isDevelopmentBuild ? "24px" : "0px",
  } as CSSProperties
  return (
    <BrowserRouter>
      <AppProviders>
        {/* #2518: 起動ゲートとサイドバーの外に、チャネルを最初の描画から示す。 */}
        <WindowFrame style={appFrameStyle} data-testid="app-frame" header={<>
          {(usesOverlayTitlebar || usesWindowsTitlebar || isDevelopmentBuild) && (
            <div
              data-tauri-drag-region={draggableTitlebar ? true : undefined}
              className={`app-titlebar h-(--titlebar-height) shrink-0 bg-[#0E2A3A] ${isDevelopmentBuild ? "development-chrome" : ""} ${usesWindowsTitlebar ? "windows-titlebar" : ""} ${usesWindowsTitlebar && !isDevelopmentBuild ? "windows-stable-titlebar" : ""}`}
            >
              {(isDevelopmentBuild || usesWindowsTitlebar) && <span className="development-identity" data-tauri-drag-region={draggableTitlebar ? true : undefined}>
                {usesWindowsTitlebar && !isDevelopmentBuild && <img src={windowsAppIcon} alt="" className="windows-titlebar-icon" />}
                <span data-tauri-drag-region={draggableTitlebar ? true : undefined}>doggies</span>
                {isDevelopmentBuild && <DevelopmentBadge />}
              </span>}
              <span className="titlebar-trailing">
                <ZoomIndicator />
                {usesWindowsTitlebar && <WindowsWindowControls />}
              </span>
            </div>
          )}
          {languageError && <ScrollViewport className="max-h-24 shrink-0 flex-none break-words" role="alert">{languageError}</ScrollViewport>}
        </>}>
          {/* fat のビルドだけ、利用の許諾を確かめるまでプロジェクト画面を描かない。 */}
          <ActivationGate><AppRoutes /></ActivationGate>
        </WindowFrame>
        <SetupConsentDialog />
        <SetupProgressIndicator />
      </AppProviders>
    </BrowserRouter>
  )
}

export default App
