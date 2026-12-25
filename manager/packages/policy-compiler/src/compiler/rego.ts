import { cmp } from "../compare.js";
import { DEPLOYED_CATALOG } from "../schema.js";
import type { CatalogGrant, Declaration, MaskKind, QueryOperation } from "../schema.js";
import { holdersOf } from "../validate.js";
import { compileProcedureGrants } from "./procedure-rego.js";
import { compileSchemaGrants } from "./schema-rego.js";
import { compileQueryOwnerGrants } from "./query-owner-rego.js";
import { compileSystemMetadata } from "./system-metadata-rego.js";

const MASK_EXPR: Record<MaskKind, (col: string) => string> = {
  hash: (col) => `to_hex(sha256(cast(${col} as varbinary)))`,
  // 보이는 글자가 2자 이하면 접두 2자가 값 전체일 수 있으므로 통째로 가린다. 길이는 공백·제어·
  // 서식 문자를 뺀 값으로 잰다(Trino trim()은 NBSP·zero-width를 남긴다). NULL은 NULL로 남는다.
  partial: (col) =>
    `if(length(regexp_replace(${col}, '[\\p{Z}\\s\\p{C}]', '')) <= 2, '***', concat(substr(${col}, 1, 2), '***'))`,
  null: () => `null`,
};

// Task 19: 여덟 개 브라우징 오퍼레이션이 추가되며 리소스 모양이 4종으로 늘었다.
// Trino 483 태그 OpaAccessControl.java 확인:
//   "catalog"  : resource.catalog.name        — AccessCatalog(:169-176), ShowSchemas(:259-266),
//                FilterCatalogs(:199-206) — 전부 OpaQueryInputResource.builder().catalog(...)
//   "schema"   : resource.schema.catalogName  — ShowTables(:344-350), FilterSchemas(:269-277),
//                ShowFunctions(:638-645) — 전부 TrinoSchema(catalogName, schemaName)
//   "table"    : resource.table.catalogName   — ShowColumns(:367-370), ShowCreateTable(:290-293,
//                둘 다 checkTableOperation:755-762 경유), FilterTables(:354-364) — 전부 TrinoTable
//   "catalogSessionProperty": resource.catalogSessionProperty.catalogName —
//                SetCatalogSessionProperty(:550-557) — TrinoCatalogSessionProperty(catalogName, propertyName)
// catalogGrants는 카탈로그 단위 선언이라 schemaName/tableName/propertyName을 아예 싣지
// 않는다 — 이 그랜트는 "이 카탈로그 안의 아무 스키마/테이블/세션 속성이나 나열·조회할 수
// 있다"는 메타데이터 권한이고, 실제 데이터 접근(SELECT 등)은 여전히 resources.yaml의
// 테이블별 grants가 따로 막는다. 의도적 설계이며 이 태스크의 스코프다.
//
// `Record<QueryOperation, ...>`로 두면 schema.ts의 queryOperationSchema에 새 오퍼레이션을
// 추가하는 순간 이 객체가 그 키를 빠뜨려 `npm run typecheck`가 컴파일 타임에 실패한다 —
// "opa check도 테스트도 통과하는데 절대 매치되지 않는 규칙"을 막는 구조적 방어다(Task 12
// 리뷰 I-2). 단, 새 오퍼레이션을 아무 모양으로나 채우기만 하면 되는 게 아니다 — 실제 리소스
// 모양이 다르면(예: ShowTables) 이 맵과 아래 CATALOG_GUARD_PATH를 함께 새로 만들어야 한다.
// Entry gates: needed by any query, they list nothing by themselves (see `browses` below).
const GATE_OPERATIONS: ReadonlySet<QueryOperation> = new Set(["ExecuteQuery", "AccessCatalog", "FilterCatalogs"]);

type ResourceShape = "none" | "catalog" | "schema" | "table" | "catalogSessionProperty";

const OPERATION_RESOURCE_SHAPE: Record<QueryOperation, ResourceShape> = {
  ExecuteQuery: "none", // :119 — 리소스 인자 없음
  AccessCatalog: "catalog", // :169-176
  ShowSchemas: "catalog", // :259-266
  FilterCatalogs: "catalog", // :199-206
  ShowTables: "schema", // :344-350
  FilterSchemas: "schema", // :269-277
  ShowFunctions: "schema", // :638-645
  ShowColumns: "table", // :367-370
  ShowCreateTable: "table", // :290-293
  FilterTables: "table", // :354-364
  FilterColumns: "table", // 라이브 OPA 결정 로그 캡처로 확인 — ShowColumns/FilterTables와 동일 모양
  SetCatalogSessionProperty: "catalogSessionProperty", // :550-557
};

// 모양별로 카탈로그명이 실리는 JSON 경로. Record라 새 모양을 추가하면서 여기 채우지 않으면
// 타입체크가 즉시 실패한다 — I-2와 동일한 구조적 방어를 경로 테이블에도 적용한 것.
const CATALOG_GUARD_PATH: Record<Exclude<ResourceShape, "none">, string> = {
  catalog: "input.action.resource.catalog.name",
  schema: "input.action.resource.schema.catalogName",
  table: "input.action.resource.table.catalogName",
  catalogSessionProperty: "input.action.resource.catalogSessionProperty.catalogName",
};

// 수정 라운드 2: 주석은 코드처럼 이스케이프되지 않는다 — 값에 개행이 섞이면 주석이
// 조기 종료되고 다음 줄이 실행 가능한 Rego 코드가 된다(검증을 우회해 compileRego를
// 직접 호출하는 경로에서 실제 위협). 선언에서 온 값이 주석에 들어가는 모든 지점에서 적용한다.
function sanitizeComment(value: string): string {
  return value.replace(/[\r\n]+/g, " ");
}

/** 리소스 문자열 "schema.table" → { schema, table } */
function splitResource(resource: string): { schema: string; table: string } {
  const idx = resource.lastIndexOf(".");
  if (idx < 0) throw new Error(`리소스는 'schema.table' 형식이어야 한다: ${resource}`);
  return { schema: resource.slice(0, idx), table: resource.slice(idx + 1) };
}

/**
 * 선언 → Trino OPA용 Rego.
 * allow-by-role만 생성한다(§5.3-3). 어떤 롤에도 허용되지 않으면 기본 거부다.
 */
export function compileRego(d: Declaration): string {
  const lines: string[] = [
    "# 자동 생성 — 직접 수정하지 말 것. 원천: policies/*.yaml",
    "package trino",
    "",
    "import rego.v1",
    "",
    "default allow := false",
    "",
    "# 요청자의 그룹 (Trino OPA 입력의 실제 경로 — 라이브 실측: identity 키는 groups/user 뿐)",
    "groups := object.get(input, [\"context\", \"identity\", \"groups\"], [])",
    "",
  ];

  // 리소스·롤을 이름순으로 돌아 결정론적 출력을 만든다
  const resources = d.resources.filter((r) => (r.engine ?? "trino") === "trino").sort((a, b) => cmp(a.resource, b.resource));

  for (const res of resources) {
    const { schema, table } = splitResource(res.resource);
    const resourceComment = sanitizeComment(res.resource);

    // 수정 라운드 1 — 이슈 1: 이 리소스에서 allowUnmasked: true를 가진 그랜트의 실효 보유자
    // (상속 확장 포함). Keycloak은 토큰 발급 시 상속을 이미 확장하므로 engineer의 토큰은
    // analysts를 그대로 포함한다 — allow와 같은 holdersOf 확장을 써야 한다.
    // 이 집합에 속한 요청자는 이 리소스의 다른 그랜트가 만드는 컬럼 마스킹·행 필터에서 제외된다.
    const unmaskedGroups = [
      ...new Set(
        res.grants
          .filter((g) => g.allowUnmasked === true)
          .flatMap((g) => g.roles.flatMap((r) => holdersOf(d, r))),
      ),
    ].sort(cmp);

    for (const grant of [...res.grants].sort((a, b) => cmp(a.roles.join(), b.roles.join()))) {
      const effective = [...new Set(grant.roles.flatMap((r) => holdersOf(d, r)))].sort(cmp);

      // 수정 라운드 5: 라운드 4는 가드 "집합"에서 자신의 holdersOf를 뺐지만, 가드 자체는
      // 여전히 "토큰에 이 문자열이 하나라도 있으면 거부"라서 서로 다른 두 opted-out
      // 그랜트를 모두 상속한 롤(예: g1·g2 둘 다 상속하는 multi)은 g1 자신의 마스킹을
      // 렌더링할 때도 자기 토큰에 들어있는 g2(g1과 무관한 다른 그랜트의 opt-out 마커)
      // 때문에 걸러졌다 — "이 토큰 멤버가 이 규칙을 막는가"와 "이 토큰 멤버는 이 규칙과
      // 무관한 다른 롤일 뿐인가"를 가드가 구분하지 못했기 때문이다.
      //
      // 그랜트 단위로 다시 정의한다: allowUnmasked 그랜트는 자신의 마스킹/필터에 가드를
      // 아예 달지 않는다 — 직접이든 상속이든 이 그랜트를 보유한 사람은 항상 이 마스킹을
      // 받는다(role-membership 검사 `g in {grant.roles}` 자체가 Keycloak의 컴포지트
      // 토큰 확장 덕분에 상속까지 이미 커버한다). allowUnmasked가 아닌 그랜트(= 다른
      // 그랜트의 마스킹)만 unmaskedGroups 전체로 가드를 건다 — 제외 집합 연산이 아예
      // 없으므로 이 리소스의 다른 opted-out 그랜트가 토큰에 남긴 흔적과 뒤섞일 여지가
      // 없다.
      const unmaskedGuard =
        grant.allowUnmasked !== true && unmaskedGroups.length > 0
          ? `\tevery ug in groups { not ug in {${unmaskedGroups.map((r) => JSON.stringify(r)).join(", ")}} }`
          : null;

      for (const priv of [...grant.privileges].sort(cmp)) {
        lines.push(
          `# ${resourceComment} — ${priv} (${effective.map(sanitizeComment).join(", ")})`,
          "allow if {",
          `\tinput.action.operation == "${operationOf(priv)}"`,
          `\tinput.action.resource.table.catalogName == ${JSON.stringify(DEPLOYED_CATALOG)}`,
          `\tinput.action.resource.table.schemaName == ${JSON.stringify(schema)}`,
          `\tinput.action.resource.table.tableName == ${JSON.stringify(table)}`,
          `\tsome g in groups`,
          `\tg in {${effective.map((r) => JSON.stringify(r)).join(", ")}}`,
          "}",
          "",
        );
      }

      if (grant.rowFilter) {
        const body = [
          `\tinput.action.resource.table.catalogName == ${JSON.stringify(DEPLOYED_CATALOG)}`,
          `\tinput.action.resource.table.schemaName == ${JSON.stringify(schema)}`,
          `\tinput.action.resource.table.tableName == ${JSON.stringify(table)}`,
          `\tsome g in groups`,
          `\tg in {${grant.roles.map((r) => JSON.stringify(r)).join(", ")}}`,
          ...(unmaskedGuard ? [unmaskedGuard] : []),
        ];
        lines.push(
          `# ${resourceComment} — 행 필터`,
          "rowFilters contains {\"expression\": " + JSON.stringify(grant.rowFilter) + "} if {",
          ...body,
          "}",
          "",
        );
      }

      for (const [col, kind] of Object.entries(grant.columnMask ?? {}).sort()) {
        const body = [
          `\tinput.action.resource.column.catalogName == ${JSON.stringify(DEPLOYED_CATALOG)}`,
          `\tinput.action.resource.column.schemaName == ${JSON.stringify(schema)}`,
          `\tinput.action.resource.column.tableName == ${JSON.stringify(table)}`,
          `\tinput.action.resource.column.columnName == ${JSON.stringify(col)}`,
          `\tsome g in groups`,
          `\tg in {${grant.roles.map((r) => JSON.stringify(r)).join(", ")}}`,
          ...(unmaskedGuard ? [unmaskedGuard] : []),
        ];
        lines.push(
          `# ${resourceComment}.${sanitizeComment(col)} — 마스킹(${kind})`,
          "columnMask := {\"expression\": " + JSON.stringify(MASK_EXPR[kind](col)) + "} if {",
          ...body,
          "}",
          "",
        );
      }
    }
  }

  // Task 12: 카탈로그·쿼리 레벨 오퍼레이션(ExecuteQuery/AccessCatalog/ShowSchemas).
  // 실측 근거 없음(클러스터 중단으로 opa.log-requests 캡처 불가) — Trino 공개 SPI
  // 시그니처를 근거로 한 추정이다: checkCanExecuteQuery(identity)는 리소스 인자를
  // 받지 않으므로 ExecuteQuery는 리소스 가드 없이 identity(=groups)만으로 평가한다고
  // 가정했고, checkCanAccessCatalog/checkCanShowSchemas는 카탈로그명을 받으므로
  // input.action.resource.catalog.name으로 실린다고 가정했다. 공식 문서
  // (trino.io/docs/current/security/opa-access-control.html)에는 이 세 오퍼레이션의
  // 요청 예시가 전혀 없어 이 가정을 문서로 확인하지 못했다 — 라이브 캡처로 검증 전까지
  // 미확정으로 취급할 것.
  const catalogGrants = [...(d.catalogGrants ?? [])].sort((a, b) => cmp(a.catalog, b.catalog));
  // D-DQC-2 (ADR-0015): the implicit metadata rules below serve browsing. An entry with only entry gates
  // (GATE_OPERATIONS) lets a role run a query on tables granted elsewhere, so it gets no metadata rule.
  // Cost: metadata depends on the other operations of the entry; escape hatch: declare a Show*/Filter* operation.
  const browses = (g: CatalogGrant) => g.operations.some((op) => !GATE_OPERATIONS.has(op));
  const metadataCovered = new Set<string>(); // `<catalog>\0<role>` that already has the system metadata rules
  for (const g of catalogGrants) {
    if (!browses(g) || !g.operations.includes("AccessCatalog")) continue;
    for (const r of g.roles.flatMap((role) => holdersOf(d, role))) metadataCovered.add(`${g.catalog}\0${r}`);
  }
  const accessHolders = (catalog: string) => new Set(catalogGrants
    .filter((g) => g.catalog === catalog && g.operations.includes("AccessCatalog"))
    .flatMap((g) => g.roles.flatMap((r) => holdersOf(d, r))));
  for (const cg of catalogGrants) {
    const effective = [...new Set(cg.roles.flatMap((r) => holdersOf(d, r)))].sort(cmp);
    const catalogComment = sanitizeComment(cg.catalog);
    // 수정 라운드 1(Task 12 리뷰 I-1 부수): validateDeclaration이 UNKNOWN_ROLE로 이미 막지만,
    // compileRego는 검증을 거치지 않고 직접 호출될 수도 있다(이스케이프 테스트 등). 그 경로에서
    // roles가 전부 알 수 없는 롤이면 effective가 비어 `# 카탈로그 x — ExecuteQuery ()`처럼
    // 조용히 빈 주석이 나갔다 — 원인을 알 수 있게 명시한다.
    const effectiveComment = effective.length > 0 ? effective.map(sanitizeComment).join(", ") : "알 수 없는 롤 — 검증 우회";

    for (const op of [...cg.operations].sort(cmp)) {
      const shape = OPERATION_RESOURCE_SHAPE[op];
      const resourceGuard =
        shape === "none" ? [] : [`\t${CATALOG_GUARD_PATH[shape]} == ${JSON.stringify(cg.catalog)}`];
      lines.push(
        `# 카탈로그 ${catalogComment} — ${op} (${effectiveComment})`,
        "allow if {",
        `\tinput.action.operation == ${JSON.stringify(op)}`,
        ...resourceGuard,
        `\tsome g in groups`,
        `\tg in {${effective.map((r) => JSON.stringify(r)).join(", ")}}`,
        "}",
        "",
      );
    }

    // Task 14 라이브 실측 결함: SHOW TABLES/SHOW COLUMNS 등은 OPA에 ShowTables/ShowColumns
    // 오퍼레이션으로만 오지 않는다 — Trino가 그 SQL을 information_schema에 대한 실제
    // SelectFromColumns 쿼리로도 풀어(예: SHOW TABLES → information_schema.tables 스캔),
    // 별도 권한 검사를 추가로 거친다(실측: catalogGrants로 ShowTables는 허용해도
    // "Access Denied: Cannot select from columns [table_schema, table_name] in table or
    // view iceberg.information_schema.tables"로 거부됨). information_schema는 카탈로그가
    // 항상 자동 제공하는 시스템 스키마라 declarative 선언 대상이 아니므로, 이 카탈로그에
    // 이미 브라우징 권한(catalogGrants)이 있는 롤에는 그 카탈로그의 information_schema
    // SELECT도 함께 부여한다 — 별도 선언 없이 일관되게 동작하게 하는 고정 규칙이다.
    if (!browses(cg)) continue;
    lines.push(
      `# 카탈로그 ${catalogComment} — information_schema SELECT (${effectiveComment}, SHOW TABLES/COLUMNS 등이 내부적으로 요구)`,
      "allow if {",
      `\tinput.action.operation == "SelectFromColumns"`,
      `\tinput.action.resource.table.catalogName == ${JSON.stringify(cg.catalog)}`,
      `\tinput.action.resource.table.schemaName == "information_schema"`,
      `\tsome g in groups`,
      `\tg in {${effective.map((r) => JSON.stringify(r)).join(", ")}}`,
      "}",
      "",
    );

    // Task 14 라이브 실측 결함 후속: Superset dashboard-import가
    // iceberg.lake.events_enriched를 POST /api/v1/dataset/으로 검증할 때 SQLAlchemy Trino
    // dialect가 system.metadata.table_comments 및 system.jdbc.*를 조회한다. 캡처한 OPA 결정에서
    // trino-svc(groups: [analysts])의 AccessCatalog(system)가 false여서 Superset은 실제 원인인
    // "Access Denied: Cannot access catalog system"을 표면의 "Table ... could not be found"로
    // 바꿔 보고했다. system은 Trino 내장 읽기 전용 카탈로그이므로 DEPLOYED_CATALOG 선언 검증에
    // 넣지 않는다. 대신 원 카탈로그의 AccessCatalog를 가진 실효 롤에만 필요한 메타데이터 경로를
    // 고정 허용한다. system.runtime은 쿼리·노드를 노출하므로 절대 카탈로그 전체를 열지 않는다.
    const access = accessHolders(cg.catalog);
    const metadataRoles = cg.operations.includes("AccessCatalog")
      ? effective
      : effective.filter((r) => access.has(r) && !metadataCovered.has(`${cg.catalog}\0${r}`));
    for (const r of metadataRoles) metadataCovered.add(`${cg.catalog}\0${r}`);
    if (metadataRoles.length > 0) {
      lines.push(...compileSystemMetadata(metadataRoles, metadataRoles.map(sanitizeComment).join(", ")));
    }
  }

  // Kept with the catalog-level rules so schema/procedure additions still only append.
  lines.push(...compileQueryOwnerGrants(d));

  // D-DBT-13: dbt-trino lists system.metadata.materialized_views even for scoped roles.
  // Cost: fixed metadata access per new effective role; escape hatch: explicit metadata grants.
  // Keep catalog-grant output byte-identical and add only roles it does not already cover.
  const catalogMetadataRoles = new Set([...metadataCovered].map((key) => key.slice(key.indexOf("\0") + 1)));
  const schemaMetadataRoles = [...new Set((d.schemaGrants ?? [])
    .flatMap((g) => g.roles.flatMap((r) => holdersOf(d, r))))]
    .filter((r) => !catalogMetadataRoles.has(r)).sort(cmp);
  if (schemaMetadataRoles.length > 0) {
    lines.push(...compileSystemMetadata(schemaMetadataRoles, schemaMetadataRoles.map(sanitizeComment).join(", ")));
  }

  return lines.join("\n") + compileSchemaGrants(d) + compileProcedureGrants(d);
}

function operationOf(priv: string): string {
  switch (priv) {
    case "select":
      return "SelectFromColumns";
    case "insert":
      return "InsertIntoTable";
    case "update":
      return "UpdateTableColumns";
    case "delete":
      return "DeleteFromTable";
    default:
      throw new Error(`알 수 없는 privilege: ${priv}`);
  }
}
