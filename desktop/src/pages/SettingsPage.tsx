import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, uiMessage, type UiMessage } from "@/lib/ui-message"
import { useLanguage } from "@/hooks/useLanguage"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useCallback, useEffect, useRef, useState } from "react"
import { emitTo } from "@tauri-apps/api/event"
import { FolderInput, FolderPlus, Loader2, Moon, Sun, Trash2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Badge } from "@/components/ui/badge"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { ConnectionSettings } from "@/components/connection-settings"
import { StageModels } from "@/components/stage-models"
import { ConfigurationTab } from "@/components/configuration-tab"
import { CreateProjectDialog } from "@/components/create-project-dialog"
import { ImportProjectDialog } from "@/components/import-project-dialog"
import { TranscriptionInUseCard } from "@/components/transcription-in-use"
import { useSecrets, type SecretKey } from "@/hooks/useSecrets"
import { useProjects } from "@/hooks/useProjects"
import { useTheme } from "@/hooks/useTheme"
import { osStatusMessage, useCompletionNotifications } from "@/hooks/useCompletionNotifications"
import { getCoreVersion, getDesktopVersion } from "@/lib/doggies"
import { appendAppLog } from "@/lib/app-log"
import { REPO_ROOT } from "@/lib/repoRoot"
import { normalizeSecretValue } from "@/lib/secrets"
import { getLlmBackend, setLlmBackend, type LlmBackend } from "@/lib/user-settings"
import { cn } from "@/lib/utils"

// シークレット項目の定義（唯一のソース）。増やすときはここに1要素足すだけでよい。
// 実行への橋渡しの実体は lib/doggies.ts の resolveSecretEnv()。通知先の token は keychain ではなく
// プロジェクト設定の「通知先」で置く（#2611。実行に渡らない Slack Bot Token 欄は外した）。
const SECRET_FIELDS: SecretFieldSpec[] = [
  { key: "anthropic_api_key", label: "Anthropic API Key", placeholder: "sk-ant-…" },
  // #1903: doggies が起動する claude 子プロセスへ渡す回転しない長命 OAuth トークン。
  // 未設定だと子は Keychain の共有資格情報を使い、対話セッションとリフレッシュトークンの
  // 回転レースを起こして双方が一斉にログアウトする。
  {
    key: "claude_code_oauth_token",
    label: "Claude 長命トークン",
    placeholder: "sk-ant-oat…",
    hint: "端末で `claude setup-token` を 1 回実行し、表示された値を貼り付ける。CLI（doggies コマンド）も同じ保存先を読むので、シェルの rc に export しないこと（普段の Claude Code まで長命トークンに切り替わり Remote Control が使えなくなる。#2006）。Anthropic API Key と併設すると公式の優先順位で API Key（従量課金）が勝つため、サブスクで回すなら API Key は空にする。",
  },
  { key: "openai_api_key", label: "OpenAI API Key", placeholder: "sk-…", hint: "Codex の API 利用（従量課金）に使います。設定すると ChatGPT のログインより優先します。キーは OS の資格情報ストアに保存します。" },
]

type SecretFieldSpec = { key: SecretKey; label: string; placeholder: string; hint?: string }

function SecretField({
  secretKey,
  label,
  placeholder,
  hint,
  onDirtyChange,
}: {
  secretKey: SecretKey
  label: string
  placeholder: string
  hint?: string
  onDirtyChange: (key: SecretKey, dirty: boolean) => void
}) {
  useUiTranslation()
  const { exists, saveSecret, deleteSecret } = useSecrets()
  const [value, setValue] = useState("")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const isSet = exists[secretKey]

  // keychain 呼び出し（invoke）は失敗しうる（例: OS 側で拒否された）。ボタンの
  // onClick に async 関数を直接渡す場合、ここで catch しないと unhandled rejection
  // になり UI に何のフィードバックも出ないまま失敗が消える（#950/#952 と同種の
  // バグパターンを踏まないため必ず catch する）。
  const runWithBusy = async (action: () => Promise<void>) => {
    setBusy(true)
    setError(null)
    try {
      await action()
    } catch (e) {
      setError(errorUiMessage(e))
    } finally {
      setBusy(false)
    }
  }

  // 保存前に形状を検査する（#2006）。検査規則は lib/secrets.ts の純関数が正本で、
  // ここは「弾かれたら欄の下にエラーを出し、Keychain へは書かない」だけを担う。
  const handleSave = () => {
    const checked = normalizeSecretValue(secretKey, value)
    if (!checked.ok) {
      setError(checked.error)
      return
    }
    void runWithBusy(async () => {
      await saveSecret(secretKey, checked.value)
      setValue("")
      onDirtyChange(secretKey, false)
    })
  }

  const handleDelete = () => void runWithBusy(() => deleteSecret(secretKey))

  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-2">
        <Label htmlFor={secretKey}>{label}</Label>
        {isSet && <Badge variant="secondary">{uiT("設定済み")}</Badge>}
      </div>
      <div className="flex gap-2">
        <Input
          id={secretKey}
          type="password"
          value={value}
          onChange={(e) => {
            setValue(e.target.value)
            setError(null)  // 貼り直したのに前回の形状エラーが残り続けないようにする（#2006）
            onDirtyChange(secretKey, e.target.value.length > 0)
          }}
          placeholder={isSet ? uiT("変更する場合のみ入力") : placeholder}
          disabled={busy}
        />
        <Button onClick={handleSave} disabled={busy || !value.trim()}>
          {uiT("保存")}</Button>
        {isSet && (
          <Button variant="outline" size="icon" onClick={handleDelete} disabled={busy} title={uiT("削除")}>
            <Trash2 className="h-4 w-4" />
          </Button>
        )}
      </div>
      {hint && <p className="text-sm text-muted-foreground">{hint}</p>}
      {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}
    </div>
  )
}

// desktop 版数（tauri.conf.json5 由来）と doggies core 版数（sidecar/dev 実行の
// `--version` 出力）を並べて表示するのみ（#953 AC-6、grill 決定 #4: 静的な対応表は
// 持たず実行時に問い合わせる）。
function VersionInfo() {
  useUiTranslation()
  const [desktopVersion, setDesktopVersion] = useState<string | null>(null)
  const [coreVersion, setCoreVersion] = useState<string | null>(null)
  const startedRef = useRef(false)

  useEffect(() => {
    // StrictMode の mount→cleanup→mount 二重実行で doggies core の起動
    // （sidecar 展開 / uv run のサブプロセス spawn）を二重発火させないよう
    // ガードする（projects-provider.tsx/setup-provider.tsx と同じ規約、#950/#952）。
    if (startedRef.current) return
    startedRef.current = true

    // getDesktopVersion()/getCoreVersion() はいずれも invoke/Command 経由で同期的に
    // 例外を投げうる。async 関数境界でラップして必ず Promise 化する（#950〜#953
    // で確立した unhandled rejection 対策と同じパターン）。一方が失敗しても
    // もう一方の表示を巻き込まないよう、それぞれ独立して try/catch する。
    void (async () => {
      try {
        setDesktopVersion(await getDesktopVersion())
      } catch {
        // 取得失敗のまま（null → "取得失敗" 表示）に留める。
      }
    })()
    void (async () => {
      try {
        setCoreVersion(await getCoreVersion(REPO_ROOT))
      } catch {
        // 取得失敗のまま（null → "取得失敗" 表示）に留める。
      }
    })()
  }, [])

  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm text-muted-foreground">
      <dt>desktop</dt>
      <dd>{desktopVersion ?? uiT("取得失敗")}</dd>
      <dt>doggies core</dt>
      <dd>{coreVersion ?? uiT("取得失敗")}</dd>
    </dl>
  )
}

// 管理対象プロジェクトの一覧管理 UI（#1215）。旧「プロジェクトフォルダ（org root）を変更」
// カード（#1086）を置き換える。プロジェクトの追加（インポート / 新規作成）・削除ができる。
// removeProject の失敗は provider が throw する（共有 error には載せない。#1967）ので、
// ここで受けてカード内に出す。import/create は各ダイアログが useProjects() を自分で呼ぶため、
// ここでは importProject/createProject を destructure しない。
function ProjectsCard() {
  useUiTranslation()
  const { projects, removeProject, isLoading, error } = useProjects()
  const [removeError, setRemoveError] = useState<UiMessage | string | null>(null)
  // 実行中の無効化は共有 isLoading（#1967 以降、書き込みでは立たない）ではなくここで持つ。
  const [removing, setRemoving] = useState(false)

  const handleRemove = async (path: string) => {
    setRemoveError(null)
    setRemoving(true)
    try {
      await removeProject(path)
    } catch (e) {
      setRemoveError(errorUiMessage(e))
    } finally {
      setRemoving(false)
    }
  }

  return (
    <Card className="gap-4 py-4">
      <CardHeader className="gap-1 px-4">
        <CardTitle>{uiT("プロジェクト")}</CardTitle>
        <CardDescription>
          {uiT("doggies が管理するプロジェクトの一覧です。既存フォルダのインポート・新規作成・削除ができます。")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 px-4">
        <div className="flex gap-2">
          <ImportProjectDialog>
            <Button variant="outline" disabled={isLoading}>
              <FolderInput className="mr-2 h-4 w-4" />
              {uiT("インポート")}</Button>
          </ImportProjectDialog>
          <CreateProjectDialog>
            <Button variant="outline" disabled={isLoading}>
              <FolderPlus className="mr-2 h-4 w-4" />
              {uiT("新規作成")}</Button>
          </CreateProjectDialog>
          {isLoading && <Loader2 className="h-5 w-5 animate-spin self-center text-muted-foreground" />}
        </div>

        {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}
        {removeError && <p className="text-sm text-destructive">{renderUiMessage(removeError)}</p>}

        {projects.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {uiT("まだプロジェクトがありません。上のボタンから追加してください。")}</p>
        ) : (
          <ul className="divide-y rounded-md border">
            {projects.map((p) => (
              // パスは画面に出さず title（hover）に退避する（#1740）。同名プロジェクトの
              // 識別手段だけは残す。
              <li key={p.path} title={p.path} className="flex items-center gap-2 px-3 py-2">
                <p className="min-w-0 flex-1 truncate text-sm font-medium">{p.name}</p>
                <Button
                  variant="ghost"
                  size="icon"
                  className="h-8 w-8 shrink-0"
                  title={uiT("このプロジェクトを管理対象から外す")}
                  disabled={isLoading || removing}
                  onClick={() => void handleRemove(p.path)}
                >
                  <Trash2 className="h-4 w-4" />
                </Button>
              </li>
            ))}
          </ul>
        )}
        <p className="text-xs text-muted-foreground">
          {uiT("「削除」は doggies の管理対象から外すだけで、フォルダやファイル自体は削除しません。")}</p>
      </CardContent>
    </Card>
  )
}

function AiProviderCard({ onPendingChange }: { onPendingChange?: (pending: boolean) => void }) {
  useUiTranslation()
  const [backend, setBackend] = useState<LlmBackend>('claude')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const started = useRef(false)

  useEffect(() => {
    if (started.current) return
    started.current = true
    void getLlmBackend(REPO_ROOT)
      .then((value) => setBackend(value ?? 'claude'))
      .catch((readError: unknown) => setError(errorUiMessage(readError)))
      .finally(() => setLoading(false))
  }, [])

  const selectBackend = async (next: LlmBackend) => {
    if (loading || saving || next === backend) return
    setSaving(true)
    setError(null)
    onPendingChange?.(true)
    try {
      await setLlmBackend(REPO_ROOT, next)
      setBackend(next)
      try {
        await emitTo('main', 'llm-backend-changed')
      } catch (notifyError) {
        const detail = notifyError instanceof Error ? notifyError.message : String(notifyError)
        setError(uiMessage("保存しましたが、メイン画面の表示を同期できませんでした: {{value0}}", { value0: detail }))
        void appendAppLog(`[llm-backend-sync] main notification failed: ${detail}`).catch(() => {})
      }
    } catch (saveError) {
      setError(errorUiMessage(saveError))
    } finally {
      setSaving(false)
      onPendingChange?.(false)
    }
  }

  return (
    <Card className="gap-4 py-4">
      <CardHeader className="gap-1 px-4">
        <CardTitle>{uiT("AIプロバイダー")}</CardTitle>
        <CardDescription>
          {uiT("個人の既定です。プロジェクトまたは組織に設定がある場合はそちらが優先され、変更は次に開始する実行から反映されます。")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 px-4">
        <div role="group" aria-label={uiT("AIプロバイダー")} className="grid grid-cols-2 gap-2">
          {([['claude', 'Claude'], ['codex', 'ChatGPT（Codex）']] as const).map(([value, label]) => (
            <Button
              key={value}
              type="button"
              variant="ghost"
              aria-pressed={backend === value}
              disabled={loading || saving}
              onClick={() => void selectBackend(value)}
              className={cn(
                "justify-center border text-foreground",
                backend === value
                  ? "border-primary bg-accent hover:bg-accent dark:hover:bg-accent"
                  : "border-border hover:bg-accent/50 dark:hover:bg-accent/50"
              )}
            >
              {label}
            </Button>
          ))}
        </div>
        {(loading || saving) && (
          <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" />
            {loading ? uiT("現在の設定を読み込み中…") : uiT("設定を保存中…")}
          </p>
        )}
        {error && <p role="alert" className="text-sm text-destructive">{renderUiMessage(error)}</p>}
        <p className="text-xs text-muted-foreground">
          {uiT("切替後は既存の会話を再開せず、新しい会話を開始してください。")}</p>
        {!loading && <StageModels initial={backend} saving={saving}
          pending={value => { setSaving(value); onPendingChange?.(value) }}>
          <ConnectionSettings />
        </StageModels>}
      </CardContent>
    </Card>
  )
}

// outline の 2 択トグルの選択中表示。表示言語と通知で共有し、付け忘れで現状が見えなくなる
// のを防ぐ（#2582）。Button 部品には足さない（shepherd の言語選択が別の見た目で使う）。
function optionClass(selected: boolean): string {
  return cn("border", selected ? "border-primary bg-accent hover:bg-accent" : "border-border")
}

// 既定はオフ。設定ウィンドウを開いたときだけ OS の許可状態を照会して 1 行で示す（#2582）。
function CompletionNotificationsCard() {
  useUiTranslation()
  const { enabled, setEnabled, error, osReport, checkStatus } = useCompletionNotifications()
  const startedRef = useRef(false)

  useEffect(() => {
    // StrictMode の mount→cleanup→mount で照会を二重にしない（VersionInfo と同じ規約）。
    if (startedRef.current) return
    startedRef.current = true
    void checkStatus()
  }, [checkStatus])

  return (
    <Card className="gap-4 py-4">
      <CardHeader className="gap-1 px-4">
        <CardTitle>{uiT("作業終了の通知")}</CardTitle>
        <CardDescription>{uiT(import.meta.env.TAURI_ENV_PLATFORM === "windows"
          ? "既定はオフです。オンにすると Windows の通知設定を確認します。許可ダイアログは表示されません。"
          : "既定はオフです。オンにすると OS の通知許可を求めます。")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2 px-4">
        <div role="group" aria-label={uiT("作業終了の通知")} className="grid grid-cols-2 gap-2">
          {([false, true] as const).map((value) => (
            <Button key={String(value)} type="button" variant="outline"
              aria-pressed={enabled === value}
              className={optionClass(enabled === value)}
              onClick={() => void setEnabled(value)}>
              {uiT(value ? "オン" : "オフ")}
            </Button>
          ))}
        </div>
        <p role="status" className="text-sm text-muted-foreground">
          {uiT(osReport ? osStatusMessage(osReport) : "OSの通知: 確認中…")}
        </p>
        {error && <p role="alert" className="text-sm text-destructive">{uiT(error)}</p>}
        {/* アプリから通知スタイルは指定できないので、OS 側の設定を案内するだけ（#2595）。 */}
        {import.meta.env.TAURI_ENV_PLATFORM === "windows" && osReport?.permission !== "unknown" && <p className="text-sm text-muted-foreground">{uiT("Windows の設定 → システム → 通知で、doggies の通知を許可してください。集中モードなどで通知が抑制される場合もあります。")}</p>}
        {import.meta.env.TAURI_ENV_PLATFORM === "darwin" && <p className="text-sm text-muted-foreground">{uiT("macOSで通知を押すまで残したい場合は、システム設定 → 通知 → doggies で通知スタイルを「通知パネル」にしてください。")}</p>}
      </CardContent>
    </Card>
  )
}

// desktop app の設定画面（#951）。値は一度保存すると画面には表示し直さない
// （write-only。「設定済み」バッジ + 削除ボタンのみで、保存済み値の閲覧はできない）。
// CLI 側（commands/install.py の _mask_token）はマスク表示だが、desktop 側は
// get_secret を設定 UI から一切呼ばない自己制約（secrets.rs 冒頭コメント）を
// 優先し、マスク表示すら採らない一段強い制約とした。
export default function SettingsPage({
  onDirtyChange,
  onPendingChange,
}: {
  onDirtyChange?: (dirty: boolean) => void
  onPendingChange?: (pending: boolean) => void
}) {
  useUiTranslation()
  const { isLoading } = useSecrets()
  const { theme, setTheme, error: themeError } = useTheme()
  const { language, setLanguage, error: languageError } = useLanguage()
  const dirtyFields = useRef(new Set<SecretKey>())
  // 保存中・取得中のカードが 1 つでもあるあいだは閉じさせない。カードごとの真偽をそのまま上げると、
  // 先に終わったカードが「もう無い」と伝えてしまうので、件数で数える（#3159）。
  const pendingCount = useRef(0)
  const updatePending = useCallback((pending: boolean) => {
    pendingCount.current += pending ? 1 : -1
    onPendingChange?.(pendingCount.current > 0)
  }, [onPendingChange])
  const updateDirty = useCallback((key: SecretKey, dirty: boolean) => {
    if (dirty) dirtyFields.current.add(key)
    else dirtyFields.current.delete(key)
    onDirtyChange?.(dirtyFields.current.size > 0)
  }, [onDirtyChange])

  return (
    // 幅は max-w-lg だとプロジェクト名が truncate されるため広げてある（#1740）。
    <div className="mx-auto max-w-3xl p-4">
      {/* 「構成」タブ（#2094）は SBOM を読むだけの重い画面なので、既定タブから外して
          開いたときだけ doggies core を叩く（TabsContent は非活性のとき unmount される）。 */}
      <Tabs defaultValue="general" className="gap-4">
        <TabsList>
          <TabsTrigger value="general">{uiT("一般")}</TabsTrigger>
          <TabsTrigger value="configuration">{uiT("構成")}</TabsTrigger>
        </TabsList>
        <TabsContent value="general" className="space-y-4">
          <Card className="gap-4 py-4">
            <CardHeader className="gap-1 px-4">
              <CardTitle>{uiT("表示設定")}</CardTitle>
              <CardDescription>{uiT("アプリの見た目や表示方法に関する設定を変更できます。")}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-2 px-4">
              <div className="grid grid-cols-4 items-center gap-3">
                <span className="text-sm font-medium">{uiT("表示言語")}</span>
                <div role="group" aria-label={uiT("表示言語")} className="col-span-2 col-start-2 grid min-w-0 grid-cols-2 gap-2">
                  {(["ja", "en"] as const).map((value) => (
                    <Button type="button" key={value} variant="outline" aria-pressed={language === value}
                      className={optionClass(language === value)}
                      onClick={() => void setLanguage(value)}>
                      {value === "ja" ? "日本語" : "English"}
                    </Button>
                  ))}
                </div>
              </div>
              {languageError && <p role="alert" className="text-sm text-destructive">{renderUiMessage(languageError)}</p>}
              <div className="grid grid-cols-4 items-center gap-3">
                <span className="shrink-0 text-sm font-medium">{uiT("テーマ")}</span>
                <div role="group" aria-label={uiT("テーマ")} className="col-span-2 col-start-2 grid min-w-0 grid-cols-2 gap-2">
                  <Button
                    type="button"
                    variant="ghost"
                    aria-pressed={theme === "light"}
                    onClick={() => void setTheme("light")}
                    className={cn(
                      "justify-center border text-foreground",
                      theme === "light"
                        ? "border-primary bg-accent hover:bg-accent dark:hover:bg-accent"
                        : "border-border hover:bg-accent/50 dark:hover:bg-accent/50"
                    )}
                  >
                    <Sun className={cn("h-4 w-4", theme === "light" ? "text-primary" : "text-muted-foreground")} />
                    {uiT("ライト")}</Button>
                  <Button
                    type="button"
                    variant="ghost"
                    aria-pressed={theme === "dark"}
                    onClick={() => void setTheme("dark")}
                    className={cn(
                      "justify-center border text-foreground",
                      theme === "dark"
                        ? "border-primary bg-accent hover:bg-accent dark:hover:bg-accent"
                        : "border-border hover:bg-accent/50 dark:hover:bg-accent/50"
                    )}
                  >
                    <Moon className={cn("h-4 w-4", theme === "dark" ? "text-primary" : "text-muted-foreground")} />
                    {uiT("ダーク")}</Button>
                </div>
              </div>
              {themeError && <p role="alert" className="text-sm text-destructive">{uiT(themeError)}</p>}
            </CardContent>
          </Card>
          <CompletionNotificationsCard />
          <TranscriptionInUseCard />
          <AiProviderCard onPendingChange={updatePending} />
          <ProjectsCard />
          <Card className="gap-4 py-4">
            <CardHeader className="gap-1 px-4">
              <CardTitle>{uiT("シークレット設定")}</CardTitle>
              <CardDescription>
                {uiT("OS のセキュアストレージ（macOS Keychain / Windows Credential Manager）に保存されます。")}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4 px-4">
              {isLoading ? (
                <p className="text-sm text-muted-foreground">{uiT("読み込み中…")}</p>
              ) : (
                SECRET_FIELDS.map((field) => (
                  <SecretField
                    key={field.key}
                    secretKey={field.key}
                    label={field.key === "claude_code_oauth_token" ? uiT(field.label) : field.label}
                    placeholder={field.placeholder}
                    hint={field.key === "claude_code_oauth_token" && field.hint ? uiT(field.hint) : field.hint}
                    onDirtyChange={updateDirty}
                  />
                ))
              )}
            </CardContent>
          </Card>
          <Card className="gap-4 py-4">
            <CardHeader className="gap-1 px-4">
              <CardTitle>{uiT("バージョン情報")}</CardTitle>
            </CardHeader>
            <CardContent className="px-4">
              <VersionInfo />
            </CardContent>
          </Card>
        </TabsContent>
        <TabsContent value="configuration">
          <ConfigurationTab />
        </TabsContent>
      </Tabs>
    </div>
  )
}
