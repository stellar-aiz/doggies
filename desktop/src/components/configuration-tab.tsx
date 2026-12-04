import { renderUiMessage, translate as uiT } from "@/lib/i18n"
import { errorUiMessage, type UiMessage } from "@/lib/ui-message"
import { useUiTranslation } from "@/hooks/useUiTranslation"
// 設定ウィンドウの「構成」タブ（#2094）。配布物に同梱した SBOM を人が読める形で出し、
// ファイルとして書き出せるようにする。
//
// 出す順序は「読み手が誤解しない順」に固定する: まず**起動中のビルドの同定**（同一 version で
// fat / slim の 2 種類が出る。#1843 決定 10）、次に**SBOM 自身の限界の自己申告**
// （unresolved / license-coverage）、
// そのあとにライセンス内訳・**第三者ライセンス告知の本文**（#2096）・component 一覧を置く。
// 生の 1300 件を先頭に置くと、
// 読み手が「載っていない」と「読めなかった」を区別できないまま一覧だけを信じてしまう。
//
// 表示の導出は lib/sbom.ts・lib/notices.ts が持ち、ここは並べるだけ（層責務: 導出は lib）。

import { useEffect, useMemo, useRef, useState } from "react"
import { Download, Loader2 } from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { REPO_ROOT } from "@/lib/repoRoot"
import {
  defaultExportName,
  exportSbom,
  facetValues,
  filterRows,
  getSbom,
  licenseBreakdown,
  notableComponents,
  summarizeSbom,
  toRows,
  type DoggiesSbomRead,
} from "@/lib/sbom"
import { defaultNoticesName, exportNotices, getNotices, type DoggiesNoticesRead } from "@/lib/notices"

/** 一覧の初期表示件数。1300 件超を一度に描画しないための遅延（#2094「実装上の注意」）。 */
const PAGE_SIZE = 100

/** 絞り込みの「すべて」。Radix Select は空文字を value に取れないので番兵を使う。 */
const ANY = "__any__"

function MetaRow({ term, children }: { term: string; children: React.ReactNode }) {
  useUiTranslation()

  return (
    <>
      <dt className="text-muted-foreground">{uiT(term)}</dt>
      <dd className="min-w-0 break-all">{children}</dd>
    </>
  )
}

function Facet({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: string
  options: string[]
  onChange: (next: string) => void
}) {
  useUiTranslation()
  return (
    <div className="space-y-1">
      <span className="text-sm leading-none font-medium">{label}</span>
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger className="w-40" aria-label={label}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={ANY}>{uiT("すべて")}</SelectItem>
          {options.map((o) => (
            <SelectItem key={o} value={o}>
              {o}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  )
}

function SbomView({ read }: { read: Extract<DoggiesSbomRead, { status: "ok" }> }) {
  useUiTranslation()
  const summary = useMemo(() => summarizeSbom(read.sbom), [read.sbom])
  const rows = useMemo(() => toRows(read.sbom), [read.sbom])
  const licenses = useMemo(() => licenseBreakdown(rows), [rows])
  const notable = useMemo(() => notableComponents(rows), [rows])
  const scopes = useMemo(() => facetValues(rows, "scope"), [rows])
  const ecosystems = useMemo(() => facetValues(rows, "ecosystem"), [rows])

  const [scope, setScope] = useState(ANY)
  const [ecosystem, setEcosystem] = useState(ANY)
  const [query, setQuery] = useState("")
  // 「さらに表示」で伸ばした表示件数。絞り込みを変えたら先頭へ戻す（前の絞り込みの
  // 展開量を引きずらない）ので、リセットは effect ではなく各ハンドラが行う。
  const [limit, setLimit] = useState(PAGE_SIZE)
  const narrow = <T,>(set: (value: T) => void) => (value: T) => {
    set(value)
    setLimit(PAGE_SIZE)
  }

  const filtered = useMemo(
    () =>
      filterRows(rows, {
        scope: scope === ANY ? undefined : scope,
        ecosystem: ecosystem === ANY ? undefined : ecosystem,
        query,
      }),
    [rows, scope, ecosystem, query]
  )

  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<UiMessage | string | null>(null)

  const handleExport = () => {
    setSaving(true)
    setSaved(null)
    setSaveError(null)
    void (async () => {
      try {
        const dest = await exportSbom(read.source, defaultExportName(summary))
        if (dest) setSaved(dest)
      } catch (e) {
        setSaveError(errorUiMessage(e))
      } finally {
        setSaving(false)
      }
    })()
  }

  return (
    <div className="space-y-4">
      <Card className="gap-4 py-4">
        <CardHeader className="gap-1 px-4">
          <CardTitle>{uiT("起動中のビルド")}</CardTitle>
          <CardDescription>
            {uiT("同じバージョンでも fat / slim の 2 種類が出るため、いま動いているのがどちらかを示します。")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 px-4">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="secondary">{summary.version ?? uiT("version 不明")}</Badge>
            <Badge data-testid="build-kind">{summary.buildKind ?? uiT("build-kind 不明")}</Badge>
            <span className="text-sm text-muted-foreground">{uiT("{{count}} 件の構成要素", { count: summary.componentCount })}</span>
          </div>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
            <MetaRow term="commit">{summary.commit ?? uiT("不明")}</MetaRow>
            <MetaRow term="生成日時">{summary.generatedAt ?? uiT("不明")}</MetaRow>
            <MetaRow term="読み出し元">{read.source}</MetaRow>
          </dl>
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" onClick={handleExport} disabled={saving}>
              {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Download className="mr-2 h-4 w-4" />}
              {uiT("SBOM を保存")}</Button>
            {saved && <span className="text-sm text-muted-foreground">{uiT("保存しました:") + " "}{saved}</span>}
          </div>
          {saveError && <p role="alert" className="text-sm text-destructive">{renderUiMessage(saveError)}</p>}
        </CardContent>
      </Card>

      <Card className="gap-4 py-4">
        <CardHeader className="gap-1 px-4">
          <CardTitle>{uiT("この SBOM が知らないこと")}</CardTitle>
          <CardDescription>
            {uiT("限界の自己申告です。「なし」でも出します（読み手が「載っていない」と「読めなかった」を 区別できるようにするため）。")}</CardDescription>
        </CardHeader>
        <CardContent className="px-4">
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
            <MetaRow term="unresolved">{summary.unresolved ?? uiT("申告なし")}</MetaRow>
            <MetaRow term="license-coverage">{summary.licenseCoverage ?? uiT("申告なし")}</MetaRow>
          </dl>
        </CardContent>
      </Card>

      <Card className="gap-4 py-4">
        <CardHeader className="gap-1 px-4">
          <CardTitle>{uiT("ライセンス内訳")}</CardTitle>
          <CardDescription>
            {uiT("件数の多い順。LGPL / MPL は告知義務の対象なので、件数だけでなく対象を個別に名指しします。")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 px-4">
          <ul className="space-y-1 text-sm" data-testid="license-breakdown">
            {licenses.map((l) => (
              <li key={l.license} className="flex items-baseline gap-2">
                <span className="w-12 shrink-0 text-right tabular-nums">{l.count}</span>
                <span className="min-w-0 break-all">{l.license}</span>
                {l.notable && <Badge variant="destructive">{uiT("要告知")}</Badge>}
              </li>
            ))}
          </ul>
          <div className="space-y-1">
            <p className="text-sm font-medium">{uiT("LGPL / MPL を含む構成要素（")}{notable.length}{" " + uiT("件）")}</p>
            {notable.length === 0 ? (
              <p className="text-sm text-muted-foreground">{uiT("なし")}</p>
            ) : (
              <ul className="space-y-1 text-sm text-muted-foreground" data-testid="notable-components">
                {notable.map((c) => (
                  <li key={`${c.ecosystem}:${c.name}@${c.version}`} className="break-all">
                    {c.name} {c.version} — {c.license}（{c.ecosystem}）
                  </li>
                ))}
              </ul>
            )}
          </div>
        </CardContent>
      </Card>

      <LicenseNotices version={summary.version} />

      <Card className="gap-4 py-4">
        <CardHeader className="gap-1 px-4">
          <CardTitle>{uiT("構成要素一覧")}</CardTitle>
          <CardDescription>
            {uiT("scope（required / optional / excluded）と ecosystem で絞り込めます。excluded は SBOM には 載るが配布物には載らないものです。")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-3 px-4">
          <div className="flex flex-wrap items-end gap-3">
            <Facet label="scope" value={scope} options={scopes} onChange={narrow(setScope)} />
            <Facet label="ecosystem" value={ecosystem} options={ecosystems} onChange={narrow(setEcosystem)} />
            <div className="min-w-48 flex-1 space-y-1">
              <Label htmlFor="sbom-search">{uiT("名前 / ライセンスで検索")}</Label>
              <Input
                id="sbom-search"
                value={query}
                onChange={(e) => narrow(setQuery)(e.target.value)}
                placeholder={uiT("例: openssl")}
              />
            </div>
          </div>
          <p className="text-sm text-muted-foreground" data-testid="component-count">
            {uiT("{{filtered}} / {{total}} 件", { filtered: filtered.length, total: rows.length, count: rows.length })}</p>
          <div className="rounded-md border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{uiT("名前")}</TableHead>
                  <TableHead>{uiT("バージョン")}</TableHead>
                  <TableHead>ecosystem</TableHead>
                  <TableHead>scope</TableHead>
                  <TableHead>{uiT("ライセンス")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filtered.slice(0, limit).map((r) => (
                  <TableRow key={`${r.ecosystem}:${r.name}@${r.version}`}>
                    <TableCell className="break-all">{r.name}</TableCell>
                    <TableCell className="break-all">{r.version}</TableCell>
                    <TableCell>{r.ecosystem}</TableCell>
                    <TableCell>{r.scope}</TableCell>
                    <TableCell className="break-all">{r.license}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          {filtered.length > limit && (
            <Button type="button" variant="outline" onClick={() => setLimit((n) => n + PAGE_SIZE)}>
              {uiT("さらに {{count}} 件を表示", { count: Math.min(PAGE_SIZE, filtered.length - limit) })}</Button>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

/**
 * 配布物に同梱した第三者ライセンス告知（#2096）。本文を出し、ファイルとして保存させる。
 *
 * SBOM とは別に読む（`doggies deps notices`）。SBOM が読めても告知が同梱されていない、という
 * 状態が起こりうるので、**片方の失敗でもう片方を隠さない** —— 読めない理由はこのカードの中に
 * 出す（タブ全体を潰さない）。本文は配布物の Markdown をそのまま等幅で見せる。
 */
function LicenseNotices({ version }: { version: string | null }) {
  useUiTranslation()
  const [read, setRead] = useState<DoggiesNoticesRead | null>(null)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const startedRef = useRef(false)

  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<UiMessage | string | null>(null)

  useEffect(() => {
    // StrictMode の二重 mount で doggies core の spawn を二重発火させない（#950/#952）。
    if (startedRef.current) return
    startedRef.current = true
    void (async () => {
      try {
        setRead(await getNotices(REPO_ROOT))
      } catch (e) {
        setError(errorUiMessage(e))
      }
    })()
  }, [])

  const handleExport = () => {
    if (read?.status !== "ok") return
    setSaving(true)
    setSaved(null)
    setSaveError(null)
    void (async () => {
      try {
        const dest = await exportNotices(read.source, defaultNoticesName(version))
        if (dest) setSaved(dest)
      } catch (e) {
        setSaveError(errorUiMessage(e))
      } finally {
        setSaving(false)
      }
    })()
  }

  // 分岐は早期 return で書く（同じファイルの ConfigurationTab と同じ流儀に揃える）。
  const body = () => {
    if (error) {
      return (
        <p role="alert" className="text-sm text-destructive">
          {uiT("第三者ライセンス告知を取得できませんでした:") + " "}{renderUiMessage(error)}
        </p>
      )
    }
    if (!read) return <p className="text-sm text-muted-foreground">{uiT("読み込み中…")}</p>
    if (read.status !== "ok") {
      // 空白を出さない。なぜ読めないかをそのまま見せる（AC-7）。
      return (
        <p role="alert" className="text-sm">
          {read.reason}
        </p>
      )
    }
    return (
      <>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" onClick={handleExport} disabled={saving}>
            {saving ? <Loader2 className="animate-spin" /> : <Download />}
            {uiT("ファイルとして保存")}</Button>
          <span className="text-sm text-muted-foreground" data-testid="notices-license-texts">
            {uiT("license 本文 {{count}} 件を同梱", { count: read.license_texts.length })}</span>
        </div>
        {saved && <p className="text-sm text-muted-foreground">{uiT("保存しました:") + " "}{saved}</p>}
        {saveError && (
          <p role="alert" className="text-sm text-destructive">
            {uiT("保存できませんでした:") + " "}{renderUiMessage(saveError)}
          </p>
        )}
        {/* 配布物の Markdown をそのまま出す。整形し直すと画面と配布物が別物になる。 */}
        <pre
          data-testid="notices-body"
          className="max-h-96 overflow-auto rounded-md border bg-muted/40 p-3 text-xs whitespace-pre-wrap break-all"
        >
          {read.notices}
        </pre>
      </>
    )
  }

  return (
    <Card className="gap-4 py-4">
      <CardHeader className="gap-1 px-4">
        <CardTitle>{uiT("ライセンス")}</CardTitle>
        <CardDescription>
          {uiT("配布物に同梱している第三者ソフトウェアの告知です。各 license の本文は配布物の")}<code>licenses/</code>{" " + uiT("に入っています。")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-3 px-4">{body()}</CardContent>
    </Card>
  )
}

/** 設定ウィンドウの「構成」タブ本体。 */
export function ConfigurationTab() {
  useUiTranslation()
  const [read, setRead] = useState<DoggiesSbomRead | null>(null)
  const [error, setError] = useState<UiMessage | string | null>(null)
  const startedRef = useRef(false)

  useEffect(() => {
    // StrictMode の二重 mount で doggies core の spawn を二重発火させない
    // （SettingsPage の VersionInfo と同じ規約、#950/#952）。
    if (startedRef.current) return
    startedRef.current = true
    void (async () => {
      try {
        setRead(await getSbom(REPO_ROOT))
      } catch (e) {
        setError(errorUiMessage(e))
      }
    })()
  }, [])

  if (error) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {uiT("SBOM を取得できませんでした:") + " "}{renderUiMessage(error)}
      </p>
    )
  }
  if (!read) return <p className="text-sm text-muted-foreground">{uiT("読み込み中…")}</p>
  if (read.status !== "ok") {
    // 空白を出さない（#2094 AC-7）。なぜ読めないかをそのまま見せる。
    return (
      <Card className="gap-4 py-4">
        <CardHeader className="gap-1 px-4">
          <CardTitle>{uiT("SBOM を表示できません")}</CardTitle>
          <CardDescription>{read.status === "missing" ? uiT("同梱されていません") : uiT("壊れています")}</CardDescription>
        </CardHeader>
        <CardContent className="px-4">
          <p role="alert" className="text-sm">
            {read.reason}
          </p>
        </CardContent>
      </Card>
    )
  }
  return <SbomView read={read} />
}
