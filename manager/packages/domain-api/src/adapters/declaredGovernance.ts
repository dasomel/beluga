// D-DQC-1 (ADR-0015): joins the build-time registry projection to a live table detail. The key is the full
// `<catalog>.<schema>.<table>` name, so a same-named table in another catalog never inherits a declaration.
import type { DataAssetGovernance } from "../schema/dataAsset.js";
import type { DataAssetSource } from "./dataAssetSource.js";
import { declaredGovernance } from "./dataStandards.generated.js";

export function withDeclaredGovernance(
  source: DataAssetSource,
  declared: Readonly<Record<string, DataAssetGovernance>> = declaredGovernance,
): DataAssetSource {
  return {
    emitsItemHealthWarnings: source.emitsItemHealthWarnings,
    list: (filter) => source.list(filter),
    async get(id) {
      const detail = await source.get(id);
      if (detail?.kind !== "table" || detail.catalog === undefined) return detail;
      const key = `${detail.catalog}.${detail.name}`;
      const governance = Object.hasOwn(declared, key) ? declared[key] : undefined;
      return governance === undefined ? detail : { ...detail, governance };
    },
  };
}
