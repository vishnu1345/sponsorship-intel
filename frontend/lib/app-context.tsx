"use client";

import { createContext, useContext } from "react";

import type { User } from "@/lib/api";

type Ctx = { user: User; onUnauthorized: () => void };
export const AppContext = createContext<Ctx | null>(null);

export function useApp(): Ctx {
  const c = useContext(AppContext);
  if (!c) throw new Error("useApp must be used inside the app shell");
  return c;
}
