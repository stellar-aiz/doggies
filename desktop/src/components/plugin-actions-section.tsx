import { useUiTranslation } from "@/hooks/useUiTranslation"
import { translate as uiT } from "@/lib/i18n"
import { useCallback, useEffect, useId, useState } from "react"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { BindApproveDialog } from "@/components/ai-agent/bind-approve-dialog"
import { appendAppLog, recordAppDiagnostic } from "@/lib/app-log"
import { approveBind, listBinds } from "@/lib/binds"
import type { PluginAction } from "@/lib/plugins"
import { REPO_ROOT } from "@/lib/repoRoot"
import { allowTool, grantsForPlugin, invokePluginTool, listToolGrants, pluginToolArgs, revokeTool, toolSpec, type ToolGrants } from "@/lib/tools"

// plugin が `actions.project_settings` に宣言した「人が host 道具を動かす入口」をプロジェクト設定に出す（#2716）。
// この file は plugin 名・道具名・引数の意味を知らず、宣言の形と core の口（`doggies tool --yes` / `project bind` /
// `project tool`）だけを知る。許可は宣言から自動では書かず、ダイアログで承認してから書く（提案と承認を分ける）。
// 枠の文言は辞書（uiT）、plugin が書いた title / hint / label / placeholder はそのまま表示する。

/** いま進めている操作（入口と、利用者が打った値）。 */
type Target = { action: PluginAction; value: string }

type Step =
  | { kind: "confirm" }
  | { kind: "running" }
  | { kind: "binds"; pending: string[]; resolved: string[] }
  | { kind: "grant"; checked: Set<string>; busy: boolean; error: string | null }

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function PluginActionsSection({
  projectDir,
  actions,
  disabled,
}: {
  projectDir: string
  actions: PluginAction[]
  disabled: boolean
}) {
  useUiTranslation()
  const [target, setTarget] = useState<Target | null>(null)
  const [step, setStep] = useState<Step | null>(null)
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null)
  // null = 未ロード、string = 読めなかった理由。
  const [grants, setGrants] = useState<ToolGrants | string | null>(null)

  const reloadGrants = useCallback(() => {
    listToolGrants(REPO_ROOT, projectDir).then(setGrants).catch((e: unknown) => setGrants(errText(e)))
  }, [projectDir])
  useEffect(() => reloadGrants(), [reloadGrants])

  const finish = () => {
    setTarget(null)
    setStep(null)
  }
  const fail = (reason: string) => {
    setNotice({ ok: false, text: uiT("実行できませんでした: {{reason}}", { reason }) })
    finish()
  }

  /** 道具を動かし、bind の未承認 → 許可の提案へ進む。 */
  const run = async ({ action, value }: Target) => {
    setStep({ kind: "running" })
    setNotice(null)
    try {
      const result = await invokePluginTool(REPO_ROOT, projectDir, toolSpec(action.plugin, action.run), [value])
      recordAppDiagnostic({ event: "plugin_action", action: "ran", plugin: action.plugin, ok: result.ok })
      if (!result.ok) return fail(result.message)
      setNotice({ ok: true, text: uiT("完了しました: {{message}}", { message: result.message }) })
    } catch (e) {
      recordAppDiagnostic({ event: "plugin_action", action: "refused", plugin: action.plugin })
      return fail(errText(e))
    }
    // bind の一覧が読めなくても許可の提案には進める（未承認は次の turn の preflight_warning が知らせる）。
    const binds = await listBinds(REPO_ROOT, projectDir).catch((e: unknown) => {
      void appendAppLog(`[plugin-actions] bind list failed detail=${errText(e)}`).catch(() => {})
      return null
    })
    if (binds && binds.pending.length > 0) {
      setStep({ kind: "binds", pending: binds.pending, resolved: binds.pendingResolved })
      return
    }
    proposeGrant(action)
  }

  const proposeGrant = (action: PluginAction) => {
    if (!action.grant) return finish()
    setStep({ kind: "grant", checked: new Set(action.grant), busy: false, error: null })
  }

  const grantChecked = async () => {
    if (!target || step?.kind !== "grant") return
    setStep({ ...step, busy: true, error: null })
    const failed: string[] = []
    for (const tool of target.action.grant ?? []) {
      if (!step.checked.has(tool)) continue
      try {
        await allowTool(REPO_ROOT, projectDir, toolSpec(target.action.plugin, tool), [target.value])
      } catch (e) {
        failed.push(`${tool}: ${errText(e)}`)
      }
    }
    recordAppDiagnostic({
      event: "plugin_action",
      action: failed.length ? "grant_failed" : "granted",
      plugin: target.action.plugin,
      granted_count: step.checked.size - failed.length,
      failed_count: failed.length,
    })
    reloadGrants()
    if (failed.length) setStep({ ...step, busy: false, error: failed.join(" / ") })
    else finish()
  }

  const revoke = async (spec: string, prefix: string[]) => {
    try {
      await revokeTool(REPO_ROOT, projectDir, spec, prefix)
    } catch (e) {
      setNotice({ ok: false, text: uiT("取り消せませんでした: {{reason}}", { reason: errText(e) }) })
    }
    reloadGrants()
  }

  const busy = target !== null
  return (
    <section className="space-y-4 border-t pt-4" data-testid="plugin-actions" aria-labelledby="plugin-actions-heading">
      <div className="space-y-1">
        <h3 id="plugin-actions-heading" className="text-sm font-medium">{uiT("plugin の操作")}</h3>
        <p className="text-xs text-muted-foreground">
          {uiT("導入済みの plugin が提供する操作です。実行すると、あなたの権限で host（檻の外）の道具が動きます。")}</p>
      </div>
      {actions.map((action) => (
        <ActionForm
          key={`${action.plugin}/${action.run}`}
          action={action}
          grants={grants}
          disabled={disabled || busy}
          onRun={(value) => {
            setTarget({ action, value })
            setStep({ kind: "confirm" })
          }}
          onRevoke={revoke}
        />
      ))}
      {notice && (
        <p className={notice.ok ? "text-xs text-muted-foreground" : "text-sm text-destructive"} role={notice.ok ? undefined : "alert"}>
          {notice.text}
        </p>
      )}

      {target && step?.kind === "confirm" && (
        <Dialog open onOpenChange={(open) => { if (!open) finish() }}>
          <DialogContent>
            <DialogTitle>{uiT("この操作を実行しますか？")}</DialogTitle>
            <DialogDescription>
              {uiT("次のコマンドを、あなたの権限で host（檻の外）で動かします。道具は利用者の git / gh / 環境変数をそのまま使います。中身を信頼できるときだけ実行してください。")}
              <br />
              <code data-testid="plugin-action-argv">
                {["doggies", ...pluginToolArgs(toolSpec(target.action.plugin, target.action.run), [target.value])].join(" ")}
              </code>
            </DialogDescription>
            <DialogFooter>
              <Button variant="outline" onClick={finish}>{uiT("キャンセル")}</Button>
              <Button onClick={() => void run(target)}>{uiT("実行する")}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}

      {step?.kind === "running" && (
        <p className="flex items-center gap-2 text-xs text-muted-foreground" data-testid="plugin-action-running">
          <Loader2 className="size-3 animate-spin" />
          {uiT("実行中…")}</p>
      )}

      {target && step?.kind === "binds" && (
        <BindApproveDialog
          projectDir={projectDir}
          pending={step.pending}
          pendingResolved={step.resolved}
          onApprove={(path) => approveBind(REPO_ROOT, projectDir, path)}
          onClose={() => proposeGrant(target.action)}
        />
      )}

      {target && step?.kind === "grant" && (
        <Dialog open onOpenChange={(open) => { if (!open && !step.busy) finish() }}>
          <DialogContent>
            <DialogTitle>{uiT("作業支援AIにこれらの道具の使用を許可しますか？")}</DialogTitle>
            <DialogDescription>
              {uiT("{{plugin}} の道具を、引数の先頭が {{prefix}} の依頼に限って、作業支援AIがあなたに聞かずに host で動かせるようにします。道具は利用者の git / gh / 環境変数をそのまま使います。", {
                plugin: target.action.plugin,
                prefix: target.value,
              })}
            </DialogDescription>
            <ul className="space-y-1" data-testid="plugin-action-grant-tools">
              {(target.action.grant ?? []).map((tool) => {
                const spec = toolSpec(target.action.plugin, tool)
                return (
                  <li key={tool} className="flex items-center gap-2 text-sm">
                    <Checkbox
                      id={`grant-${tool}`}
                      checked={step.checked.has(tool)}
                      disabled={step.busy}
                      onCheckedChange={(checked) => {
                        const next = new Set(step.checked)
                        if (checked === true) next.add(tool)
                        else next.delete(tool)
                        setStep({ ...step, checked: next })
                      }}
                    />
                    <Label htmlFor={`grant-${tool}`} className="font-mono text-xs">{spec}</Label>
                  </li>
                )
              })}
            </ul>
            {step.error && <p role="alert" className="text-sm text-destructive">{uiT("許可できませんでした: {{reason}}", { reason: step.error })}</p>}
            <DialogFooter>
              <Button variant="outline" disabled={step.busy} onClick={finish}>{uiT("今はしない")}</Button>
              <Button disabled={step.busy || step.checked.size === 0} onClick={() => void grantChecked()}>
                {step.busy ? uiT("許可中…") : uiT("許可する")}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>
      )}
    </section>
  )
}

/** 入口 1 つ分のフォーム（title / hint / 入力 / 実行）と、この plugin の現在の許可。 */
function ActionForm({
  action,
  grants,
  disabled,
  onRun,
  onRevoke,
}: {
  action: PluginAction
  grants: ToolGrants | string | null
  disabled: boolean
  onRun: (value: string) => void
  onRevoke: (spec: string, prefix: string[]) => void
}) {
  const [value, setValue] = useState("")
  const inputId = useId()
  return (
    <div className="space-y-2 rounded border px-3 py-2" data-testid="plugin-action">
      <div className="flex items-baseline justify-between gap-2">
        <h4 className="text-sm font-medium">{action.title}</h4>
        <span className="font-mono text-xs text-muted-foreground">{uiT("plugin: {{plugin}}", { plugin: action.plugin })}</span>
      </div>
      {action.hint && <p className="text-xs text-muted-foreground">{action.hint}</p>}
      <Label htmlFor={inputId} className="text-xs">{action.input.label}</Label>
      <div className="flex gap-2">
        <Input id={inputId} value={value} placeholder={action.input.placeholder} disabled={disabled} onChange={(e) => setValue(e.target.value)} />
        <Button variant="outline" disabled={disabled || value.trim() === ""} onClick={() => onRun(value.trim())}>
          {uiT("確認して実行")}</Button>
      </div>
      <p className="text-xs text-muted-foreground">
        {action.grant
          ? uiT("押すと、確認のうえ道具 {{run}} を動かします。終わったら、同じ入力で作業支援AIに使わせる道具 {{count}} 個の許可を聞きます。", {
              run: action.run,
              count: action.grant.length,
            })
          : uiT("押すと、確認のうえ道具 {{run}} を動かします。", { run: action.run })}
      </p>
      <GrantedList plugin={action.plugin} grants={grants} disabled={disabled} onRevoke={onRevoke} />
    </div>
  )
}

/** この plugin の現在の許可を、引数の先頭ごとにまとめて出す（取り消し付き）。 */
function GrantedList({
  plugin,
  grants,
  disabled,
  onRevoke,
}: {
  plugin: string
  grants: ToolGrants | string | null
  disabled: boolean
  onRevoke: (spec: string, prefix: string[]) => void
}) {
  if (grants === null) return null
  if (typeof grants === "string") {
    return <p className="text-xs text-destructive">{uiT("許可の一覧を読み込めませんでした: {{reason}}", { reason: grants })}</p>
  }
  const rows = grantsForPlugin(grants, plugin)
  if (rows.length === 0) return null
  return (
    <div className="space-y-1" data-testid="plugin-action-granted">
      <p className="text-xs font-semibold">{uiT("許可済みの道具")}</p>
      {rows.map(({ prefix, specs }) => (
        <div key={prefix.join("\0")} className="space-y-1 rounded border px-2 py-1">
          <p className="font-mono text-xs">{prefix.join(" ") || "*"}</p>
          <ul className="space-y-0.5">
            {specs.map((spec) => (
              <li key={spec} className="flex items-center justify-between gap-2 text-xs">
                <span className="font-mono">{spec}</span>
                <Button size="sm" variant="ghost" disabled={disabled} onClick={() => onRevoke(spec, prefix)}>
                  {uiT("取り消す")}</Button>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  )
}
