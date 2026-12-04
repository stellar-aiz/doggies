import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
// 新規プロジェクト作成ダイアログ（#1215 AC-3、#1264 → #1863 で入力方式を再刷新）。作成先の
// **親フォルダ**をネイティブのフォルダ選択（Open）ダイアログで選ばせ、**新規フォルダ名**は
// アプリ内の入力欄で受け取り、結合したパスで `doggies project create` を叩く。WelcomePage・
// SettingsPage・サイドバーの「新規作成」から共通で使う（作成 UI を 1 か所に集約する）。
//
// #1264 は「Open ＝ 既存フォルダを選ぶ＝インポートの意味論」との混同を嫌い、保存（Save）
// ダイアログ 1 本で「置き場所と新しい名前」を指定させる形に寄せた。しかしこれは macOS の
// NSSavePanel の見え方を前提にした判断で、Windows では OS 標準のファイル保存 UI
// （`ファイル名` / `ファイルの種類: All Files (*.*)` / `保存`）がそのまま出るため、「フォルダを
// 作る操作」だと伝わらず拡張子の要否も判断できなかった（#1863）。そこで両 OS 共通で
// 「親フォルダ選択 + アプリ内の名前欄 + 結果パスのプレビュー」へ戻した。ImportProjectDialog
// との区別は Save/Open の別ではなく、**名前欄の有無とラベル**が担う。
//
// 対応する page を持たないため、「page 相当のコントローラ」例外として
// フォルダ選択（lib/dialog）・パス結合（lib/path）を直接呼ぶ。プロジェクト作成 I/O は
// useProjects.createProject 経由。
//
// 登録名は入力された新規フォルダ名（CLI 側の既定＝パスのフォルダ名）。override 用の
// 「登録名（任意）」入力欄は #1740 で撤去した。
//
// フォルダ名の検証は「空」「パス区切り（`/` `\`）を含む」だけを desktop で弾く。Windows の
// 禁止文字・予約名・同名既存は CLI / OS が既にエラー文言を返すので二重実装しない（#1863）。
//
// org_id（#1229）: 利用者の所属（#3147）。同じ所属の複数プロジェクトで通知先の設定と担当者を
// 共有する。空欄は既定の所属（`--org-id` を付けずに CLI を呼ぶ）。新規 shadcn コンポーネント（Combobox 等）を増やさず、ネイティブ
// `<input list>` + `<datalist>` で「既存 org_id から選ぶ／自由入力する」を両立する。

import { useRef, useState, type ReactNode } from "react"
import { FolderPlus } from "lucide-react"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { ProjectTypeSelect } from "@/components/project-type-select"
import { chooseDirectory } from "@/lib/dialog"
import { joinPath } from "@/lib/path"
import { useProjects } from "@/hooks/useProjects"
import { type ProjectType } from "@/lib/projects"
import { useOrgChoices } from "@/hooks/use-org-choices"

/** desktop で先回りして弾く分だけの検証。空とパス区切りのみ（それ以外は CLI / OS に委ねる）。 */
function isValidFolderName(name: string): boolean {
  return name !== "" && !/[/\\]/.test(name)
}

export function CreateProjectDialog({
  children,
  onRegistered,
}: {
  children: ReactNode
  /** レジストリ登録が成立した直後に、その絶対パスで呼ばれる（#1398）。
   * 呼び出し側が選択を移すかどうかを決める（サイドバーは移す / 設定画面は移さない）。 */
  onRegistered?: (projectPath: string) => void
}) {
  useUiTranslation()
  const { createProject } = useProjects()
  const [open, setOpen] = useState(false)
  const orgs = useOrgChoices(open)
  const [parent, setParent] = useState<string | null>(null)
  const [name, setName] = useState("")
  // 作成されるフォルダの絶対パス。表示（プレビュー）と createProject への引数を同一値にして、
  // 「見えているパスに作られる」ことを構造で保証する。結合は OS 側（lib/path）に委ねるため
  // 非同期で、解決するまでは null（＝「作成」は押せない）。
  const [preview, setPreview] = useState<string | null>(null)
  // 入力の連打で解決順が入れ替わっても、最後の要求の結果だけを採用する。
  const previewSeq = useRef(0)
  const [orgId, setOrgId] = useState("")
  const [projectType, setProjectType] = useState<ProjectType>("strategy")
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<UiMessage | string | null>(null)

  const reset = () => {
    setParent(null)
    setName("")
    setPreview(null)
    previewSeq.current++
    setOrgId("")
    setProjectType("strategy")
    setError(null)
    setBusy(false)
  }

  const handleOpenChange = (next: boolean) => {
    setOpen(next)
    if (!next) reset()
  }

  const updatePreview = async (nextParent: string | null, nextName: string) => {
    const seq = ++previewSeq.current
    const trimmed = nextName.trim()
    if (!nextParent || !isValidFolderName(trimmed)) {
      setPreview(null)
      return
    }
    try {
      const joined = await joinPath(nextParent, trimmed)
      if (previewSeq.current === seq) setPreview(joined)
    } catch (e) {
      if (previewSeq.current !== seq) return
      setPreview(null)
      setError(errorUiMessage(e))
    }
  }

  const pickParent = async () => {
    // chooseDirectory() は失敗しうる（ダイアログを開けない等）。catch しないと
    // unhandled rejection になる（#952 と同種）。
    try {
      const selected = await chooseDirectory()
      if (!selected) return
      setParent(selected)
      await updatePreview(selected, name)
    } catch (e) {
      setError(errorUiMessage(e))
    }
  }

  const handleNameChange = (next: string) => {
    setName(next)
    void updatePreview(parent, next)
  }

  const canCreate = !!preview && !busy
  const handleCreate = async () => {
    if (!preview) return
    setBusy(true)
    setError(null)
    try {
      await createProject(preview, orgId.trim() || undefined, projectType)
    } catch (e) {
      // 失敗の理由（`同名のフォルダが既に存在します` 等）は CLI が error イベントで返す。
      // 固定文言で握り潰さずそれを見せる（#1863）。provider は共有 state に載せないので
      // （#1967）、受け取ってこのダイアログの中に留める。
      setError(errorUiMessage(e))
      return
    } finally {
      setBusy(false)
    }
    onRegistered?.(preview)
    handleOpenChange(false)
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>{children}</DialogTrigger>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>{uiT("新しいプロジェクトを作成")}</DialogTitle>
          <DialogDescription>
            {uiT("作成先の親フォルダを選び、新しいフォルダ名を入力してください。その場所に標準構造の フォルダを作成して管理対象に追加します。フォルダ名がそのままプロジェクトの登録名に なります。")}</DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <div className="space-y-2">
            <Label>{uiT("作成先の親フォルダ")}</Label>
            <div className="flex items-center gap-2">
              <Button variant="outline" onClick={pickParent} disabled={busy}>
                <FolderPlus className="mr-2 h-4 w-4" />
                {uiT("作成先の親フォルダを選択")}</Button>
              <span className="min-w-0 flex-1 truncate font-mono text-xs text-muted-foreground">
                {parent ?? uiT("未選択")}
              </span>
            </div>
          </div>
          <div className="space-y-2">
            <Label htmlFor="new-project-folder-name">{uiT("新規フォルダ名")}</Label>
            <Input
              id="new-project-folder-name"
              value={name}
              onChange={(e) => handleNameChange(e.target.value)}
              placeholder={uiT("例: sample-project")}
              disabled={busy}
            />
            <p className="text-xs text-muted-foreground">
              {preview ? uiT("作成されるフォルダ: {{value0}}", { value0: preview }) : uiT("拡張子は不要です。この名前でフォルダが作られます。")}
            </p>
          </div>
          <div className="space-y-2">
            <Label>{uiT("プロジェクト種別")}</Label>
            <ProjectTypeSelect value={projectType} onChange={setProjectType} disabled={busy} />
            <p className="text-xs text-muted-foreground">
              {uiT("ソフトウェア開発では、常駐する犬がシェパードとパグに切り替わります。")}</p>
          </div>
          <div className="space-y-2">
            <Label htmlFor="new-project-org-id">{uiT("所属（org・任意）")}</Label>
            <Input
              id="new-project-org-id"
              list="create-project-org-id-options"
              value={orgId}
              onChange={(e) => setOrgId(e.target.value)}
              placeholder={uiT("例: acme（同じ所属の他プロジェクトと通知先の設定を共有）")}
              disabled={busy}
            />
            <datalist id="create-project-org-id-options">
              {orgs.options.map(({ id, name }) => (
                <option key={id} value={id} label={name ?? undefined} />
              ))}
            </datalist>
            <p className="text-xs text-muted-foreground">
              {orgs.defaultName
                ? uiT("空欄なら既定の所属（{{value0}}）になります。", { value0: orgs.defaultName })
                : uiT("空欄なら既定の所属になります。")}</p>
          </div>
          {error && <p className="text-sm text-destructive">{renderUiMessage(error)}</p>}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)} disabled={busy}>
            {uiT("キャンセル")}</Button>
          <Button onClick={handleCreate} disabled={!canCreate}>
            {busy ? uiT("作成中…") : uiT("作成")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
