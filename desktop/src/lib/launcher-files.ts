import { listTree, type TreeNode } from "./tree"

export type LauncherFiles = {
  folder: string
  filename: string
  scope: "direct" | "children"
  selectionRequired: boolean
}

const segment = /^[^./\\][^/\\]*$/

/** Validate again at the Desktop boundary; a plugin-list payload is untrusted. */
export function validLauncherFiles(value: unknown): value is LauncherFiles {
  if (!value || typeof value !== "object") return false
  const item = value as Record<string, unknown>
  return typeof item.folder === "string" && item.folder.split("/").every((part) => segment.test(part) && part !== "..")
    && typeof item.filename === "string" && /^[^./\\][^/\\]*\.md$/.test(item.filename)
    && (item.scope === "direct" || item.scope === "children")
    && typeof item.selectionRequired === "boolean"
}

export function matchingLauncherFiles(tree: TreeNode[], spec: LauncherFiles): string[] {
  if (!validLauncherFiles(spec)) return []
  let nodes = tree
  for (const part of spec.folder.split("/")) nodes = nodes.find((n) => n.type === "folder" && n.name === part)?.children ?? []
  const roots = spec.scope === "direct" ? [{ path: spec.folder, nodes }] : nodes
    .filter((n) => n.type === "folder" && !n.name.startsWith("."))
    .map((n) => ({ path: `${spec.folder}/${n.name}`, nodes: n.children ?? [] }))
  return roots.flatMap(({ path, nodes: entries }) => entries.some((n) => n.type === "file" && n.name === spec.filename)
    ? [`${path}/${spec.filename}`] : []).sort((a, b) => b.localeCompare(a))
}

export async function findLauncherFiles(repoRoot: string, projectDir: string, spec: LauncherFiles): Promise<string[]> {
  if (!validLauncherFiles(spec)) return []
  return matchingLauncherFiles(await listTree({ repoRoot, projectDir }), spec)
}
