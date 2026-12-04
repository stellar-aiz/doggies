import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
// プロジェクト種別（project.type）のドロップダウン。インポート / 新規作成の両ダイアログで使う。
//
// 選択肢は主要 2 種（コンサルティング = strategy / ソフトウェア開発 = software_dev）。
// インポート時の prefill で settings.json に他の種別（due_diligence 等）が既に
// 設定されていた場合は、その値を上書きしないよう動的に選択肢へ含める。

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select"
import type { ProjectType } from "@/lib/projects"

const PROJECT_TYPE_LABELS: Record<ProjectType, string> = {
  strategy: "コンサルティング",
  software_dev: "ソフトウェア開発",
  due_diligence: "デューデリジェンス",
  cost_reduction: "コスト削減",
}

const PRIMARY_TYPES: ProjectType[] = ["strategy", "software_dev"]

export function ProjectTypeSelect({
  value,
  onChange,
  disabled,
}: {
  value: ProjectType
  onChange: (next: ProjectType) => void
  disabled?: boolean
}) {
  useUiTranslation()
  const options = PRIMARY_TYPES.includes(value) ? PRIMARY_TYPES : [...PRIMARY_TYPES, value]
  return (
    <Select value={value} onValueChange={(v) => onChange(v as ProjectType)} disabled={disabled}>
      <SelectTrigger aria-label={uiT("プロジェクト種別")} className="w-full">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {options.map((type) => (
          <SelectItem key={type} value={type}>
            {uiT(PROJECT_TYPE_LABELS[type])}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
