import { test } from "@playwright/test";

/** Not run, and must not be counted as passed. kind=blocked: environment/browser cannot exercise it. kind=na: the product has no such surface. */
export function notRun(kind: "blocked" | "na", reason: string): never {
  test.info().annotations.push({ type: kind, description: reason });
  test.skip(true, `${kind.toUpperCase()}: ${reason}`);
  throw new Error("unreachable");
}
export function note(type: string, description: string) { test.info().annotations.push({ type, description }); }
