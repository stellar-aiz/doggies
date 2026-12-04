import type { EditRead, ProjectFileFailure } from "@/lib/project-files"

/** 既存の文字列読込モックを、編集用の状態付き読込にも接続する。 */
export function withEditRead<T extends { readProjectFile: (projectDir: string, relPath: string) => Promise<string> }>(mocked: T) {
  return {
    ...mocked,
    readProjectFileForEdit: async (projectDir: string, relPath: string): Promise<EditRead> => {
      try {
        return { status: "ready", text: await mocked.readProjectFile(projectDir, relPath) }
      } catch (error) {
        if (error instanceof Error && /No such file|not found/i.test(error.message)) return { status: "missing" }
        throw error
      }
    },
    fileFailure: (error: unknown): ProjectFileFailure => {
      if (error && typeof error === "object" && "kind" in error && "message" in error &&
          typeof error.kind === "string" && typeof error.message === "string") return error as ProjectFileFailure
      return { kind: "unknown", message: error instanceof Error ? error.message : String(error) }
    },
  }
}
