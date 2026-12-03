import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type {
  Alert,
  AlertHeartbeat,
  AlertSeverity,
  DataAsset,
  DataAssetDetail,
  DataAssetKind,
  DecisionRecord,
  Event,
  Pipeline,
  PolicyProjection,
  QueryContext,
  QueryHistoryEntry,
  Resource,
  Service,
  SsoResponse,
} from '@beluga-manager/domain-api/schema';
import { useApiBaseUrl } from '../config/ConfigContext';
import { apiGet } from './client';
import {
  cancelSsoChange,
  getSsoChangeContract,
  listOpenSsoChanges,
  previewSsoChange,
  submitSsoChange,
} from './ssoChanges';
import type { DomainApiHealthResponse, ListEnvelope, Me, SsoChangeDraft } from './types';

// 이 콘솔이 다루는 서비스/파이프라인 개수는 작아서(스텁 데이터 기준 한 자릿수) 페이지네이션
// UI 없이 큰 pageSize로 한 번에 받는다 -- 서버 쪽 페이지네이션 자체(#43)를 무시하는 것은
// 아니고, 그 UI를 이 태스크 범위에 넣지 않은 것뿐이다.
const LIST_PAGE_SIZE = 100;

// LIST_PAGE_SIZE는 서버 pageSize 상한(schema/query.ts의 max(100))과 같다 -- 그 이상
// 항목이 있으면 이 hook들은 나머지를 조용히 드롭한다(issue #43 finding #5). 여기서
// pageSize UI를 새로 설계하지는 않고, 그 사실이 최소한 콘솔에는 보이도록 한다.
export function warnIfTruncated(resourceName: string, envelope: Pick<ListEnvelope<unknown>, 'data' | 'meta'>): void {
  if (envelope.meta.total > envelope.data.length) {
    console.warn(
      `[${resourceName}] showing ${envelope.data.length} of ${envelope.meta.total} items -- ` +
        `list is truncated at pageSize=${LIST_PAGE_SIZE} with no pagination UI`,
    );
  }
}

export function useDomainApiHealth() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['domain-api-health'],
    queryFn: () => apiGet<DomainApiHealthResponse>(baseUrl, '/api/v1/health'),
  });
}

export function useMe(enabled = true) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['me'],
    queryFn: () => apiGet<Me>(baseUrl, '/api/v1/me'),
    enabled,
  });
}

export function useServices() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['services'],
    queryFn: async () => {
      const result = await apiGet<ListEnvelope<Service>>(baseUrl, `/api/v1/services?pageSize=${LIST_PAGE_SIZE}`);
      warnIfTruncated('services', result);
      return result;
    },
  });
}

export function usePipelines() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['pipelines'],
    queryFn: async () => {
      const result = await apiGet<ListEnvelope<Pipeline>>(baseUrl, `/api/v1/pipelines?pageSize=${LIST_PAGE_SIZE}`);
      warnIfTruncated('pipelines', result);
      return result;
    },
  });
}

export function useEvents() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['events'],
    queryFn: async () => {
      const result = await apiGet<ListEnvelope<Event>>(baseUrl, `/api/v1/events?pageSize=${LIST_PAGE_SIZE}`);
      warnIfTruncated('events', result);
      return result;
    },
  });
}

// D-MALERT-4: alerts delivered by Alertmanager to the portal. Refreshed every minute while the view is open.
export const ALERTS_REFETCH_MS = 60_000;

export function useAlerts(state: 'active' | 'resolved' | 'all', severity?: AlertSeverity) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['alerts', state, severity ?? ''],
    queryFn: async () => {
      const severityParam = severity ? `&severity=${severity}` : '';
      const result = await apiGet<ListEnvelope<Alert>>(baseUrl, `/api/v1/alerts?pageSize=${LIST_PAGE_SIZE}&state=${state}${severityParam}`);
      warnIfTruncated('alerts', result);
      return result;
    },
    refetchInterval: ALERTS_REFETCH_MS,
  });
}

export function useAlertHeartbeat() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['alerts-heartbeat'],
    queryFn: () => apiGet<AlertHeartbeat>(baseUrl, '/api/v1/alerts/heartbeat'),
    refetchInterval: ALERTS_REFETCH_MS,
  });
}

export function useResources() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['resources'],
    queryFn: async () => {
      const result = await apiGet<ListEnvelope<Resource>>(baseUrl, `/api/v1/resources?pageSize=${LIST_PAGE_SIZE}`);
      warnIfTruncated('resources', result);
      return result;
    },
  });
}

export function useDecisions() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['decisions'],
    queryFn: async () => {
      const result = await apiGet<ListEnvelope<DecisionRecord>>(baseUrl, `/api/v1/decisions?pageSize=${LIST_PAGE_SIZE}`);
      warnIfTruncated('decisions', result);
      return result;
    },
  });
}

export function usePolicies() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['policies'],
    queryFn: async () => {
      const result = await apiGet<ListEnvelope<PolicyProjection>>(baseUrl, `/api/v1/policies?pageSize=${LIST_PAGE_SIZE}`);
      warnIfTruncated('policies', result);
      return result;
    },
  });
}

export function useDataAssets(kind?: DataAssetKind) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: kind ? ['data-assets', kind] : ['data-assets'],
    queryFn: async () => {
      const kindParam = kind ? `&kind=${kind}` : '';
      const result = await apiGet<ListEnvelope<DataAsset>>(
        baseUrl,
        `/api/v1/data-assets?pageSize=${LIST_PAGE_SIZE}${kindParam}`,
      );
      warnIfTruncated('data-assets', result);
      return result;
    },
  });
}

// KPI-style counters (e.g. Overview's catalog-tables card) only need `meta.total`, which the
// server computes from the filtered set *before* pagination -- so a `pageSize=1` request already
// carries the exact count for any `kind`, across every page, without fetching the page of items
// this hook's callers never render. This is what fixes counting a `kind` from `data.length` (only
// the first LIST_PAGE_SIZE page) once total assets exceed that page size.
export function useDataAssetsCount(kind?: DataAssetKind) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['data-assets-count', kind ?? null],
    queryFn: () => {
      const kindParam = kind ? `&kind=${kind}` : '';
      return apiGet<ListEnvelope<DataAsset>>(baseUrl, `/api/v1/data-assets?pageSize=1${kindParam}`);
    },
  });
}

export function useDataAsset(id: string | null | undefined) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['data-asset', id],
    queryFn: async () => {
      if (!id) throw new Error('Data asset id is required');
      return apiGet<DataAssetDetail>(baseUrl, dataAssetPath(id));
    },
    enabled: Boolean(id),
  });
}

// Lazy tree expansion (ADR-0004 Option B): direct children of one node, fetched only once the
// node is expanded (`enabled`).
export const dataAssetChildrenPath = (parentId: string) =>
  `/api/v1/data-assets?parentId=${encodeURIComponent(parentId)}&pageSize=${LIST_PAGE_SIZE}`;

export function useDataAssetChildren(parentId: string, enabled: boolean) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['data-asset-children', parentId],
    queryFn: async () => {
      const result = await apiGet<ListEnvelope<DataAsset>>(baseUrl, dataAssetChildrenPath(parentId));
      warnIfTruncated('data-asset-children', result);
      return result;
    },
    enabled,
  });
}

export const dataAssetPath = (id: string) => `/api/v1/data-assets/${encodeURIComponent(id)}`;
export const queryContextPath = (id: string) => `/api/v1/data-assets/${encodeURIComponent(id)}/query-context`;

export function useQueryContext(id: string | null | undefined) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['query-context', id],
    queryFn: async () => {
      if (!id) throw new Error('Data asset id is required');
      return apiGet<QueryContext>(baseUrl, queryContextPath(id));
    },
    enabled: Boolean(id),
  });
}

export const queryHistoryPath = (page: number, pageSize: number) =>
  `/api/v1/query-history?page=${page}&pageSize=${pageSize}`;

export function useQueryHistory(page = 1, pageSize = 20) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['query-history', page, pageSize],
    queryFn: async () => {
      return apiGet<ListEnvelope<QueryHistoryEntry>>(baseUrl, queryHistoryPath(page, pageSize));
    },
    retry: false,
  });
}

export const ssoPath = () => '/api/v1/sso';

export function useSsoConfig() {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['sso-config'],
    queryFn: () => apiGet<SsoResponse>(baseUrl, ssoPath()),
  });
}


// D-MSSO-13: no webhooks; the open-request banner polls. react-query clears the interval when the last
// observer unmounts, so polling lives exactly as long as the SSO view. Admin-only routes: `enabled` keeps
// non-admins from calling them at all.
export const SSO_OPEN_POLL_MS = 30_000;
const SSO_OPEN_KEY = ['sso-change-open'];

export function useSsoChangeContract(enabled: boolean) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: ['sso-change-contract'],
    queryFn: () => getSsoChangeContract(baseUrl),
    enabled,
    retry: false,
  });
}

export function useOpenSsoChanges(enabled: boolean) {
  const baseUrl = useApiBaseUrl();
  return useQuery({
    queryKey: SSO_OPEN_KEY,
    queryFn: () => listOpenSsoChanges(baseUrl),
    enabled,
    retry: false,
    refetchInterval: SSO_OPEN_POLL_MS,
  });
}

export function usePreviewSsoChange() {
  const baseUrl = useApiBaseUrl();
  return useMutation({ mutationFn: (draft: SsoChangeDraft) => previewSsoChange(baseUrl, draft) });
}

export function useSubmitSsoChange() {
  const baseUrl = useApiBaseUrl();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (v: { draft: SsoChangeDraft; baseBlobSha: string; idempotencyKey: string }) =>
      submitSsoChange(baseUrl, v.draft, v.baseBlobSha, v.idempotencyKey),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: SSO_OPEN_KEY }),
  });
}

export function useCancelSsoChange() {
  const baseUrl = useApiBaseUrl();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; reason?: string }) => cancelSsoChange(baseUrl, v.id, v.reason),
    // Also on failure: a 409 means the stage moved, so the banner should refresh either way.
    onSettled: () => queryClient.invalidateQueries({ queryKey: SSO_OPEN_KEY }),
  });
}
