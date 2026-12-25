import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext, useMemo, useState } from "react";
import { type Identity, type Params, request, toQuery } from "../api/client";
import type { DevIdentity } from "../api/types";
import { today } from "./format";

interface Workspace {
  identity: Identity;
  current: DevIdentity;
  identities: DevIdentity[];
  switchTo: (identity: Identity) => void;
  /** The reporting date that every balance is calculated for. */
  asOf: string;
  setAsOf: (date: string) => void;
}

const WorkspaceContext = createContext<Workspace | null>(null);
const STORAGE_KEY = "finops.dev-identity";

function remembered(): Identity | null {
  try {
    return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "null") as Identity | null;
  } catch {
    return null;
  }
}

export function WorkspaceProvider(props: {
  identities: DevIdentity[];
  children: ReactNode;
}): ReactNode {
  const { identities, children } = props;
  const queryClient = useQueryClient();
  const [chosen, setChosen] = useState<Identity | null>(remembered);
  const [asOf, setAsOf] = useState(today);

  const current =
    identities.find((i) => i.user_id === chosen?.userId && i.organization.id === chosen.orgId) ??
    identities[0];

  const value = useMemo<Workspace | null>(() => {
    if (!current) return null;
    return {
      identity: { userId: current.user_id, orgId: current.organization.id },
      current,
      identities,
      switchTo: (identity) => {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(identity));
        queryClient.clear(); // Nothing of one organization may linger in another.
        setChosen(identity);
      },
      asOf,
      setAsOf,
    };
  }, [current, identities, asOf, queryClient]);

  if (!value) return null;
  return <WorkspaceContext value={value}>{children}</WorkspaceContext>;
}

export function useWorkspace(): Workspace {
  const value = useContext(WorkspaceContext);
  if (!value) throw new Error("useWorkspace needs a WorkspaceProvider.");
  return value;
}

/** Reads from the API as the current user. The identity is part of the cache key. */
export function useApi<T>(path: string, params?: Params, options?: { enabled?: boolean }) {
  const { identity } = useWorkspace();
  return useQuery<T>({
    queryKey: [identity.orgId, identity.userId, path, params ?? {}],
    queryFn: () => request<T>(identity, "GET", path + toQuery(params)),
    enabled: options?.enabled ?? true,
  });
}

export interface Call {
  method?: "POST" | "PUT" | "PATCH";
  path: string;
  body?: unknown;
}

/** Changes something through the API, then refreshes everything on screen. */
export function useSend<T = unknown>(onDone?: (result: T) => void) {
  const { identity } = useWorkspace();
  const queryClient = useQueryClient();
  return useMutation<T, Error, Call>({
    mutationFn: ({ method = "POST", path, body }) => request<T>(identity, method, path, body),
    onSuccess: (result) => onDone?.(result),
    // Also after a refusal: it may mean that what's on screen is out of date.
    onSettled: () => queryClient.invalidateQueries(),
  });
}
