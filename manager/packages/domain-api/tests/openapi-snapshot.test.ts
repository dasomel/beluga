import { readFileSync } from "node:fs";
import { expect, test } from "vitest";
import { createApp } from "../src/app.js";

test("openapi.v1.json matches the served document (ADR-0010)", async () => {
  const document: unknown = await (await createApp().request("/api/v1/openapi.json")).json();
  expect(readFileSync(new URL("../openapi.v1.json", import.meta.url), "utf8"),
    "openapi.v1.json is stale: run `npm run generate:openapi` in manager/ and commit the result")
    .toBe(`${JSON.stringify(document, null, 2)}\n`);
});
