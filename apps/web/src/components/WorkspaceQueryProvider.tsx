"use client";

import { useEffect, useState, type ReactNode } from "react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import type { Session } from "@/lib/api";

export function WorkspaceQueryProvider({ children }: { children: ReactNode }) {
  const [client] = useState(() => new QueryClient({
    defaultOptions: { queries: { staleTime: 300_000, gcTime: 600_000, retry: 1, refetchOnWindowFocus: false } },
  }));
  useEffect(() => {
    const invalidate = () => { void client.invalidateQueries({ queryKey: ["workspace"] }); };
    const storage = (event: StorageEvent) => {
      if (event.key === "cadivor-workspace-change") invalidate();
      if (event.key === null) client.clear();
    };
    window.addEventListener("cadivor-workspace-changed", invalidate);
    window.addEventListener("storage", storage);
    return () => {
      window.removeEventListener("cadivor-workspace-changed", invalidate);
      window.removeEventListener("storage", storage);
    };
  }, [client]);
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

export function workspaceQueryKey(session: Session | null, path: string) {
  return ["workspace", session?.user_id || session?.email?.toLowerCase() || "", session?.workspace_id || session?.workspace || "", path] as const;
}

export function useWorkspaceQuery<T>(session: Session | null, path: string, fetcher: (token: string) => Promise<T>) {
  return useQuery({
    queryKey: workspaceQueryKey(session, path),
    queryFn: () => {
      if (!session?.access_token) throw new Error("Sign in to continue.");
      return fetcher(session.access_token);
    },
    enabled: Boolean(session?.access_token),
  });
}
