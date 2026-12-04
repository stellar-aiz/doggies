import { translate as uiT } from "@/lib/i18n"
import { useUiTranslation } from "@/hooks/useUiTranslation"
// husky のおすすめ操作の下に並べる plugin の項目（#2374）。plugin 名は開いたままの見出しで、下に幅いっぱいの
// 薄い線を引き、その下に family（#3274）ごとの折りたたみグループを並べる。family が 1 つでも段は省かない。
// 既定は畳んだ状態。開いた状態を plugin と family の組で localStorage に覚える。読み書きはすべて try/catch で、
// 読めなければ畳んだまま動く（保存は per-viewer の便宜でしかない）。

import { useState } from "react"
import { ChevronDown, ChevronRight, Puzzle } from "lucide-react"

import type { Suggestion } from "@/components/ai-agent/agents"
import { SkillLaunchButton } from "@/components/ai-agent/skill-launch-button"
import type { PluginFamily, PluginSuggestionGroup } from "@/lib/plugins"

const openKey = (plugin: string, family: string) => `doggies.husky.pluginSuggestions.open.${plugin}.${family}`

function readOpen(key: string): boolean {
  try {
    return localStorage.getItem(key) === "1"
  } catch {
    return false
  }
}

function writeOpen(key: string, open: boolean) {
  try {
    if (open) localStorage.setItem(key, "1")
    else localStorage.removeItem(key)
  } catch {
    // 保存できなくても表示は動く。
  }
}

function Family({ plugin, group, onSelect }: { plugin: string; group: PluginFamily; onSelect: (s: Suggestion) => void }) {
  const key = openKey(plugin, group.name)
  const [open, setOpen] = useState(() => readOpen(key))
  const Chevron = open ? ChevronDown : ChevronRight
  const listId = `plugin-suggestions-${plugin}-${group.name}`
  return (
    <section aria-label={group.title}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => {
          setOpen(!open)
          writeOpen(key, !open)
        }}
        className="flex w-full cursor-pointer items-center gap-1.5 rounded-md px-2 py-1.5 text-left text-sm font-medium text-foreground underline-offset-4 outline-none hover:bg-muted/70 hover:underline focus-visible:ring-2 focus-visible:ring-ring dark:hover:bg-muted/40"
      >
        <Chevron className="size-4 shrink-0" aria-hidden="true" />
        {group.title} ({group.cards.length})
      </button>
      {open && (
        <ul id={listId} className="grid w-full grid-cols-1 gap-1 pb-2 @md:grid-cols-2">
          {group.cards.map((p) => (
            <li key={p.prompt}>
              <SkillLaunchButton
                icon={Puzzle}
                title={p.title}
                hint={p.hint}
                clampHint
                onClick={() => onSelect({ title: p.title, hint: p.hint, prompt: p.prompt, icon: Puzzle,
                  block: p.launcher?.type === "files" && p.launcher.files
                    ? { type: "files-launcher", title: p.title, prompt: p.prompt, source: { kind: "plugin", files: p.launcher.files },
                        question: p.launcher.question, placeholder: p.launcher.placeholder }
                    : { type: "basic-launcher", title: p.title, prompt: p.prompt,
                        question: p.launcher?.question, placeholder: p.launcher?.placeholder }, silent: true })}
              />
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}

function Plugin({ plugin, families, onSelect }: { plugin: string; families: PluginFamily[]; onSelect: (s: Suggestion) => void }) {
  useUiTranslation()
  return (
    <section aria-label={uiT("{{value0}} のおすすめ操作", { value0: plugin })}>
      <h3 className="mb-1 border-b border-border px-2 pt-2.5 pb-1 text-[11px] font-normal tracking-wide text-muted-foreground">
        {plugin}
      </h3>
      {families.map((g) => (
        <Family key={g.name} plugin={plugin} group={g} onSelect={onSelect} />
      ))}
    </section>
  )
}

export function PluginSuggestionGroups({ suggestions, onSelect }: { suggestions: readonly PluginSuggestionGroup[]; onSelect: (s: Suggestion) => void }) {
  return (
    <>
      {suggestions.map((g) => (
        <Plugin key={g.plugin} plugin={g.plugin} families={g.families} onSelect={onSelect} />
      ))}
    </>
  )
}
