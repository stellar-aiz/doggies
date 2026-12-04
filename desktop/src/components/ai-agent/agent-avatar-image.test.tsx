// @vitest-environment jsdom
import { cleanup, render } from "@testing-library/react"
import type { ImgHTMLAttributes } from "react"
import { afterEach, describe, expect, it, vi } from "vitest"

vi.mock("@/components/ui/avatar", () => ({
  AvatarImage: (props: ImgHTMLAttributes<HTMLImageElement>) => <img {...props} />,
}))

import { AgentAvatarImage } from "./agent-avatar-image"
import { AGENTS } from "./agents"

afterEach(cleanup)

describe("AgentAvatarImage", () => {
  it("全犬の静止画像と犬名を表示する", () => {
    for (const agent of AGENTS) {
      const view = render(<AgentAvatarImage kind={agent.kind} />)
      const image = view.getByRole("img")
      expect(image.getAttribute("src")).toBe(agent.avatar)
      expect(image.getAttribute("alt")).toBe(agent.dog)
      view.unmount()
    }
  })
})
