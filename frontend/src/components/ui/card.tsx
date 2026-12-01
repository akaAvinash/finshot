import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

export function Card({ className, ...props }: ComponentProps<"section">) {
  return <section data-slot="card" className={cn("min-w-0 rounded-2xl border border-border bg-card/85 text-card-foreground shadow-[inset_0_1px_0_0_color-mix(in_srgb,var(--foreground)_6%,transparent)] backdrop-blur-sm", className)} {...props} />;
}
