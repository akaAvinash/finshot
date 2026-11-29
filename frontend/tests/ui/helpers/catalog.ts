import { readFileSync } from "node:fs";
import path from "node:path";

export interface CatalogCase { id: string; category: string; scope: string; priority: string; steps: string; expected: string }

function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [], field = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { field += '"'; i++; } else if (c === '"') quoted = false; else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") { row.push(field); field = ""; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(field); field = ""; if (row.length > 1) rows.push(row); row = [];
    } else field += c;
  }
  if (field || row.length) { row.push(field); rows.push(row); }
  return rows;
}

const file = path.resolve(__dirname, "../../../../qa/ui/TEST_CASE_CATALOG.csv");
export const catalog: CatalogCase[] = parseCsv(readFileSync(file, "utf8")).slice(1)
  .map(([id, category, scope, priority, steps, expected]) => ({ id, category, scope, priority, steps, expected }));
export const byCategory = (category: string) => catalog.filter((c) => c.category === category);
export const byId = (id: string) => catalog.find((c) => c.id === id)!;
export const title = (c: CatalogCase) => `${c.id} ${c.priority} ${c.steps}`;
