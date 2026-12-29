import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
import { useCallback, useEffect, useState } from "react"
import { Loader2, Settings } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Checkbox } from "@/components/ui/checkbox"
import { ProjectTypeSelect } from "@/components/project-type-select"
import { useRefreshProjectType } from "@/hooks/use-project-type"
import { recordAppDiagnostic } from "@/lib/app-log"
import {
  changedConnectorSettings,
  initialConnectorSettings,
  listConnectors,
  type ConnectorInfo,
  type ConnectorSettingSpec,
} from "@/lib/connectors"
import {
  getProjectSetting,
  listProjectSettings,
  setProjectSetting,
  setProjectSettingFromStdin,
  type ProjectSettingsListing,
} from "@/lib/project-settings"
import { getPluginActions, type PluginAction } from "@/lib/plugins"
import { PROJECT_TYPES, type ProjectType } from "@/lib/projects"
import { REPO_ROOT } from "@/lib/repoRoot"
import { PluginActionsSection } from "@/components/plugin-actions-section"

// プロジェクト 1 件の project 層設定（{project}/.doggies/settings.json）を GUI で更新する
// ダイアログ（#1343）。左 nav フッタの「設定」（アプリ全体の SettingsPage）とは別で、
// 左ペインの案件行メニューで選んだ行の案件を対象にする（#3392。選択中の案件とは限らない）。
// 「呼び出し側の open state + 開いた時に読み込み・閉じたらリセット」パターン。LLM の資格情報（keychain）は SettingsPage の担当でここでは扱わない。
//
// 「通知先」の節（#2611）は、導入済み connector が宣言した設定項目（`connector list --json` の
// declared_settings）だけから入力欄を作る。サービス名はコードに持たない（憲章 2）。値の読み書きは
// `project settings list/set` が宣言した層（org / project）で行い、secret は `--value-stdin` で渡す。
// 変わった key だけ書く。secret は空欄＝変更なし。org 未紐付けなら org 層の欄は入力不可にして、
// 途中まで書かれる保存を作らない。
//
// plugin が `actions.project_settings` に宣言した入口（#2716）は PluginActionsSection が出す。宣言を持つ plugin が
// 1 つも無ければ節ごと出さない。読めなかったときも種別と通知先の編集は止めない。

const PROJECT_TYPE_KEY = "project.type"
/** Doberman の自動整備（#3489）。`false` のときだけ止まる（未設定は有効）。 */
const AUTO_PATROL_KEY = "doberman.auto_patrol"
const RECORDINGS_KEY = "doberman.auto_delete_recordings"

// 種別が未設定のときに select が表示する既定。form の初期値もこれに倒し、「見えている値が
// そのまま保存される」に揃える（#1434。以前は表示だけ既定で form は null のままだったため、
// 未設定プロジェクトで無操作保存すると project.type が書かれず表示と結果が食い違った）。
const DEFAULT_PROJECT_TYPE: ProjectType = "strategy"

type FormState = {
  /** null = 未設定。initial 側だけが取り得る（form は load 時に既定へ倒すので常に非 null）。 */
  type: ProjectType | null
  /** 自動整備を有効にするか。 */
  autoPatrol: boolean
  deleteRecordings: boolean
  /** 通知先の設定。string は入力値、boolean はチェック。secret の initial は常に ""（＝変更なし）。 */
  notify: Record<string, string | boolean>
}

/** 読めたら一覧と現在値、読めなければ理由（種別の編集は止めない）。 */
type NotifyState = { connectors: ConnectorInfo[]; listing: ProjectSettingsListing } | { error: UiMessage | string }

export function ProjectSettingsDialog({
  open,
  onOpenChange,
  projectDir,
  orgId,
  orgName,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  projectDir: string | undefined
  /** registry の org_id。未指定の project は既定の所属に保存する（#3147）。説明の出し分けにだけ使う。 */
  orgId?: string
  /** 利用者が付けた所属の表示名（#3148）。無ければ null。 */
  orgName?: string | null
}) {
  useUiTranslation()
  // null = 未ロード（読み込み中スピナー）。ロード後は初期値を initial に保持し、保存時に
  // 「変わった key だけ」書くことで未設定 project.type への不用意な書き込みを避ける。
  const [initial, setInitial] = useState<FormState | null>(null)
  const [form, setForm] = useState<FormState | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<UiMessage | string | null>(null)
  // null = 未ロード。
  const [notify, setNotify] = useState<NotifyState | null>(null)
  // plugin の入口（#2716）。読めなければ空。
  const [actions, setActions] = useState<PluginAction[]>([])
  const refreshProjectType = useRefreshProjectType()
  const orgNote = orgId
    ? uiT("組織（org）に保存します。同じ組織の他のプロジェクトにも効きます。")
    : orgName
      ? uiT("既定の所属（{{value0}}）に保存します。org を指定していない他のプロジェクトにも効きます。", { value0: orgName })
      : uiT("既定の所属に保存します。org を指定していない他のプロジェクトにも効きます。")

  // open 時にのみ呼ぶ。同期 setState は close ハンドラ（handleOpenChange）のリセットに任せ、
  // ここでは非同期 fetch の結果でのみ setState する（react-hooks/set-state-in-effect を踏まない。
  // 非同期 fetch の完了だけを反映する）。
  const load = useCallback(() => {
    if (!projectDir) return
    const notifyLoad: Promise<NotifyState> = Promise.all([listConnectors(REPO_ROOT), listProjectSettings(REPO_ROOT, projectDir)])
      .then(([connectors, listing]) => {
        recordAppDiagnostic({ event: "connector_settings", settings_action: "loaded", connector_count: connectors.length })
        return { connectors, listing }
      })
      .catch((e: unknown) => {
        recordAppDiagnostic({ event: "connector_settings", settings_action: "load_failed" })
        return { error: errorUiMessage(e) }
      })
    void getPluginActions(REPO_ROOT)
      .then(setActions)
      .catch(() => recordAppDiagnostic({ event: "plugin_action", action: "list_failed" }))
    void Promise.all([
      getProjectSetting(REPO_ROOT, projectDir, PROJECT_TYPE_KEY), notifyLoad, getProjectSetting(REPO_ROOT, projectDir, AUTO_PATROL_KEY),
      getProjectSetting(REPO_ROOT, projectDir, RECORDINGS_KEY),
    ])
      .then(([rawType, loaded, rawAutoPatrol, recordingPermission]) => {
        const type =
          rawType !== null && (PROJECT_TYPES as readonly string[]).includes(rawType)
            ? (rawType as ProjectType)
            : null
        const values = "error" in loaded ? {} : initialConnectorSettings(loaded.connectors, loaded.listing.settings)
        setNotify(loaded)
        const autoPatrol = rawAutoPatrol !== "false"
        const deleteRecordings = recordingPermission === null || recordingPermission === "true"
        const settings = { autoPatrol, deleteRecordings, notify: values }
        setInitial({ type, ...settings })
        setForm({ type: type ?? DEFAULT_PROJECT_TYPE, ...settings })
      })
      .catch((e: unknown) => setError(errorUiMessage(e)))
  }, [projectDir])

  const handleOpenChange = (next: boolean) => {
    if (!next) {
      // 閉じたらフォームを破棄する（次回 open は最新値で読み直す）。
      setInitial(null)
      setForm(null)
      setError(null)
      setNotify(null)
      setActions([])
      setSaving(false)
    }
    onOpenChange(next)
  }

  useEffect(() => {
    if (open) load()
  }, [open, load])

  const handleSave = () => {
    if (!projectDir || !form || !initial) return
    void (async () => {
      setSaving(true)
      setError(null)
      try {
        // 変わった key だけ書く。project.type は select 上 null にはならないが、
        // 初期 null → 選択なしのまま保存されても書かないよう form.type の null をスキップ。
        if (form.type !== null && form.type !== initial.type) {
          await setProjectSetting(REPO_ROOT, projectDir, PROJECT_TYPE_KEY, form.type)
        }
        if (form.deleteRecordings !== initial.deleteRecordings) {
          await setProjectSetting(REPO_ROOT, projectDir, RECORDINGS_KEY, String(form.deleteRecordings))
        }
        if (form.autoPatrol !== initial.autoPatrol) await setProjectSetting(REPO_ROOT, projectDir, AUTO_PATROL_KEY, String(form.autoPatrol))
        // 種別のキャッシュを落として取り直させる（#1434）。中央 AI ペインの常駐犬タブは
        // この観測点だけを読むので、これでアプリ再起動なしに新しい種別へ切り替わる。
        // 変更有無で分岐しない（保存の成功だけを条件にし、判定を二重に持たない）。
        refreshProjectType(projectDir)
        // 通知先は 1 key ずつ書く。途中で落ちたら、書けた key は initial に反映し、落ちた key を示して開いたままにする。
        const specs = notify && !("error" in notify) ? notify.connectors.flatMap((c) => c.settings) : []
        const changes = changedConnectorSettings(specs, initial.notify, form.notify)
        const failed: { spec: ConnectorSettingSpec; message: string }[] = []
        const saved: Record<string, string | boolean> = {}
        for (const { spec, value } of changes) {
          try {
            if (spec.secret) await setProjectSettingFromStdin(REPO_ROOT, projectDir, spec.key, value)
            else await setProjectSetting(REPO_ROOT, projectDir, spec.key, value)
            // 書けた key は入力どおりの値が新しい初期値（secret は欄を空に戻す）。
            saved[spec.key] = spec.secret ? "" : form.notify[spec.key]
          } catch (e) {
            failed.push({ spec, message: renderUiMessage(errorUiMessage(e)) })
          }
        }
        if (changes.length > 0) {
          recordAppDiagnostic({
            event: "connector_settings",
            settings_action: failed.length ? "save_failed" : "saved",
            changed_count: changes.length,
            failed_count: failed.length,
          })
        }
        if (failed.length) {
          setInitial((prev) => (prev ? { ...form, notify: { ...prev.notify, ...saved } } : prev))
          setForm((prev) => (prev ? { ...prev, notify: { ...prev.notify, ...saved } } : prev))
          setError(
            uiT("通知先の設定の一部を保存できませんでした（保存済み {{value0}} 件）: {{value1}}", {
              value0: changes.length - failed.length,
              value1: failed.map((f) => `${f.spec.key}: ${f.message}`).join(" / "),
            })
          )
          return
        }
        handleOpenChange(false)
      } catch (e) {
        setError(errorUiMessage(e))
      } finally {
        setSaving(false)
      }
    })()
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2 text-base">
            <Settings className="size-4" />
            {uiT("プロジェクト設定")}</DialogTitle>
          <DialogDescription>
            {uiT("このプロジェクトの設定と、通知先の設定を更新します。AI の API キーは左下の「設定」から管理します。")}</DialogDescription>
        </DialogHeader>
        {form == null ? (
          <p className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" />
            {uiT("読み込み中…")}</p>
        ) : (
          <div className="flex flex-col gap-4 py-2">
            <div className="space-y-2">
              <Label htmlFor="project-type">{uiT("プロジェクト種別")}</Label>
              <ProjectTypeSelect
                value={form.type ?? DEFAULT_PROJECT_TYPE}
                onChange={(next) => setForm((prev) => (prev ? { ...prev, type: next } : prev))}
                disabled={saving}
              />
            </div>
            <div className="flex items-center gap-2">
              <Checkbox
                id={AUTO_PATROL_KEY}
                checked={form.autoPatrol}
                onCheckedChange={(checked) => setForm((prev) => (prev ? { ...prev, autoPatrol: checked === true } : prev))}
                disabled={saving}
              />
              <Label htmlFor={AUTO_PATROL_KEY}>{uiT("プロジェクトを開いたときに自動で整備する")}</Label>
            </div>
            <div className="space-y-1">
              <div className="flex items-center gap-2">
                <Checkbox
                  id={RECORDINGS_KEY}
                  aria-describedby={`${RECORDINGS_KEY}-note`}
                  checked={form.deleteRecordings}
                  onCheckedChange={(checked) => setForm((prev) => prev && { ...prev, deleteRecordings: checked === true })}
                  disabled={saving || (!form.autoPatrol && !form.deleteRecordings)}
                />
                <Label htmlFor={RECORDINGS_KEY}>{uiT("会議から30日以上経った議事録の素材を自動削除する")}</Label>
              </div>
              <p id={`${RECORDINGS_KEY}-note`} className="pl-6 text-xs text-muted-foreground">
                {uiT("合成前の録音とライブ文字起こしも含みます。録音・文字起こし本文・途中経過が共有先からも消え、素材から議事録を作り直せなくなります。議事録は残ります。")}
              </p>
            </div>
            <NotifySection
              notify={notify}
              values={form.notify}
              orgNote={orgNote}
              disabled={saving}
              onChange={(key, value) =>
                setForm((prev) => (prev ? { ...prev, notify: { ...prev.notify, [key]: value } } : prev))
              }
            />
            {projectDir && actions.length > 0 && (
              <PluginActionsSection projectDir={projectDir} actions={actions} disabled={saving} />
            )}
          </div>
        )}
        {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}
        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={saving}>
            {uiT("キャンセル")}</Button>
          <Button onClick={handleSave} disabled={saving || form == null}>
            {saving && <Loader2 className="mr-2 size-4 animate-spin" />}
            {uiT("保存")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function NotifySection({
  notify,
  values,
  orgNote,
  disabled,
  onChange,
}: {
  notify: NotifyState | null
  values: Record<string, string | boolean>
  orgNote: string
  disabled: boolean
  onChange: (key: string, value: string | boolean) => void
}) {
  const loaded = notify && !("error" in notify) ? notify : null
  const installed = loaded?.connectors.filter((c) => c.installed) ?? []
  const broken = loaded?.connectors.filter((c) => !c.installed) ?? []
  return (
    <section className="space-y-3 border-t pt-4" aria-labelledby="notify-heading">
      <h3 id="notify-heading" className="text-sm font-medium">{uiT("通知先")}</h3>
      {notify && "error" in notify ? (
        <p className="text-sm text-destructive">
          {uiT("通知先の設定を読み込めませんでした: {{value0}}", { value0: renderUiMessage(notify.error) })}</p>
      ) : loaded === null ? null : (
        <>
          {installed.length === 0 && (
            <div className="space-y-1 text-xs text-muted-foreground" data-testid="notify-empty">
              <p>{uiT("通知先の部品（connector）が入っていません。ターミナルで次を実行してから開き直してください。")}</p>
              <code className="block rounded bg-muted px-2 py-1">{"doggies connector add <URL>"}</code>
            </div>
          )}
          {loaded.listing.installHints.map((hint) => (
            <div key={hint} className="space-y-1 text-xs text-muted-foreground" data-testid="notify-install-hint">
              <p>{uiT("以前の通知設定が残っています。引き継ぐには次を実行してください。")}</p>
              <code className="block select-all rounded bg-muted px-2 py-1">{hint}</code>
            </div>
          ))}
          {broken.map((c) => (
            <p key={c.name} className="text-xs text-destructive">
              {uiT("{{value0}} は導入に失敗しています（{{value1}}）。", { value0: c.name, value1: c.detailCode ?? "-" })}</p>
          ))}
          {installed.map((connector) => (
            <div key={connector.name} className="space-y-3">
              <p className="text-xs font-semibold">{connector.name}</p>
              {connector.settings.map((spec) => (
                <NotifyField
                  key={spec.key}
                  spec={spec}
                  value={values[spec.key]}
                  current={loaded.listing.settings[spec.key] ?? null}
                  legacySource={loaded.listing.legacySources[spec.key]}
                  orgNote={orgNote}
                  disabled={disabled}
                  onChange={onChange}
                />
              ))}
            </div>
          ))}
        </>
      )}
    </section>
  )
}

function NotifyField({
  spec,
  value,
  current,
  legacySource,
  orgNote,
  disabled,
  onChange,
}: {
  spec: ConnectorSettingSpec
  value: string | boolean | undefined
  current: string | null
  legacySource: string | undefined
  /** org 層の項目に添える保存先の説明。 */
  orgNote: string
  disabled: boolean
  onChange: (key: string, value: string | boolean) => void
}) {
  const label = `${spec.name}${spec.required ? " *" : ""}`
  const notes = (
    <>
      {spec.description && <p className="text-xs text-muted-foreground">{spec.description}</p>}
      {spec.layer === "org" && <p className="text-xs text-muted-foreground">{orgNote}</p>}
      {legacySource && (
        <p className="text-xs text-muted-foreground">{uiT("以前の設定から読んでいます（{{value0}}）。", { value0: legacySource })}</p>
      )}
      {spec.required && spec.type === "string" && !spec.secret && (
        <p className="text-xs text-muted-foreground">{uiT("空にして保存すると、この通知先は止まります。")}</p>
      )}
    </>
  )
  if (spec.type === "boolean") {
    return (
      <div className="space-y-1">
        <div className="flex items-center gap-2">
          <Checkbox
            id={spec.key}
            checked={value === true}
            onCheckedChange={(checked) => onChange(spec.key, checked === true)}
            disabled={disabled}
          />
          <Label htmlFor={spec.key}>{label}</Label>
        </div>
        {notes}
      </div>
    )
  }
  return (
    <div className="space-y-1">
      <Label htmlFor={spec.key}>{label}</Label>
      <Input
        id={spec.key}
        type={spec.secret ? "password" : "text"}
        autoComplete="off"
        value={typeof value === "string" ? value : ""}
        onChange={(e) => onChange(spec.key, e.target.value)}
        placeholder={
          spec.secret
            ? current
              ? uiT("設定済み（{{value0}}）。変えるときだけ入力", { value0: current })
              : uiT("未設定")
            : ""
        }
        disabled={disabled}
      />
      {notes}
    </div>
  )
}
