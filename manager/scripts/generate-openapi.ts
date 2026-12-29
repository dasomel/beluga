// ADR-0010: writes the committed snapshot of the Domain API document. scripts/ci/check-domain-api-compat.py
// compares it with the base revision; openapi-snapshot.test.ts keeps it equal to what the application serves.
import { writeFileSync } from "node:fs";
import { createApp } from "../packages/domain-api/src/app.js";

const response = await createApp().request("/api/v1/openapi.json");
if (!response.ok) throw new Error(`GET /api/v1/openapi.json responded with ${response.status}`);
writeFileSync(new URL("../packages/domain-api/openapi.v1.json", import.meta.url),
  `${JSON.stringify(await response.json(), null, 2)}\n`);
