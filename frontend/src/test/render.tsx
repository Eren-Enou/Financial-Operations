/** Renders a page against canned API answers, the way a user sees it. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { vi } from "vitest";
import type { DevIdentity } from "../api/types";
import { WorkspaceProvider } from "../lib/workspace";

export interface Seen {
  method: string;
  url: string;
  headers: Record<string, string>;
  body: unknown;
}

/** Answers by "METHOD /path" (without /api and the query). Anything else fails the request. */
export function stubApi(answers: Record<string, unknown>): Seen[] {
  const seen: Seen[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? "GET";
    const body = typeof init.body === "string" ? JSON.parse(init.body) : (init.body ?? null);
    seen.push({ method, url, headers: init.headers as Record<string, string>, body });
    const answer = answers[`${method} ${url.replace(/^\/api/, "").replace(/\?.*$/, "")}`];
    if (answer === undefined) {
      const error = { code: "not_found", message: "This record doesn't exist." };
      return new Response(JSON.stringify({ error }), { status: 404 });
    }
    return answer instanceof Response ? answer.clone() : new Response(JSON.stringify(answer));
  });
  return seen;
}

export const IDENTITIES: DevIdentity[] = [
  {
    user_id: 1,
    user_name: "Test Person",
    role: "owner",
    organization: { id: 7, name: "Test Organization", base_currency: "USD" },
  } as DevIdentity,
];

export function renderAt(address: string, path: string, page: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[address]}>
        <WorkspaceProvider identities={IDENTITIES}>
          <Routes>
            <Route path={path} element={page} />
            <Route path="*" element={<p>Another page</p>} />
          </Routes>
        </WorkspaceProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
