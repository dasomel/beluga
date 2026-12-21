import { expect, test, vi } from "vitest";
import { createApp } from "../src/app.js";
import { ServiceAdapterRegistry } from "../src/adapters/registry.js";
import { createStubAdapter } from "../src/adapters/stubAdapter.js";
import { errorResponseSchema, listResponseSchema } from "../src/schema/envelope.js";
import {
  capabilityCategorySchema,
  serviceSchema,
  type CapabilityCategory,
  type ServiceType,
} from "../src/schema/service.js";
import { services } from "../src/stub-data/services.js";

const serviceListResponseSchema = listResponseSchema(serviceSchema, "ServiceListResponseTest");

test("GET /api/v1/services는 스키마와 정확히 일치하는 목록 envelope을 반환한다", async () => {
  const app = createApp();
  const res = await app.request("/api/v1/services");

  expect(res.status).toBe(200);
  const body = serviceListResponseSchema.parse(await res.json());
  expect(body.meta.total).toBe(services.length);
});

test("GET /api/v1/services/{id}는 단일 서비스를 스키마 그대로 반환한다", async () => {
  const app = createApp();
  const res = await app.request("/api/v1/services/svc-trino");

  expect(res.status).toBe(200);
  const body = serviceSchema.parse(await res.json());
  expect(body.id).toBe("svc-trino");
});

test("GET /api/v1/services/{id}는 존재하지 않는 id에 대해 일관된 404 모양을 반환한다", async () => {
  const app = createApp();
  const res = await app.request("/api/v1/services/does-not-exist");

  expect(res.status).toBe(404);
  const body = errorResponseSchema.parse(await res.json());
  expect(body.error.code).toBe("NOT_FOUND");
});

test("page/pageSize가 실제로 stub 데이터를 슬라이스한다", async () => {
  const app = createApp();
  const page1 = serviceListResponseSchema.parse(await (await app.request("/api/v1/services?page=1&pageSize=2")).json());
  const page2 = serviceListResponseSchema.parse(await (await app.request("/api/v1/services?page=2&pageSize=2")).json());

  expect(page1.data).toHaveLength(2);
  expect(page2.data).toHaveLength(2);
  expect(page1.meta).toEqual({ total: services.length, page: 1, pageSize: 2 });
  expect(page2.meta).toEqual({ total: services.length, page: 2, pageSize: 2 });

  const idsPage1 = page1.data.map((svc) => svc.id);
  const idsPage2 = page2.data.map((svc) => svc.id);
  expect(idsPage1).not.toEqual(idsPage2);
});

test("?type= 필터는 해당 type의 서비스만 남긴다", async () => {
  const app = createApp();
  const res = await app.request("/api/v1/services?type=kafka");
  const body = serviceListResponseSchema.parse(await res.json());

  expect(body.data.length).toBeGreaterThan(0);
  expect(body.data.every((svc) => svc.type === "kafka")).toBe(true);
});

test("?type=superset 필터는 Superset 서비스만 남긴다", async () => {
  const app = createApp();
  const res = await app.request("/api/v1/services?type=superset");
  const body = serviceListResponseSchema.parse(await res.json());

  expect(body.data.length).toBeGreaterThan(0);
  expect(body.data.every((svc) => svc.type === "superset")).toBe(true);
});

test("degraded인 stub 항목이 있으면 warnings가 나타난다", async () => {
  const app = createApp();
  // svc-kafka는 stub-data/services.ts에서 status: "degraded"로 고정되어 있다.
  const res = await app.request("/api/v1/services?type=kafka");
  const body = serviceListResponseSchema.parse(await res.json());

  expect(body.warnings).toEqual([{ code: "DEGRADED", message: "Kafka status is degraded", serviceId: "svc-kafka" }]);
});

test("모두 healthy인 필터 결과에는 warnings 키가 없다", async () => {
  const app = createApp();
  const res = await app.request("/api/v1/services?status=healthy");
  const body = serviceListResponseSchema.parse(await res.json());

  expect(body.data.length).toBeGreaterThan(0);
  expect(body.data.every((svc) => svc.status === "healthy")).toBe(true);
  expect(body.warnings).toBeUndefined();
});

// 이슈 #37: capabilities(operation-level)와 별도로, 상위 Platform Capability
// 분류(capabilityCategories)가 closed enum으로 실제로 검증되는지 확인한다.
test("capabilityCategorySchema는 8개 정의된 카테고리를 모두 허용한다", () => {
  const categories = ["streaming", "processing", "lakehouse", "query", "bi", "orchestration", "storage", "observability"];

  for (const category of categories) {
    expect(capabilityCategorySchema.safeParse(category).success).toBe(true);
  }
});

test("capabilityCategorySchema는 정의되지 않은 카테고리를 거부한다", () => {
  const result = capabilityCategorySchema.safeParse("networking");

  expect(result.success).toBe(false);
});

test("serviceSchema는 알 수 없는 capabilityCategories 값을 가진 service를 거부한다", () => {
  const invalidService = {
    ...services[0],
    capabilityCategories: ["not-a-real-category"],
  };

  expect(serviceSchema.safeParse(invalidService).success).toBe(false);
});

test("serviceSchema는 구형 Service 입력의 capabilityCategories를 빈 배열로 기본 설정한다", () => {
  const service = services.find((candidate) => candidate.type === "trino");
  if (!service) {
    throw new Error("Trino stub service is required for the legacy payload regression test");
  }
  const { capabilityCategories: _capabilityCategories, ...legacyService } = service;

  expect(serviceSchema.parse(legacyService).capabilityCategories).toEqual([]);
});

test("serviceSchema는 구형 Service 입력에 새 workload 필드 기본값을 적용한다", () => {
  const service = services.find((candidate) => candidate.type === "trino");
  if (!service) {
    throw new Error("Trino stub service is required for the legacy payload regression test");
  }
  const { namespace: _namespace, workloadRef: _workloadRef, keyMetrics: _keyMetrics, ...legacyService } = service;

  expect(serviceSchema.parse(legacyService)).toMatchObject({ namespace: null, workloadRef: null, keyMetrics: [] });
});

// D2: operation 문자열에서 분류를 런타임에 추론하지 않는다. 애매한 operation 이름에
// 결합하지 않으면서, 사람이 검토한 type별 기대 분류로 stub의 명시 필드 드리프트를 막는다.
const expectedCapabilityCategoriesByType = {
  trino: ["query"],
  airflow: ["orchestration"],
  iceberg: ["lakehouse"],
  kafka: ["streaming"],
  flink: ["processing"],
  superset: ["bi"],
  kubernetes: [],
  observability: ["observability"],
} as const satisfies Record<ServiceType, readonly CapabilityCategory[]>;

test("stub service의 capabilityCategories는 type별 검토된 Platform Capability와 일치한다", () => {
  for (const svc of services) {
    expect(svc.capabilityCategories).toEqual(expectedCapabilityCategoriesByType[svc.type]);
  }
});

const expectedWorkloadDetailsByType = {
  trino: { namespace: "data-platform", workloadRef: null, keyMetrics: [] },
  airflow: { namespace: null, workloadRef: null, keyMetrics: [] },
  iceberg: { namespace: "data-platform", workloadRef: null, keyMetrics: [] },
  kafka: { namespace: null, workloadRef: null, keyMetrics: [] },
  flink: {
    namespace: "data-platform",
    workloadRef: "flink-cluster",
    keyMetrics: [
      { name: "CPU", value: "850", unit: "m" },
      { name: "Memory", value: "2", unit: "Gi" },
    ],
  },
  superset: { namespace: null, workloadRef: null, keyMetrics: [] },
  kubernetes: { namespace: null, workloadRef: null, keyMetrics: [] },
  observability: { namespace: null, workloadRef: null, keyMetrics: [] },
} as const satisfies Record<ServiceType, { namespace: string | null; workloadRef: string | null; keyMetrics: readonly unknown[] }>;

test("stub service의 namespace/workload/keyMetrics는 type별 검토된 fixture 값과 일치한다", () => {
  for (const svc of services) {
    expect({ namespace: svc.namespace, workloadRef: svc.workloadRef, keyMetrics: svc.keyMetrics })
      .toEqual(expectedWorkloadDetailsByType[svc.type]);
  }
});

test("#258: 모든 서비스는 Compatibility keyMetric을 마지막에 하나 싣고, 고정 버전 fixture는 supported다", async () => {
  const body = serviceListResponseSchema.parse(await (await createApp().request("/api/v1/services?pageSize=100")).json());

  for (const svc of body.data) {
    const fixture = services.find((candidate) => candidate.id === svc.id)!;
    expect(svc.status).toBe(fixture.status);
    expect(svc.capabilities).toEqual(fixture.capabilities);
    expect(svc.keyMetrics.filter((metric) => metric.name === "Compatibility")).toHaveLength(1);
    expect(svc.keyMetrics.at(-1)).toEqual({ name: "Compatibility", value: fixture.version === null ? "unknown" : "supported", unit: null });
  }
});

test("#258: 어댑터가 실패한 서비스는 route에서도 Compatibility unknown이다", async () => {
  const log = vi.spyOn(console, "error").mockImplementation(() => {});
  try {
    const adapters = services.map(createStubAdapter).map((adapter) => adapter.id === "svc-kafka"
      ? { ...adapter, getVersion: async () => { throw new Error("boom"); } } : adapter);
    const res = await createApp(new ServiceAdapterRegistry(adapters)).request("/api/v1/services/svc-kafka");
    const body = serviceSchema.parse(await res.json());
    expect(body.status).toBe("unknown");
    expect(body.keyMetrics).toEqual([{ name: "Compatibility", value: "unknown", unit: null }]);
  } finally {
    log.mockRestore();
  }
});
