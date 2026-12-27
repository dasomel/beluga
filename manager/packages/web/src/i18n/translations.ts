export type Locale = 'ko-KR' | 'en-US';

export interface Translations {
  appName: string;
  tagline: string;
  nav: {
    overview: string;
    services: string;
    pipelines: string;
    architecture: string;
    operations: string;
    dataCatalog: string;
    query: string;
    policy: string;
    sso: string;
    alerts: string;
  };
  overview: {
    title: string;
    subtitle: string;
    totalServices: string;
    activePipelines: string;
    catalogTables: string;
    catalogTablesCaption: string;
    catalogTablesUnavailable: string;
    activeWorkloads: string;
    resourceSummary: string;
    resourceUsageCaption: string;
    resourcesUnavailable: string;
    viewResources: string;
    clusterHealth: string;
    quickLaunch: string;
    pipelineFlow: string;
    recentEvents: string;
    systemAlerts: string;
    viewTopology: string;
    viewServices: string;
    viewArchitecture: string;
    viewAllInOperations: string;
    emptyEvents: string;
    quickLaunchSubtitle: string;
    securityTitle: string;
    securitySubtitle: string;
    identityProvider: string;
    authzEngine: string;
    gatewayBoundary: string;
    managePolicies: string;
  };
  services: {
    title: string;
    subtitle: string;
    searchPlaceholder: string;
    emptyState: string;
    filterAll: string;
    columns: {
      name: string;
      category: string;
      status: string;
      version: string;
      endpoint: string;
      actions: string;
    };
    openUi: string;
    statusHealthy: string;
    statusDegraded: string;
    statusStopped: string;
    internalOnly: string;
    capabilityCategories: Record<'streaming' | 'processing' | 'lakehouse' | 'query' | 'bi' | 'orchestration' | 'storage' | 'observability', string>;
    namespaceLabel: string;
    workloadLabel: string;
    keyMetricsLabel: string;
  };
  pipelines: {
    title: string;
    subtitle: string;
    topologyTitle: string;
    source: string;
    ingest: string;
    processing: string;
    lakehouse: string;
    queryServing: string;
    jobState: string;
    throughput: string;
    recordsSec: string;
    stagesLabel: string;
    correlationLabel: string;
    confidenceLabel: string;
    lastUpdatedLabel: string;
    noStageDetail: string;
    notFound: string;
    jobsLabel: string;
    noJobs: string;
    lastRunLabel: string;
    noRuns: string;
    failureReasonLabel: string;
    relatedResourcesLabel: string;
    jobKinds: Record<'flink' | 'airflow' | 'cdc', string>;
    runResults: Record<'running' | 'succeeded' | 'failed' | 'unknown', string>;
    correlationLinksLabel: string;
    noCorrelationLinks: string;
    lowConfidence: string;
    evidenceLabel: string;
    correlationMethods: Record<'declared-label' | 'name-convention' | 'ambiguous-name-convention', string>;
    correlationKinds: Record<'kafka-topic' | 'flink-job' | 'iceberg-table' | 'trino-catalog' | 'airflow-dag', string>;
    correlationRelations: Record<'topic-feeds-job' | 'job-writes-table' | 'table-served-by-catalog' | 'dag-triggers-job', string>;
    correlationGraphTitle: string;
  };
  architecture: {
    title: string;
    subtitle: string;
    dataPipelineTopology: string;
    infrastructureTopology: string;
    infrastructureHint: string;
    infrastructureEmpty: string;
    resourceDetailTitle: string;
    openResource: string;
    clickNodeHint: string;
    stageDetailTitle: string;
    serviceIdLabel: string;
    detailLabel: string;
    closeLabel: string;
    openService: string;
    openPipeline: string;
    currentComposition: string;
    compositionHint: string;
    compositionLegend: string;
    compositionSummaryLabel: string;
    compositionUnobserved: string;
    compositionNotReported: string;
    compositionWorkloads: string;
    compositionSourceLabel: string;
    compositionSources: Record<'service' | 'resources' | 'missing' | 'unobserved', string>;
    compositionFlowKinds: Record<'data' | 'query' | 'auth', string>;
    compositionFlowLegendLabel: string;
    compositionReads: string;
    compositionLayers: Record<'access' | 'identity' | 'ingest' | 'stream' | 'lake' | 'query' | 'consume' | 'operate', string>;
  };
  operations: {
    title: string;
    subtitle: string;
    eventsTab: string;
    resourcesTab: string;
    logsTab: string;
    comingSoon: string;
    resourcesHint: string;
    logsHint: string;
    deepLinkNote: string;
    emptyState: string;
    relatedServiceLabel: string;
    relatedPipelineLabel: string;
    relatedResourceLabel: string;
    kindLabel: string;
    namespaceLabel: string;
    cpuLabel: string;
    memoryLabel: string;
    viewLogs: string;
    noLogsLink: string;
    relatedEventLabel: string;
    emptyResourcesState: string;
    kindFilterLabel: string;
    allKindsOption: string;
    kindNames: Record<'Namespace' | 'Workload' | 'Pod' | 'Service' | 'Endpoint' | 'Job' | 'PersistentVolumeClaim', string>;
    capacityLabel: string;
    storageClassLabel: string;
    eventSourceLabel: string;
    eventSources: Record<'kubernetes' | 'service' | 'job', string>;
    decisionsTab: string;
    decisionsTitle: string;
    decisionsNotice: string;
    decisionsAdminsOnly: string;
    auditRecordLabel: string;
    advisoryConfidence: string;
    abstained: string;
    decisionLabels: Record<'NORMAL' | 'COMPUTE_BOUND' | 'MEMORY_BOUND' | 'STORAGE_BOUND' | 'NETWORK_BOUND' | 'QUERY_PROBLEM' | 'ESCALATE' | 'ABSTAIN', string>;
    abstainCodes: Record<'NO_TELEMETRY' | 'MISSING_REQUIRED_SIGNAL' | 'STALE_TELEMETRY' | 'ISOLATION_TIMEOUT' | 'ISOLATION_PROVIDER_ERROR' | 'ISOLATION_INVALID_SHAPE' | 'ISOLATION_OVERLOADED', string>;
    providerLabel: string;
    policyLabel: string;
    correlationLabel: string;
    evidenceLabel: string;
    inputsEvaluatedLabel: string;
    emptyEvidenceLabel: string;
    noInputsEvaluatedLabel: string;
    freshLabel: string;
    staleLabel: string;
    emptyDecisionsState: string;
  };
  catalog: {
    title: string;
    subtitle: string;
    catalogs: string;
    schemas: string;
    tables: string;
    columns: string;
    sampleQuery: string;
    format: string;
    location: string;
    type: string;
    lakekeeperCatalog: string;
    treeEmpty: string;
    treeExpand: string;
    treeCollapse: string;
    columnsCount: string;
    snapshots: string;
    columnName: string;
    dataType: string;
    partition: string;
    description: string;
    queryTemplate: string;
    copySql: string;
    copyFailed: string;
    editorAriaLabel: string;
    openInQuery: string;
    lastUpdated: string;
    partitionSpec: string;
    nullable: string;
    notNullable: string;
    emptyState: string;
    governance: string;
    governanceBasis: string;
    governanceMissing: string;
    owner: string;
    steward: string;
    classification: string;
    classificationPii: string;
    classificationInternal: string;
    freshnessTarget: string;
    retention: string;
    lineage: string;
    lineageTable: string;
    lineageTopic: string;
    lineageJob: string;
    declaredColumns: string;
    quality: string;
    qualityBasis: string;
    qualityPass: string;
    qualityFail: string;
    qualityUnknown: string;
    qualityNotRun: string;
    qualityReasonNoTests: string;
    qualityReasonNoRun: string;
    qualityReasonStaleRun: string;
    qualityReasonFutureRun: string;
    qualityReasonTestsNotRun: string;
    qualityReasonUnexpectedTests: string;
    qualityReasonSourceUnavailable: string;
    qualityLastRun: string;
    qualityRevision: string;
    qualityPassedTests: string;
    qualityTest: string;
    qualityResult: string;
    qualityFailedRows: string;
  };
  query: {
    title: string;
    subtitle: string;
    assetLabel: string;
    contextTitle: string;
    trinoTarget: string;
    starterSql: string;
    readOnlyNote: string;
    readOnlyNoteSqlEditor: string;
    rowLimit: string;
    copySql: string;
    copyFailed: string;
    openInSqlEditor: string;
    openTrinoStatus: string;
    trinoStatusHint: string;
    emptyState: string;
    noTableSelected: string;
    historyTitle: string;
    historySubtitle: string;
    historyUnavailable: string;
    historyPrivacyNotice: string;
    historyEmpty: string;
    historyEmptySqlHistory: string;
    historyOwnIdentityNote: string;
    historyOwnIdentitySqlLab: string;
    openSqlHistory: string;
    historyColumns: {
      id: string;
      sql: string;
      state: string;
    };
    readOnlyBadge: string;
    editorAriaLabel: string;
  };
  table: {
    sortBy: string;
    sortStateAscending: string;
    sortStateDescending: string;
    sortStateNone: string;
    columnsVisibility: string;
    showAllColumns: string;
    resetColumns: string;
    rowsCount: string;
    emptyRows: string;
    toggleColumn: string;
    page: string;
    previousPage: string;
    nextPage: string;
  };
  policy: {
    title: string;
    subtitle: string;
    rolesTab: string;
    catalogsTab: string;
    resourcesTab: string;
    compiledRego: string;
    compiledSql: string;
    identitySource: string;
    compilerTitle: string;
    grantedPermissions: string;
    copyCode: string;
    sourceYamlLabel: string;
    compileTargetsSummary: string;
    grantTrinoAllOperations: string;
    grantPostgresCrud: string;
    grantFlinkJobs: string;
    grantTrinoSelectMasked: string;
    grantPostgresSelectOnly: string;
    grantSupersetDashboard: string;
    artefactsTab: string;
    readOnlySection: string;
    mutatingSection: string;
    readOnlyBadge: string;
    mutatingBadge: string;
    noPermissions: string;
    targetLabel: string;
    hashLabel: string;
    linesCount: string;
    metadataSecurityNotice: string;
    copyHash: string;
    includesLabel: string;
    ldapGroupNameLabel: string;
    roleBadge: string;
    emptyState: string;
    compilerVersion: string;
    maskAnnotation: string;
    filterAnnotation: string;
    unmaskedAnnotation: string;
  };
  sso: {
    title: string;
    subtitle: string;
    declaredNoticeTitle: string;
    declaredNoticeDescription: string;
    loadedAtLabel: string;
    realmLabel: string;
    issuerLabel: string;
    issuerHostLabel: string;
    endpointsTitle: string;
    endpointsSubtitle: string;
    endpointHost: string;
    endpointClientId: string;
    protectedPaths: string;
    bypassPaths: string;
    redirectPath: string;
    logoutPath: string;
    noPaths: string;
    notConfiguredTitle: string;
    notConfiguredMessage: string;
    serverDetails: string;
    modeGatewayOidc: string;
    modeAppOidc: string;
    modeNone: string;
    modeExplanationGatewayOidc: string;
    modeExplanationAppOidc: string;
    modeExplanationNone: string;
    visitEndpoint: string;
    noneClientId: string;
    change: {
      edit: string;
      editTitle: string;
      close: string;
      groupsLegend: string;
      requiredHint: string;
      currentUnrestricted: string;
      unrestricted: string;
      writerUnconfigured: string;
      reasonLabel: string;
      reasonPlaceholder: string;
      preview: string;
      previewing: string;
      previewTitle: string;
      beforeLabel: string;
      afterLabel: string;
      sourceCommit: string;
      submit: string;
      submitting: string;
      submitted: string;
      submitInProgress: string;
      submitEnded: string;
      previewStale: string;
      openTitle: string;
      openSubtitle: string;
      endpointLabel: string;
      createdLabel: string;
      openPr: string;
      noPr: string;
      mergedNote: string;
      stageSubmitted: string;
      stagePrOpen: string;
      stageUnknownRecovering: string;
      stageMerged: string;
      stageApplied: string;
      stageRejected: string;
      stageFailed: string;
      cancelRequest: string;
      cancelConfirmTitle: string;
      cancelReasonLabel: string;
      cancelConfirm: string;
      cancelKeep: string;
      cancelling: string;
      serverMessage: string;
      errStaleBase: string;
      errOpenRequestExists: string;
      errGitWriterUnconfigured: string;
      errAuditUnavailable: string;
      errConsumerNotDeployed: string;
      errNoEffectiveChange: string;
      errPatchRejected: string;
      errRequestNotActive: string;
      errGithubUnavailable: string;
      errForbidden: string;
      errIdempotencyMismatch: string;
      errIdempotencyKeyCollision: string;
      errRequestInFlight: string;
      errGeneric: string;
    };
  };
  // ADR-0003: healthy/degraded/stale/unknown/unavailable 상태 어휘를 하나로 정의하고,
  // 색상 하나에만 의존하지 않도록 항상 라벨과 함께 쓴다(components/StatusBadge.tsx).
  status: {
    healthy: string;
    degraded: string;
    stale: string;
    unknown: string;
    unavailable: string;
  };
  // ADR-0003과 동일한 원칙(색상 단독 금지, 아이콘+라벨 병행)을 severity 어휘에도 적용한다 --
  // health status(5-value)와는 다른 별개의 어휘이므로 여기서 독립적으로 정의한다
  // (components/SeverityBadge.tsx).
  // D-MALERT-4: alerts Alertmanager delivered to the portal (Alertmanager stays the authority).
  alerts: {
    title: string;
    subtitle: string;
    authorityNotice: string;
    stateLabel: string;
    stateActive: string;
    stateResolved: string;
    stateAll: string;
    severityFilterLabel: string;
    allSeverities: string;
    severityNames: { critical: string; warning: string; info: string; unknown: string };
    statusFiring: string;
    statusResolved: string;
    startedLabel: string;
    endedLabel: string;
    lastReceivedLabel: string;
    runbookLink: string;
    staleLabel: string;
    emptyState: string;
    unavailable: string;
    heartbeatTitle: string;
    heartbeatOk: string;
    heartbeatStale: string;
    heartbeatNever: string;
    heartbeatLastSeen: string;
  };
  severity: {
    info: string;
    warning: string;
    error: string;
  };
  common: {
    status: string;
    healthy: string;
    degraded: string;
    running: string;
    ready: string;
    version: string;
    endpoint: string;
    refresh: string;
    language: string;
    openInNewTab: string;
    theme: string;
    lightMode: string;
    darkMode: string;
    figmaSpec: string;
    figmaConnected: string;
    loading: string;
    editorLoading: string;
    editorLoadFailed: string;
    retry: string;
    loadError: string;
    errorsCount: string;
    warningsCount: string;
    copied: string;
    themeLight: string;
    themeDark: string;
    cluster: string;
    controlPlane: string;
    gatewayLabel: string;
    targetLabel: string;
  };
  figmaModal: {
    title: string;
    subtitle: string;
    contrastPrinciples: string;
    contrastDescription: string;
    tokensComparison: string;
    contrastVerified: string;
    lightModeTitle: string;
    darkModeTitle: string;
    defaultTag: string;
    layeredTag: string;
    specLabel: string;
    openInFigma: string;
    tokenCanvas: string;
    tokenSurfaceCard: string;
    tokenTextPrimary: string;
    tokenAccentCyan: string;
  };
  auth: {
    loginTitle: string;
    loginDescription: string;
    loginButton: string;
    redirecting: string;
    signingIn: string;
    sessionExpired: string;
    loggedOut: string;
    loginFailed: string;
    loginStateMismatch: string;
    userLabel: string;
    groupsLabel: string;
    noGroups: string;
    logout: string;
    loginDisabled: string;
    loginDisabledHint: string;
    fixtureData: string;
    fixtureDataHint: string;
    forbiddenTitle: string;
    forbiddenDescription: string;
  };
  graph: {
    graphView: string;
    tableView: string;
    nodesTitle: string;
    edgesTitle: string;
    nodeLabel: string;
    typeLabel: string;
    statusLabel: string;
    connectionsLabel: string;
    sourceLabel: string;
    targetLabel: string;
    relationLabel: string;
    confidenceLabel: string;
    keyboardHint: string;
    emptyState: string;
    textAlternative: string;
    viewDetails: string;
    selectedNode: string;
    summary: string;
    edgeLabel: string;
    dataIssuesNotice: string;
  };
}

export const translations: Record<Locale, Translations> = {
  'ko-KR': {
    appName: 'Beluga Manager',
    tagline: '통합 현대적 데이터 플랫폼 컨트롤 플레인',
    nav: {
      overview: '플랫폼 개요',
      services: '서비스 카탈로그',
      pipelines: '파이프라인 토폴로지',
      architecture: '아키텍처',
      operations: '운영 이벤트',
      dataCatalog: '데이터 자산',
      query: '쿼리 워크스페이스',
      policy: '보안 & 정책',
      sso: 'SSO 인증',
      alerts: '플랫폼 경보',
    },
    overview: {
      title: '플랫폼 운영 개요',
      subtitle: 'Beluga Modern Data Platform의 통합 인프라 및 실시간 상태',
      totalServices: '등록된 플랫폼 서비스',
      activePipelines: '활성 데이터 파이프라인',
      catalogTables: 'Iceberg 관리 테이블',
      catalogTablesCaption: '전체 데이터 자산 {count}건',
      catalogTablesUnavailable: '일시적으로 이용할 수 없음',
      activeWorkloads: '활성 워크로드',
      resourceSummary: '모니터링 리소스',
      resourceUsageCaption: '사용량 보고 리소스 {count}개',
      resourcesUnavailable: '리소스 정보를 일시적으로 이용할 수 없음',
      viewResources: 'Operations에서 보기',
      clusterHealth: 'Domain API 상태',
      quickLaunch: '원천 OSS 콘솔 바로가기',
      pipelineFlow: '파이프라인 현황',
      recentEvents: '최근 플랫폼 이벤트',
      systemAlerts: '시스템 알림',
      viewTopology: '상세 토폴로지 보기',
      viewServices: '서비스 카탈로그 보기',
      viewArchitecture: '아키텍처 보기',
      viewAllInOperations: '운영에서 전체 보기',
      emptyEvents: '표시할 최근 이벤트가 없습니다',
      quickLaunchSubtitle: 'APISIX Unified Gateway (Port 80)를 통해 즉시 접근 가능한 OSS 관리 콘솔',
      securityTitle: '플랫폼 보안 & Seam 정합성',
      securitySubtitle: 'Beluga Modern Data Platform의 단일 Identity 원천(Keycloak + OpenLDAP)과 중앙 인가 컴파일러(policyctl)가 동기화 상태를 유지하고 있습니다.',
      identityProvider: '단일 인증 & 역할 원천',
      authzEngine: '중앙 인가 엔진',
      gatewayBoundary: '게이트웨이 경계',
      managePolicies: '보안 및 인가 정책 관리',
    },
    services: {
      title: '서비스 카탈로그',
      subtitle: 'APISIX 게이트웨이 및 Kubernetes에 프로비저닝된 인프라 서비스',
      searchPlaceholder: '서비스 이름, 능력, 태그 검색...',
      emptyState: '검색 조건에 맞는 서비스가 없습니다',
      filterAll: '전체 보기',
      columns: {
        name: '서비스명',
        category: '역할 / 범주',
        status: '상태',
        version: '버전',
        endpoint: '내부 엔드포인트',
        actions: '작업',
      },
      openUi: '콘솔 열기',
      statusHealthy: '정상 작동',
      statusDegraded: '일부 지연',
      statusStopped: '중지됨',
      internalOnly: '내부 전용 (Internal-only)',
      capabilityCategories: {
        streaming: '스트리밍',
        processing: '처리',
        lakehouse: '레이크하우스',
        query: '쿼리',
        bi: 'BI',
        orchestration: '오케스트레이션',
        storage: '스토리지',
        observability: '관측성',
      },
      namespaceLabel: '네임스페이스',
      workloadLabel: '워크로드',
      keyMetricsLabel: '주요 지표',
    },
    pipelines: {
      title: '파이프라인 & 토폴로지',
      subtitle: 'CDC 수집부터 Iceberg 테이블 적재, Trino 서빙까지의 상호연관 흐름',
      topologyTitle: '파이프라인 상관관계 토폴로지',
      source: '원천 트랜잭션 DB (PostgreSQL)',
      ingest: 'CDC 스트리밍 (Debezium + Kafka)',
      processing: '실시간 스트림 처리 (Apache Flink)',
      lakehouse: '오픈 레이크하우스 (Lakekeeper / Iceberg)',
      queryServing: '분산 쿼리 엔진 (Trino)',
      jobState: '작업 상태',
      throughput: '처리량',
      recordsSec: '레코드/초',
      stagesLabel: '스테이지',
      correlationLabel: '상관관계',
      confidenceLabel: '신뢰도',
      lastUpdatedLabel: '최종 갱신',
      noStageDetail: '이상 없음',
      notFound: '참조된 파이프라인을 현재 목록에서 찾을 수 없습니다',
      jobsLabel: '작업 (Job)',
      noJobs: '이 파이프라인에 보고된 작업이 없습니다',
      lastRunLabel: '최근 실행',
      noRuns: '실행 이력 없음',
      failureReasonLabel: '실패 원인',
      relatedResourcesLabel: '관련 리소스',
      jobKinds: { flink: 'Flink 작업', airflow: 'Airflow DAG', cdc: 'CDC 커넥터' },
      runResults: { running: '실행 중', succeeded: '성공', failed: '실패', unknown: '알 수 없음' },
      correlationLinksLabel: '서비스 간 상관관계 링크',
      noCorrelationLinks: '식별된 상관관계 링크가 없습니다',
      lowConfidence: '추정된 링크 (사실 아님)',
      evidenceLabel: '근거',
      correlationMethods: { 'declared-label': '선언됨', 'name-convention': '이름 규약 추정', 'ambiguous-name-convention': '모호한 이름 규약 추정' },
      correlationKinds: { 'kafka-topic': 'Kafka 토픽', 'flink-job': 'Flink 작업', 'iceberg-table': 'Iceberg 테이블', 'trino-catalog': 'Trino 카탈로그', 'airflow-dag': 'Airflow DAG' },
      correlationRelations: { 'topic-feeds-job': '토픽 → 작업 입력', 'job-writes-table': '작업 → 테이블 적재', 'table-served-by-catalog': '테이블 → 카탈로그 서빙', 'dag-triggers-job': 'DAG → 작업 실행' },
      correlationGraphTitle: '파이프라인 상관관계 그래프',
    },
    architecture: {
      title: '아키텍처 토폴로지',
      subtitle: '데이터 파이프라인, 인프라, 현재 구성의 세 관점을 구분하여 시각화합니다',
      dataPipelineTopology: '데이터 파이프라인 토폴로지',
      infrastructureTopology: '인프라 토폴로지',
      infrastructureHint: 'Kubernetes 리소스를 소속 네임스페이스 기준으로만 연결합니다. 워크로드-파드 등 근거 필드가 없는 관계는 그리지 않습니다',
      infrastructureEmpty: '표시할 Kubernetes 리소스가 없습니다',
      resourceDetailTitle: '리소스 상세',
      openResource: 'Operations에서 리소스 열기',
      clickNodeHint: '노드를 클릭하면 상세 정보와 drill-down을 확인할 수 있습니다',
      stageDetailTitle: '스테이지 상세',
      serviceIdLabel: '서비스 ID',
      detailLabel: '상세 메시지',
      closeLabel: '닫기',
      openService: '서비스 카탈로그 열기',
      openPipeline: '파이프라인 {name} 열기',
      currentComposition: '현재 구성',
      compositionHint: '플랫폼 컴포넌트를 데이터 흐름 순서로 배치하고 Manager가 실제로 관측한 상태를 표시합니다. 연결선은 설계상의 흐름(선언)이며 Manager가 관측한 연결이 아닙니다',
      compositionLegend: '점선 화살표 = 설계상 흐름(요청·데이터 방향, 항상 왼쪽에서 오른쪽). Manager가 읽는 대상은 Manager 상세에, Argo CD는 모든 컴포넌트를 배포하므로 선 없이 표시. 상태 = 등록 서비스 또는 Kubernetes 워크로드 실측. 보고 없음 = Manager가 완전히 읽은 네임스페이스에 해당 워크로드가 없음. 상태 없음 = Manager가 읽지 않는 네임스페이스이거나 읽기가 불완전함(경고 참고)',
      compositionSummaryLabel: '상태 출처별 컴포넌트 수',
      compositionUnobserved: 'Manager가 관측하지 않음',
      compositionNotReported: '보고 없음',
      compositionWorkloads: '워크로드',
      compositionSourceLabel: '상태 출처',
      compositionSources: { service: '등록 서비스', resources: 'Kubernetes 워크로드', missing: '보고 없음', unobserved: '관측 안 됨' },
      compositionFlowKinds: { data: '데이터', query: '쿼리', auth: '인증·인가' },
      compositionFlowLegendLabel: '연결선 색상 범례',
      compositionReads: 'Manager 어댑터가 읽는 대상(설계상, 설정된 경우에만 동작)',
      compositionLayers: {
        access: '진입(게이트웨이)',
        identity: '신원·권한',
        ingest: '수집',
        stream: '스트림 처리',
        lake: '레이크하우스',
        query: '쿼리',
        consume: '분석·오케스트레이션·거버넌스',
        operate: '운영·GitOps',
      },
    },
    operations: {
      title: '운영 이벤트',
      subtitle: 'Kubernetes 리소스와 이벤트 타임라인을 확인하고 기존 관측 백엔드의 로그로 이동합니다',
      eventsTab: '이벤트 타임라인',
      resourcesTab: '리소스 (K8s)',
      logsTab: '로그',
      comingSoon: '준비 중',
      resourcesHint: 'Namespace/Workload/Pod/Service/Endpoint/PVC 등 Kubernetes 리소스 표현에는 domain-api 스키마 확장이 필요합니다',
      logsHint: '기존 관측(Observability) 백엔드(Loki 등)로 연결하는 탐색 UX가 될 예정입니다 -- Manager가 별도 로그 저장소를 만들지 않습니다',
      deepLinkNote: '관련 참조를 선택하면 서비스는 ID로 검색하고 파이프라인은 해당 항목을 선택한 화면으로 이동합니다',
      emptyState: '표시할 이벤트가 없습니다',
      relatedServiceLabel: '관련 서비스',
      relatedPipelineLabel: '관련 파이프라인',
      relatedResourceLabel: '관련 리소스',
      kindLabel: '종류',
      namespaceLabel: '네임스페이스',
      cpuLabel: 'CPU',
      memoryLabel: '메모리',
      viewLogs: '로그 보기',
      noLogsLink: '로그 링크 없음',
      relatedEventLabel: '관련 이벤트',
      emptyResourcesState: '표시할 리소스가 없습니다',
      kindFilterLabel: '종류 필터',
      allKindsOption: '전체 종류',
      kindNames: { Namespace: 'Namespace', Workload: 'Workload', Pod: 'Pod', Service: 'Service', Endpoint: 'Endpoint', Job: 'Job', PersistentVolumeClaim: 'PVC' },
      capacityLabel: '용량',
      storageClassLabel: 'StorageClass',
      eventSourceLabel: '출처',
      eventSources: { kubernetes: 'Kubernetes 이벤트', service: '서비스 장애', job: 'Job 장애' },
      decisionsTab: '의사결정 / 감사',
      decisionsTitle: '진단 권고와 감사 이력',
      auditRecordLabel: 'SSO 감사 기록 (진단 아님)',
      decisionsNotice: '읽기 전용 — 진단 권고와 SSO 감사 이력을 표시합니다.',
      decisionsAdminsOnly: 'SSO 감사 이력은 admins 그룹만 볼 수 있습니다.',
      advisoryConfidence: '참고용 신뢰도 · 보정되지 않음',
      abstained: '판단 보류',
      decisionLabels: { NORMAL: '정상', COMPUTE_BOUND: '컴퓨팅 병목', MEMORY_BOUND: '메모리 병목', STORAGE_BOUND: '스토리지 병목', NETWORK_BOUND: '네트워크 병목', QUERY_PROBLEM: '쿼리 문제', ESCALATE: '상위 검토 필요', ABSTAIN: '판단 보류' },
      abstainCodes: { NO_TELEMETRY: '텔레메트리가 없습니다', MISSING_REQUIRED_SIGNAL: '필수 신호가 없습니다', STALE_TELEMETRY: '텔레메트리가 오래되었습니다', ISOLATION_TIMEOUT: 'provider 시간 초과', ISOLATION_PROVIDER_ERROR: 'provider 오류', ISOLATION_INVALID_SHAPE: 'provider 응답 형식 오류', ISOLATION_OVERLOADED: 'provider 과부하' },
      providerLabel: 'Provider', policyLabel: '정책', correlationLabel: '상관관계 ID', evidenceLabel: 'Provider가 인용한 근거', inputsEvaluatedLabel: '평가한 입력', emptyEvidenceLabel: 'Provider가 인용한 근거가 없습니다', noInputsEvaluatedLabel: '평가한 입력 신호가 없습니다', freshLabel: '최신', staleLabel: '오래됨', emptyDecisionsState: '표시할 권고가 없습니다',
    },
    catalog: {
      title: '데이터 카탈로그 & 자산',
      subtitle: 'Lakekeeper 및 Trino 기반의 카탈로그, 스키마, 파티션 메타데이터',
      catalogs: '카탈로그',
      schemas: '스키마',
      tables: '테이블 목록',
      columns: '컬럼 구조',
      sampleQuery: '샘플 쿼리',
      format: '스토리지 포맷',
      location: 'S3 버킷 경로',
      type: '타입',
      lakekeeperCatalog: 'Lakekeeper 카탈로그',
      treeEmpty: '하위 항목이 없습니다',
      treeExpand: '펼치기',
      treeCollapse: '접기',
      columnsCount: '{count}개 컬럼',
      snapshots: '스냅샷 수',
      columnName: '컬럼명',
      dataType: '데이터 타입',
      partition: '파티션',
      description: '설명',
      queryTemplate: 'Trino 쿼리 템플릿',
      copySql: 'SQL 복사',
      copyFailed: '복사 실패 - 직접 선택해 복사하세요',
      editorAriaLabel: '테이블 쿼리 템플릿 SQL (읽기 전용)',
      openInQuery: '쿼리에서 열기',
      lastUpdated: '최종 갱신',
      partitionSpec: '파티션 스펙',
      nullable: 'NULL 허용',
      notNullable: 'NOT NULL',
      emptyState: '선택된 테이블이 없습니다',
      governance: '거버넌스 정보',
      governanceBasis: '실측값이 아니라 저장소에 선언된 값입니다. 출처:',
      governanceMissing: '이 테이블에 선언된 거버넌스 정보가 없습니다',
      owner: '담당 팀',
      steward: '데이터 관리 팀',
      classification: '민감도',
      classificationPii: '개인정보',
      classificationInternal: '내부용',
      freshnessTarget: '신선도 목표',
      retention: '보존 기간',
      lineage: '계보',
      lineageTable: '테이블',
      lineageTopic: 'Kafka 토픽',
      lineageJob: 'Flink 작업',
      declaredColumns: '선언된 컬럼',
      quality: '데이터 품질',
      qualityBasis: '마지막 dbt 실행에서 기록된 검사 결과입니다. 출처:',
      qualityPass: '통과',
      qualityFail: '실패',
      qualityUnknown: '확인 불가',
      qualityNotRun: '실행 안 됨',
      qualityReasonNoTests: '이 테이블에 정의된 dbt 검사가 없습니다',
      qualityReasonNoRun: '기록된 dbt 실행이 없습니다',
      qualityReasonStaleRun: '마지막 실행이 신선도 목표보다 오래되었습니다',
      qualityReasonFutureRun: '마지막 실행 시각이 미래로 기록되어 있습니다',
      qualityReasonUnexpectedTests: '마지막 실행에 이 화면이 모르는 검사가 있습니다. Manager 이미지가 dbt보다 오래되었을 수 있습니다',
      qualityReasonTestsNotRun: '마지막 실행에서 일부 검사가 실행되지 않았습니다',
      qualityReasonSourceUnavailable: '검사 결과를 읽지 못했습니다',
      qualityLastRun: '마지막 실행',
      qualityRevision: '리비전',
      qualityPassedTests: '통과한 검사',
      qualityTest: '검사',
      qualityResult: '결과',
      qualityFailedRows: '실패 행',
    },
    query: {
      title: '쿼리 워크스페이스',
      subtitle: '카탈로그에서 고른 테이블의 Trino 쿼리 진입 정보를 확인합니다. 쿼리 실행과 권한 판단은 Trino가 담당합니다.',
      assetLabel: '데이터 자산',
      contextTitle: '쿼리 컨텍스트',
      trinoTarget: 'Trino 대상 (catalog.schema.table)',
      starterSql: '읽기 전용 시작 SQL',
      readOnlyNote: '읽기 전용 · Manager는 쿼리를 실행하지 않습니다. 복사해 Trino 클라이언트에서 실행하세요(Trino 웹 UI는 상태 화면이라 SQL을 실행할 수 없습니다).',
      readOnlyNoteSqlEditor: '읽기 전용 · Manager는 쿼리를 실행하지 않습니다. SQL Lab에서 열기는 이 SQL을 채운 새 SQL Lab 탭을 열며 자동 실행하지 않습니다. 실행과 권한 판단은 SQL Lab과 Trino가 담당합니다.',
      rowLimit: '행 제한',
      copySql: 'SQL 복사',
      copyFailed: '복사 실패 - 직접 선택해 복사하세요',
      openInSqlEditor: 'SQL Lab에서 열기',
      openTrinoStatus: 'Trino 상태 UI',
      trinoStatusHint: 'Trino 웹 UI는 클러스터·쿼리 상태만 보여주며 SQL을 실행할 수 없습니다',
      emptyState: '쿼리할 수 있는 테이블 자산이 없습니다.',
      noTableSelected: '테이블 자산을 선택하세요.',
      historyTitle: '쿼리 이력',
      historySubtitle: 'Manager 서비스 신원으로 조회한 원천 Trino 최근 쿼리 스냅샷 (읽기 전용, 503 미연결 시 표시)',
      historyUnavailable: '쿼리 이력 어댑터가 연결되지 않았거나 일시적으로 사용할 수 없습니다 (503).',
      historyPrivacyNotice: '주의: 이 이력은 공유 서비스 자격증명 하나로 조회한 원천 Trino 스냅샷이며 모든 Manager 사용자에게 같은 내용이 보입니다. 그 자격증명에 다른 사용자의 쿼리 조회 권한이 주어지면 그 쿼리와 SQL 리터럴(민감 값 포함 가능)도 그대로 보입니다. UI는 마스킹을 보장하지 않으며 호출자별 권한 검사도 하지 않습니다.',
      historyEmpty: '보고된 쿼리 이력이 없습니다.',
      historyEmptySqlHistory: 'Manager 서비스 신원이 실행한 쿼리가 없습니다. SQL Lab에서 내가 실행한 쿼리는 위의 "SQL Lab에서 내 쿼리 이력 보기"에서 확인하세요.',
      historyOwnIdentityNote: 'Trino는 조회하는 신원 자신의 쿼리만 돌려주므로(ADR-0012) 이 패널은 Manager 서비스 신원의 쿼리만 표시할 수 있고 보통 비어 있습니다.',
      historyOwnIdentitySqlLab: 'SQL Lab에서 실행한 쿼리는 SQL Lab의 내 쿼리 이력에 남습니다(대시보드·차트나 Trino 직접 클라이언트 쿼리는 제외).',
      openSqlHistory: 'SQL Lab에서 내 쿼리 이력 보기',
      historyColumns: {
        id: '쿼리 ID',
        sql: '실행 SQL',
        state: '상태',
      },
      readOnlyBadge: '읽기 전용 시작 SQL',
      editorAriaLabel: 'Trino 시작 SQL 에디터',
    },
    table: {
      sortBy: '{column} 기준 정렬, 현재 {state}',
      sortStateAscending: '오름차순',
      sortStateDescending: '내림차순',
      sortStateNone: '정렬 안 됨',
      columnsVisibility: '컬럼 표시 설정',
      showAllColumns: '모든 컬럼 표시',
      resetColumns: '컬럼 설정 초기화',
      rowsCount: '{count}개 행',
      emptyRows: '표시할 데이터가 없습니다',
      toggleColumn: '{column} 컬럼 표시 전환',
      page: '{total}페이지 중 {page}페이지',
      previousPage: '이전 페이지',
      nextPage: '다음 페이지',
    },
    policy: {
      title: '보안 & 정책 컴파일러',
      subtitle: 'YAML 정책 선언 및 Keycloak, Trino OPA Rego, PostgreSQL GRANT 매핑',
      rolesTab: '플랫폼 역할 (Roles)',
      catalogsTab: '카탈로그 권한',
      resourcesTab: '리소스 정책',
      compiledRego: '컴파일된 OPA Rego (trino.rego)',
      compiledSql: '컴파일된 PostgreSQL 권한 (db-roles.sql)',
      identitySource: '단일 인증 원천: Keycloak SSO + OpenLDAP',
      compilerTitle: '중앙 정책 컴파일러',
      grantedPermissions: '부여된 권한:',
      copyCode: '코드 복사',
      sourceYamlLabel: '소스 YAML:',
      compileTargetsSummary: '→ 대상: OPA Rego, PG DDL, Keycloak Mapper',
      grantTrinoAllOperations: 'Trino: 모든 작업',
      grantPostgresCrud: 'Postgres: public 스키마 CRUD',
      grantFlinkJobs: 'Flink: 작업 제출 / 취소',
      grantTrinoSelectMasked: 'Trino: 조회 전용 (PII 마스킹)',
      grantPostgresSelectOnly: 'Postgres: 조회 전용',
      grantSupersetDashboard: 'Superset: 대시보드 소비자',
      artefactsTab: '컴파일 아티팩트 메타데이터',
      readOnlySection: '읽기 전용 권한 (Read-only)',
      mutatingSection: '변경/실행 권한 (Mutating)',
      readOnlyBadge: '읽기 전용',
      mutatingBadge: '변경',
      noPermissions: '부여된 권한이 없습니다',
      targetLabel: '컴파일 대상',
      hashLabel: '콘텐츠 해시 (SHA-256)',
      linesCount: '{count}줄',
      metadataSecurityNotice: '보안 원칙: 원문 credential 및 민감 설정 노출 방지를 위해 컴파일 아티팩트 메타데이터만 노출됩니다.',
      copyHash: '해시 복사',
      includesLabel: '상속 롤',
      ldapGroupNameLabel: 'LDAP 그룹 이름',
      roleBadge: 'ROLE',
      emptyState: '표시할 정책이 없습니다',
      compilerVersion: 'policyctl v{version}',
      maskAnnotation: '마스크: {columns}',
      filterAnnotation: '필터: {filter}',
      unmaskedAnnotation: '비마스킹 허용',
    },
    sso: {
      title: '단일 로그인 (SSO) 구성',
      subtitle: 'Keycloak OIDC 및 APISIX 게이트웨이 통합 인증 선언 구성',
      declaredNoticeTitle: '선언된 구성 (Git)',
      declaredNoticeDescription: '이 화면은 gitops/values/sso.yaml에 선언된 정적 Git 구성이며, 실시간 측정 상태가 아닙니다. 추론되거나 불확실한 데이터는 신뢰할 수 있는 사실로 간주되지 않습니다.',
      loadedAtLabel: '로드 시각',
      realmLabel: 'Keycloak Realm',
      issuerLabel: 'OIDC Issuer URL',
      issuerHostLabel: 'Issuer Host',
      endpointsTitle: '엔드포인트 인증 정책',
      endpointsSubtitle: '서비스별 OIDC 인증 모드 및 경로 보호 선언',
      endpointHost: '호스트',
      endpointClientId: 'Keycloak Client ID',
      protectedPaths: '보호 경로 접두사',
      bypassPaths: '우회 경로 접두사',
      redirectPath: '리다이렉트 경로',
      logoutPath: '로그아웃 경로',
      noPaths: '없음',
      notConfiguredTitle: '구성 파일 미설정',
      notConfiguredMessage: 'SSO 구성 파일을 찾을 수 없습니다. SSO_CONFIG_FILE 환경 변수를 설정하거나 gitops/values/sso.yaml 파일의 위치를 확인하십시오.',
      serverDetails: '서버 상세 메시지',
      modeGatewayOidc: 'Gateway OIDC',
      modeAppOidc: 'App OIDC',
      modeNone: 'SSO 미적용',
      modeExplanationGatewayOidc: 'APISIX 게이트웨이가 openid-connect 플러그인으로 인증을 강제합니다 (자체 인증 미지원 UI 보호).',
      modeExplanationAppOidc: '애플리케이션이 Keycloak 클라이언트를 통해 자체적으로 OIDC 로그인을 처리합니다.',
      modeExplanationNone: '게이트웨이 또는 애플리케이션 레벨에서 별도의 인증을 강제하지 않습니다.',
      visitEndpoint: '엔드포인트 열기',
      noneClientId: '(미지정)',
      change: {
        edit: '편집',
        editTitle: '허용 그룹 편집: {endpoint}',
        close: '닫기',
        groupsLegend: '게이트웨이 통과를 허용할 그룹',
        requiredHint: '필수 그룹(제거할 수 없음)',
        currentUnrestricted: '현재 이 엔드포인트에는 그룹 검사가 없습니다. 그룹을 선택하면 접근이 제한되기 시작합니다.',
        unrestricted: '(그룹 검사 없음)',
        writerUnconfigured: '이 서버에 Git 쓰기 경로가 구성되지 않았습니다. 미리보기는 되지만 제출은 거부됩니다.',
        reasonLabel: '사유 (선택)',
        reasonPlaceholder: '이 변경이 필요한 이유',
        preview: '미리보기',
        previewing: '미리보는 중...',
        previewTitle: 'Git 변경 미리보기',
        beforeLabel: '변경 전',
        afterLabel: '변경 후',
        sourceCommit: '기준 커밋',
        submit: 'Pull Request 열기',
        submitting: '제출 중...',
        submitted: '요청이 제출되었습니다. 검토용 Pull Request가 열렸습니다.',
        submitInProgress: '요청이 접수되었지만 아직 Pull Request가 확인되지 않았습니다. 진행 중 목록에서 상태를 확인하세요. 같은 선택을 다시 제출하지 마세요.',
        submitEnded: '요청이 {stage} 상태로 끝났습니다. Pull Request는 열려 있지 않습니다. 선택을 확인하고 다시 미리보기 하면 새 요청으로 제출할 수 있습니다.',
        previewStale: '미리보기 이후 선택이 바뀌었습니다. 제출 전에 다시 미리보기 하세요.',
        openTitle: '진행 중인 변경 요청',
        openSubtitle: '아직 적용되지 않은 요청입니다. 30초마다 갱신됩니다.',
        endpointLabel: '엔드포인트',
        createdLabel: '생성',
        openPr: 'Pull Request #{number}',
        noPr: '아직 Pull Request 없음',
        mergedNote: '머지됨, 적용 대기. ArgoCD가 두 Application 모두 머지 커밋으로 동기화됐다고 보고할 때까지 유지됩니다.',
        stageSubmitted: '제출됨',
        stagePrOpen: 'PR 열림',
        stageUnknownRecovering: '복구 중',
        stageMerged: '머지됨',
        stageApplied: '적용됨',
        stageRejected: '거부됨',
        stageFailed: '실패',
        cancelRequest: '요청 취소',
        cancelConfirmTitle: 'Pull Request를 닫고 잠금을 해제할까요?',
        cancelReasonLabel: '사유 (선택)',
        cancelConfirm: '예, 요청 취소',
        cancelKeep: '요청 유지',
        cancelling: '취소 중...',
        serverMessage: '서버 메시지',
        errStaleBase: '기준이 바뀌었습니다, 다시 미리보기',
        errOpenRequestExists: '이미 진행 중인 변경 요청이 있습니다. 끝나기를 기다리거나 먼저 취소하세요.',
        errGitWriterUnconfigured: 'Git 쓰기 경로가 구성되지 않아 아직 제출할 수 없습니다.',
        errAuditUnavailable: '감사 저장소를 사용할 수 없습니다. 아무것도 변경되지 않았으니 나중에 다시 시도하세요.',
        errConsumerNotDeployed: 'SSO 변경 소비자가 아직 배포되지 않았습니다.',
        errNoEffectiveChange: '이 선택은 아무것도 바꾸지 않습니다.',
        errPatchRejected: '서버가 이 선택을 거부했습니다.',
        errRequestNotActive: '이 요청은 더 이상 활성 상태가 아닙니다.',
        errGithubUnavailable: 'GitHub에 연결할 수 없습니다. 요청은 그대로 두었으니 다시 시도하세요.',
        errForbidden: 'admins 그룹 구성원만 SSO 그룹을 바꿀 수 있습니다.',
        errIdempotencyMismatch: '이 요청 키는 다른 선택에 이미 사용되었습니다. 다시 미리보기 하세요.',
        errIdempotencyKeyCollision: '요청 키가 이전 요청과 충돌했습니다. 새 키를 만들었으니 다시 제출하세요.',
        errRequestInFlight: '요청이 방금 제출되어 Pull Request를 만드는 중일 수 있습니다. 잠시 후 다시 시도하세요.',
        errGeneric: '요청이 실패했습니다.',
      },
    },
    status: {
      healthy: '정상',
      degraded: '저하됨',
      stale: '오래됨',
      unknown: '알 수 없음',
      unavailable: '사용 불가',
    },
    alerts: {
      title: '플랫폼 경보',
      subtitle: 'Alertmanager가 내부 포털(Beluga Manager)로 보낸 경보: 발생 중인 경보와 최근 해소된 경보',
      authorityNotice: '경보 상태의 기준은 Alertmanager입니다. 이 화면은 포털이 전달받은 내용을 보여 주며, 해소된 경보는 30일간 보관됩니다.',
      stateLabel: '상태',
      stateActive: '발생 중',
      stateResolved: '해소됨',
      stateAll: '전체',
      severityFilterLabel: '심각도',
      allSeverities: '전체 심각도',
      severityNames: { critical: '치명', warning: '경고', info: '정보', unknown: '미분류' },
      statusFiring: '발생 중',
      statusResolved: '해소됨',
      startedLabel: '시작',
      endedLabel: '종료',
      lastReceivedLabel: '마지막 수신',
      runbookLink: '런북',
      staleLabel: '12시간 넘게 재전달되지 않음: 이미 해소되었을 수 있습니다',
      emptyState: '조건에 맞는 경보가 없습니다.',
      unavailable: '경보 저장소를 사용할 수 없습니다(포털 수신자가 꺼져 있거나 Manager DB에 연결할 수 없음).',
      heartbeatTitle: '경보 파이프라인 하트비트(Watchdog)',
      heartbeatOk: '정상',
      heartbeatStale: '지연',
      heartbeatNever: '수신 기록 없음',
      heartbeatLastSeen: '마지막 수신',
    },
    severity: {
      info: '정보',
      warning: '경고',
      error: '오류',
    },
    common: {
      status: '상태',
      healthy: '정상 (Healthy)',
      degraded: '주의 (Degraded)',
      running: '실행 중 (Running)',
      ready: '준비됨 (Ready)',
      version: '버전',
      endpoint: '엔드포인트',
      refresh: '새로고침',
      language: '언어',
      openInNewTab: '새 탭에서 열기',
      theme: '테마',
      lightMode: '화이트 모드 (기본)',
      darkMode: '다크 모드',
      figmaSpec: 'Figma 디자인 시스템',
      figmaConnected: 'Figma DS 연동됨',
      loading: '불러오는 중...',
      editorLoading: 'SQL 에디터를 불러오는 중...',
      editorLoadFailed: 'SQL 에디터를 불러오지 못했습니다. 아래에 SQL을 일반 텍스트로 표시합니다.',
      retry: '다시 시도',
      loadError: '데이터를 불러오지 못했습니다',
      errorsCount: '{count}건의 오류',
      warningsCount: '{count}건의 경고',
      copied: '복사됨',
      themeLight: '화이트',
      themeDark: '다크',
      cluster: '클러스터',
      controlPlane: '컨트롤 플레인',
      gatewayLabel: '게이트웨이:',
      targetLabel: '대상:',
    },
    figmaModal: {
      title: 'Beluga 디자인 시스템 (피그마 사양)',
      subtitle: 'WCAG AAA 고대비 & 듀얼 테마 토큰',
      contrastPrinciples: '피그마 가독성 원칙 & 고대비(High-Contrast) 레이어링',
      contrastDescription: '다크 모드와 화이트 모드 모두에서 명도 대비를 7:1(WCAG AAA) 수준으로 확보하여 테이블 그리드, 파이프라인 토폴로지, SQL 에디터의 시인성을 극대화하도록 토큰 계층(Canvas → Surface → Card → Control)이 재정의되었습니다.',
      tokensComparison: '디자인 토큰 대비 체계 (Design Tokens Comparison):',
      contrastVerified: '고대비 검증됨',
      lightModeTitle: 'Light Mode (화이트)',
      darkModeTitle: 'Dark Mode (다크)',
      defaultTag: '기본',
      layeredTag: '레이어드',
      specLabel: 'Beluga UI 디자인 시스템 사양',
      openInFigma: '피그마에서 디자인 열기',
      tokenCanvas: '캔버스',
      tokenSurfaceCard: '표면 카드',
      tokenTextPrimary: '기본 텍스트',
      tokenAccentCyan: '강조 시안',
    },
    graph: {
      graphView: '그래프 보기',
      tableView: '표 대체 보기',
      nodesTitle: '노드 목록',
      edgesTitle: '연결 관계',
      nodeLabel: '노드',
      typeLabel: '유형',
      statusLabel: '상태',
      connectionsLabel: '연결',
      sourceLabel: '출발',
      targetLabel: '도착',
      relationLabel: '관계',
      confidenceLabel: '신뢰도',
      keyboardHint: 'Tab으로 그래프에 진입하고 화살표 키로 노드 사이를 이동하며 Enter 또는 스페이스바로 선택하세요',
      emptyState: '표시할 노드 또는 연결이 없습니다',
      textAlternative: '스크린 리더를 위한 그래프 구조 표 대체 정보',
      viewDetails: '상세 정보',
      selectedNode: '선택된 노드',
      summary: '노드 {nodes}개 및 연결 {edges}개로 구성된 토폴로지 그래프입니다',
      edgeLabel: '{source}에서 {target}(으)로 연결',
      dataIssuesNotice: '그래프 데이터 문제: 중복 ID {duplicates}건은 첫 항목만 사용했고, 존재하지 않는 노드를 가리키는 연결 {dangling}건은 제외했습니다',
    },
    auth: {
      loginTitle: 'Beluga Manager 로그인',
      loginDescription: '조직 SSO(Keycloak) 계정으로 로그인해야 Manager API를 사용할 수 있습니다.',
      loginButton: 'SSO로 로그인',
      redirecting: '로그인 페이지로 이동하는 중…',
      signingIn: '로그인 처리 중...',
      sessionExpired: '세션이 만료되었거나 인증이 거부되었습니다. 다시 로그인하십시오.',
      loggedOut: '로그아웃되었습니다.',
      loginFailed: '로그인에 실패했습니다',
      loginStateMismatch: '로그인 요청이 만료되었거나 다른 탭에서 시작되었습니다. 이 탭에서 다시 로그인해 주십시오.',
      userLabel: '사용자',
      groupsLabel: '그룹',
      noGroups: '그룹 없음',
      logout: '로그아웃',
      loginDisabled: '로그인 비활성',
      loginDisabledHint: '/config.json에 oidc 설정이 없어 인증 없이 API를 호출합니다(로컬 개발 모드).',
      fixtureData: '픽스처 데이터',
      fixtureDataHint: '일부 구성요소가 stub 모드라 내장 픽스처 데이터를 표시합니다(실제 상태가 아닙니다). 구성요소: ',
      forbiddenTitle: '권한 없음',
      forbiddenDescription: '로그인은 되었지만 이 데이터를 볼 권한이 없습니다(HTTP 403). 필요한 그룹 소속은 관리자에게 문의하십시오.',
    },
  },
  'en-US': {
    appName: 'Beluga Manager',
    tagline: 'Unified Modern Data Platform Control Plane',
    nav: {
      overview: 'Platform Overview',
      services: 'Services Catalog',
      pipelines: 'Pipeline Topology',
      architecture: 'Architecture',
      operations: 'Operations',
      dataCatalog: 'Data Assets',
      query: 'Query Workspace',
      policy: 'Security & Policy',
      sso: 'SSO',
      alerts: 'Alerts',
    },
    overview: {
      title: 'Platform Operations Overview',
      subtitle: 'Unified infrastructure and live state of Beluga Modern Data Platform',
      totalServices: 'Registered Services',
      activePipelines: 'Active Data Pipelines',
      catalogTables: 'Iceberg Tables',
      catalogTablesCaption: '{count} data assets total',
      catalogTablesUnavailable: 'Temporarily unavailable',
      activeWorkloads: 'Active Workloads',
      resourceSummary: 'Monitored Resources',
      resourceUsageCaption: '{count} reporting CPU or memory usage',
      resourcesUnavailable: 'Resource data temporarily unavailable',
      viewResources: 'View in Operations',
      clusterHealth: 'Domain API Health',
      quickLaunch: 'Upstream OSS Consoles',
      pipelineFlow: 'Pipelines Snapshot',
      recentEvents: 'Recent Platform Events',
      systemAlerts: 'System Alerts',
      viewTopology: 'View Detailed Topology',
      viewServices: 'View Services',
      viewArchitecture: 'View Architecture',
      viewAllInOperations: 'View all in Operations',
      emptyEvents: 'No recent events to display',
      quickLaunchSubtitle: 'Upstream OSS management consoles accessible via APISIX Unified Gateway (Port 80)',
      securityTitle: 'Platform Security & Seam Coherence',
      securitySubtitle: 'Single identity source (Keycloak + OpenLDAP) and central authorization compiler (policyctl) maintain synchronized state.',
      identityProvider: 'Identity & Role Provider',
      authzEngine: 'Central Authz Engine',
      gatewayBoundary: 'Gateway Boundary',
      managePolicies: 'Manage Security & Authorization Policies',
    },
    services: {
      title: 'Services Catalog',
      subtitle: 'Infrastructure services provisioned behind APISIX Gateway on Kubernetes',
      searchPlaceholder: 'Search service name, capabilities, tags...',
      emptyState: 'No services match the current filters',
      filterAll: 'All Categories',
      columns: {
        name: 'Service Name',
        category: 'Category / Role',
        status: 'Status',
        version: 'Version',
        endpoint: 'Internal Endpoint',
        actions: 'Actions',
      },
      openUi: 'Launch UI',
      statusHealthy: 'Healthy',
      statusDegraded: 'Degraded',
      statusStopped: 'Stopped',
      internalOnly: 'Internal-only',
      capabilityCategories: {
        streaming: 'Streaming',
        processing: 'Processing',
        lakehouse: 'Lakehouse',
        query: 'Query',
        bi: 'BI',
        orchestration: 'Orchestration',
        storage: 'Storage',
        observability: 'Observability',
      },
      namespaceLabel: 'Namespace',
      workloadLabel: 'Workload',
      keyMetricsLabel: 'Key metrics',
    },
    pipelines: {
      title: 'Pipelines & Topology',
      subtitle: 'Correlated data flow from CDC ingest to Iceberg storage and Trino query serving',
      topologyTitle: 'Correlated Pipeline Topology',
      source: 'Source Transactional DB (PostgreSQL)',
      ingest: 'CDC Streaming (Debezium + Kafka)',
      processing: 'Stream Processing (Apache Flink)',
      lakehouse: 'Open Lakehouse (Lakekeeper / Iceberg)',
      queryServing: 'Query Engine (Trino)',
      jobState: 'Job State',
      throughput: 'Throughput',
      recordsSec: 'records/sec',
      stagesLabel: 'Stages',
      correlationLabel: 'Correlation',
      confidenceLabel: 'Confidence',
      lastUpdatedLabel: 'Last updated',
      noStageDetail: 'No issues',
      notFound: 'The referenced pipeline was not found in the current list',
      jobsLabel: 'Jobs',
      noJobs: 'No jobs reported for this pipeline',
      lastRunLabel: 'Last run',
      noRuns: 'No runs recorded',
      failureReasonLabel: 'Failure reason',
      relatedResourcesLabel: 'Related resources',
      jobKinds: { flink: 'Flink job', airflow: 'Airflow DAG', cdc: 'CDC connector' },
      runResults: { running: 'Running', succeeded: 'Succeeded', failed: 'Failed', unknown: 'Unknown' },
      correlationLinksLabel: 'Cross-service correlation links',
      noCorrelationLinks: 'No correlation links identified',
      lowConfidence: 'Inferred link (not a fact)',
      evidenceLabel: 'Evidence',
      correlationMethods: { 'declared-label': 'Declared', 'name-convention': 'Inferred from name', 'ambiguous-name-convention': 'Inferred from name (ambiguous)' },
      correlationKinds: { 'kafka-topic': 'Kafka topic', 'flink-job': 'Flink job', 'iceberg-table': 'Iceberg table', 'trino-catalog': 'Trino catalog', 'airflow-dag': 'Airflow DAG' },
      correlationRelations: { 'topic-feeds-job': 'Topic feeds job', 'job-writes-table': 'Job writes table', 'table-served-by-catalog': 'Table served by catalog', 'dag-triggers-job': 'DAG triggers job' },
      correlationGraphTitle: 'Pipeline Correlation Graph',
    },
    architecture: {
      title: 'Architecture Topology',
      subtitle: 'Visualizes the platform from three separate perspectives: data pipelines, infrastructure and current composition',
      dataPipelineTopology: 'Data Pipeline Topology',
      infrastructureTopology: 'Infrastructure Topology',
      infrastructureHint: 'Links Kubernetes resources only to their owning namespace. Relations without a backing field (e.g. workload to pod) are not drawn',
      infrastructureEmpty: 'No Kubernetes resources to display',
      resourceDetailTitle: 'Resource Detail',
      openResource: 'Open resource in Operations',
      clickNodeHint: 'Click a node to view its details and drill down',
      stageDetailTitle: 'Stage Detail',
      serviceIdLabel: 'Service ID',
      detailLabel: 'Detail',
      closeLabel: 'Close',
      openService: 'Open in Services Catalog',
      openPipeline: 'Open pipeline {name}',
      currentComposition: 'Current composition',
      compositionHint: 'Platform components laid out in data-flow order, with the status Manager actually observes. Edges are the declared design flows, not connections Manager has observed',
      compositionLegend: 'Dashed arrows = declared flows (request/data direction, always left to right). What Manager reads is listed in its detail panel; Argo CD delivers every component, so it has no edges. Status = registered service or Kubernetes workloads as measured. Not reported = the workload is absent from a namespace Manager read completely. No status = a namespace Manager does not read, or an incomplete read (see warnings)',
      compositionSummaryLabel: 'Components by status source',
      compositionUnobserved: 'Not observed by Manager',
      compositionNotReported: 'not reported',
      compositionWorkloads: 'Workloads',
      compositionSourceLabel: 'Status source',
      compositionSources: { service: 'Registered service', resources: 'Kubernetes workloads', missing: 'Not reported', unobserved: 'Not observed' },
      compositionFlowKinds: { data: 'Data', query: 'Query', auth: 'Auth' },
      compositionFlowLegendLabel: 'Edge colour legend',
      compositionReads: 'Manager adapters read from (declared; active only when configured)',
      compositionLayers: {
        access: 'Access (gateway)',
        identity: 'Identity & policy',
        ingest: 'Ingest',
        stream: 'Stream processing',
        lake: 'Lakehouse',
        query: 'Query',
        consume: 'Analytics, orchestration & governance',
        operate: 'Operations & GitOps',
      },
    },
    operations: {
      title: 'Operations',
      subtitle: 'Review Kubernetes resources and the event timeline, with log links to the existing observability backend',
      eventsTab: 'Event Timeline',
      resourcesTab: 'Resources (K8s)',
      logsTab: 'Logs',
      comingSoon: 'Coming soon',
      resourcesHint: 'Requires a domain-api schema extension for Kubernetes Namespace/Workload/Pod/Service/Endpoint/PVC resources',
      logsHint: 'Will link out to the existing observability backend (e.g. Loki) -- Manager does not host its own log store',
      deepLinkNote: 'Select a related reference to search Services by ID or open Pipelines with that item selected',
      emptyState: 'No events to display',
      relatedServiceLabel: 'Related service',
      relatedPipelineLabel: 'Related pipeline',
      relatedResourceLabel: 'Related resource',
      kindLabel: 'Kind',
      namespaceLabel: 'Namespace',
      cpuLabel: 'CPU',
      memoryLabel: 'Memory',
      viewLogs: 'View logs',
      noLogsLink: 'No logs link available',
      relatedEventLabel: 'Related event',
      emptyResourcesState: 'No resources to display',
      kindFilterLabel: 'Filter by kind',
      allKindsOption: 'All kinds',
      kindNames: { Namespace: 'Namespace', Workload: 'Workload', Pod: 'Pod', Service: 'Service', Endpoint: 'Endpoint', Job: 'Job', PersistentVolumeClaim: 'PVC' },
      capacityLabel: 'Capacity',
      storageClassLabel: 'StorageClass',
      eventSourceLabel: 'Source',
      eventSources: { kubernetes: 'Kubernetes event', service: 'Service failure', job: 'Job failure' },
      decisionsTab: 'Decisions / audit',
      decisionsTitle: 'Diagnostic recommendations and audit history',
      auditRecordLabel: 'SSO audit record (not a diagnosis)',
      decisionsNotice: 'Read only — diagnostic recommendations and SSO audit history.',
      decisionsAdminsOnly: 'SSO audit history is available to admins only.',
      advisoryConfidence: 'Advisory confidence · uncalibrated',
      abstained: 'Abstained',
      decisionLabels: { NORMAL: 'Normal', COMPUTE_BOUND: 'Compute bound', MEMORY_BOUND: 'Memory bound', STORAGE_BOUND: 'Storage bound', NETWORK_BOUND: 'Network bound', QUERY_PROBLEM: 'Query problem', ESCALATE: 'Escalate', ABSTAIN: 'Abstain' },
      abstainCodes: { NO_TELEMETRY: 'No telemetry', MISSING_REQUIRED_SIGNAL: 'Required signal missing', STALE_TELEMETRY: 'Telemetry is stale', ISOLATION_TIMEOUT: 'Provider timed out', ISOLATION_PROVIDER_ERROR: 'Provider error', ISOLATION_INVALID_SHAPE: 'Invalid provider response', ISOLATION_OVERLOADED: 'Provider overloaded' },
      providerLabel: 'Provider', policyLabel: 'Policy', correlationLabel: 'Correlation ID', evidenceLabel: 'Evidence cited by provider', inputsEvaluatedLabel: 'Inputs evaluated', emptyEvidenceLabel: 'No evidence cited by provider', noInputsEvaluatedLabel: 'No input signals were evaluated', freshLabel: 'Fresh', staleLabel: 'Stale', emptyDecisionsState: 'No recommendations to display',
    },
    catalog: {
      title: 'Data Catalog & Assets',
      subtitle: 'Catalog, schema, and partition metadata backed by Lakekeeper and Trino',
      catalogs: 'Catalogs',
      schemas: 'Schemas',
      tables: 'Tables',
      columns: 'Columns Schema',
      sampleQuery: 'Sample Query',
      format: 'Storage Format',
      location: 'S3 Location',
      type: 'Data Type',
      lakekeeperCatalog: 'Lakekeeper Catalog',
      treeEmpty: 'No child items',
      treeExpand: 'Expand',
      treeCollapse: 'Collapse',
      columnsCount: '{count} col(s)',
      snapshots: 'Snapshots',
      columnName: 'Column Name',
      dataType: 'Data Type',
      partition: 'Partition',
      description: 'Description',
      queryTemplate: 'Trino Query Template',
      copySql: 'Copy SQL',
      copyFailed: 'Copy failed - select the text and copy it manually',
      editorAriaLabel: 'Table query template SQL (read-only)',
      openInQuery: 'Open in Query',
      lastUpdated: 'Last Updated',
      partitionSpec: 'Partition Spec',
      nullable: 'NULL',
      notNullable: 'NOT NULL',
      emptyState: 'No table selected',
      governance: 'Governance',
      governanceBasis: 'Declared in the repository, not measured. Source:',
      governanceMissing: 'No governance information is declared for this table',
      owner: 'Owner',
      steward: 'Steward',
      classification: 'Classification',
      classificationPii: 'Personal data',
      classificationInternal: 'Internal',
      freshnessTarget: 'Freshness target',
      retention: 'Retention',
      lineage: 'Lineage',
      lineageTable: 'Table',
      lineageTopic: 'Kafka topic',
      lineageJob: 'Flink job',
      declaredColumns: 'Declared columns',
      quality: 'Data quality',
      qualityBasis: 'Test results recorded by the last dbt run. Source:',
      qualityPass: 'Passed',
      qualityFail: 'Failed',
      qualityUnknown: 'Unknown',
      qualityNotRun: 'Not run',
      qualityReasonNoTests: 'No dbt test is defined for this table',
      qualityReasonNoRun: 'No dbt run is recorded',
      qualityReasonStaleRun: 'The last run is older than the freshness target allows',
      qualityReasonFutureRun: 'The last run is recorded with a start time in the future',
      qualityReasonUnexpectedTests: 'The last run has a test this page does not know. The Manager image may be older than dbt',
      qualityReasonTestsNotRun: 'Some tests did not run in the last run',
      qualityReasonSourceUnavailable: 'The test results could not be read',
      qualityLastRun: 'Last run',
      qualityRevision: 'Revision',
      qualityPassedTests: 'Tests passed',
      qualityTest: 'Test',
      qualityResult: 'Result',
      qualityFailedRows: 'Failed rows',
    },
    query: {
      title: 'Query Workspace',
      subtitle: 'Trino query entry for the table picked in the catalog. Query execution and authorization stay with Trino.',
      assetLabel: 'Data asset',
      contextTitle: 'Query context',
      trinoTarget: 'Trino target (catalog.schema.table)',
      starterSql: 'Read-only starter SQL',
      readOnlyNote: 'Read-only. Manager does not execute queries; copy this and run it in a Trino client (the Trino web UI shows status only and cannot run SQL).',
      readOnlyNoteSqlEditor: 'Read-only. Manager does not execute queries. Open in SQL Lab opens a new SQL Lab tab prefilled with this SQL without running it; execution and authorization stay with SQL Lab and Trino.',
      rowLimit: 'Row limit',
      copySql: 'Copy SQL',
      copyFailed: 'Copy failed - select the text manually',
      openInSqlEditor: 'Open in SQL Lab',
      openTrinoStatus: 'Trino status UI',
      trinoStatusHint: 'The Trino web UI shows cluster and query status only; it cannot run SQL',
      emptyState: 'No queryable table assets.',
      noTableSelected: 'Select a table asset.',
      historyTitle: 'Query History',
      historySubtitle: 'Recent upstream Trino query snapshot read as Manager\'s service identity (read-only, handles 503).',
      historyUnavailable: 'Query history adapter is not connected or temporarily unavailable (503).',
      historyPrivacyNotice: 'Notice: this history is an upstream Trino snapshot read with one shared service credential, and every Manager user sees the same content. If that credential is ever allowed to view other users\' queries, those queries appear here too, including their SQL literals (possibly sensitive values). The UI does not guarantee masking and does not check per-caller permissions.',
      historyEmpty: 'No query history reported.',
      historyEmptySqlHistory: 'No queries owned by Manager\'s service identity. Find the queries you ran in SQL Lab under "My query history in SQL Lab" above.',
      historyOwnIdentityNote: 'Trino returns only the calling identity\'s own queries (ADR-0012), so this panel can show only queries owned by Manager\'s service identity and is normally empty.',
      historyOwnIdentitySqlLab: 'Queries you run in SQL Lab are kept in your own SQL Lab query history (dashboard/chart queries and direct Trino clients are not).',
      openSqlHistory: 'My query history in SQL Lab',
      historyColumns: {
        id: 'Query ID',
        sql: 'Query SQL',
        state: 'State',
      },
      readOnlyBadge: 'Read-only starter SQL',
      editorAriaLabel: 'Trino starter SQL editor',
    },
    table: {
      sortBy: 'Sort by {column}, currently {state}',
      sortStateAscending: 'ascending',
      sortStateDescending: 'descending',
      sortStateNone: 'not sorted',
      columnsVisibility: 'Columns visibility',
      showAllColumns: 'Show all columns',
      resetColumns: 'Reset columns',
      rowsCount: '{count} row(s)',
      emptyRows: 'No data to display',
      toggleColumn: 'Toggle {column} visibility',
      page: 'Page {page} of {total}',
      previousPage: 'Previous page',
      nextPage: 'Next page',
    },
    policy: {
      title: 'Security & Policy Compiler',
      subtitle: 'Declarative YAML policies compiled to Keycloak, Trino OPA Rego, and Postgres GRANTs',
      rolesTab: 'Platform Roles',
      catalogsTab: 'Catalog Policies',
      resourcesTab: 'Resource Policies',
      compiledRego: 'Compiled OPA Rego (trino.rego)',
      compiledSql: 'Compiled Postgres DDL (db-roles.sql)',
      identitySource: 'Single Identity Source: Keycloak SSO + OpenLDAP',
      compilerTitle: 'Central Policy Compiler',
      grantedPermissions: 'Granted Permissions:',
      copyCode: 'Copy Code',
      sourceYamlLabel: 'Source YAML:',
      compileTargetsSummary: '→ Target: OPA Rego, PG DDL, Keycloak Mapper',
      grantTrinoAllOperations: 'Trino: All operations',
      grantPostgresCrud: 'Postgres: CRUD on public schema',
      grantFlinkJobs: 'Flink: Submit / Cancel jobs',
      grantTrinoSelectMasked: 'Trino: Select-only (PII masked)',
      grantPostgresSelectOnly: 'Postgres: Select-only',
      grantSupersetDashboard: 'Superset: Dashboard consumer',
      artefactsTab: 'Compiled Artefact Metadata',
      readOnlySection: 'Read-Only Permissions',
      mutatingSection: 'Mutating Permissions',
      readOnlyBadge: 'Read-Only',
      mutatingBadge: 'Mutating',
      noPermissions: 'No permissions granted',
      targetLabel: 'Compile Target',
      hashLabel: 'Content Hash (SHA-256)',
      linesCount: '{count} line(s)',
      metadataSecurityNotice: 'Security principle: Compiled artefact metadata is displayed without exposing raw credentials or configuration text.',
      copyHash: 'Copy Hash',
      includesLabel: 'Includes',
      ldapGroupNameLabel: 'LDAP group name',
      roleBadge: 'ROLE',
      emptyState: 'No policies available',
      compilerVersion: 'policyctl v{version}',
      maskAnnotation: 'mask: {columns}',
      filterAnnotation: 'filter: {filter}',
      unmaskedAnnotation: 'unmasked',
    },
    sso: {
      title: 'Single Sign-On (SSO) Configuration',
      subtitle: 'Declarative authentication specification for Keycloak OIDC and APISIX gateway',
      declaredNoticeTitle: 'Declared Configuration (Git)',
      declaredNoticeDescription: 'This view displays declarative Git configuration from gitops/values/sso.yaml, not live-measured runtime state. Inferred or uncertain data is never presented as authoritative facts.',
      loadedAtLabel: 'Loaded At',
      realmLabel: 'Keycloak Realm',
      issuerLabel: 'OIDC Issuer URL',
      issuerHostLabel: 'Issuer Host',
      endpointsTitle: 'Endpoint Authentication Policies',
      endpointsSubtitle: 'Per-service OIDC authentication modes and path protection rules',
      endpointHost: 'Host',
      endpointClientId: 'Keycloak Client ID',
      protectedPaths: 'Protected Paths',
      bypassPaths: 'Bypass Paths',
      redirectPath: 'Redirect Path',
      logoutPath: 'Logout Path',
      noPaths: 'None',
      notConfiguredTitle: 'Configuration File Not Set',
      notConfiguredMessage: 'The SSO configuration file was not found. Please set the SSO_CONFIG_FILE environment variable or verify the location of gitops/values/sso.yaml.',
      serverDetails: 'Server details',
      modeGatewayOidc: 'Gateway OIDC',
      modeAppOidc: 'App OIDC',
      modeNone: 'No SSO',
      modeExplanationGatewayOidc: 'APISIX gateway enforces openid-connect plugin at the perimeter (protects UIs lacking native auth).',
      modeExplanationAppOidc: 'Application handles OIDC authentication natively via Keycloak client.',
      modeExplanationNone: 'No authentication is enforced at gateway or application level.',
      visitEndpoint: 'Open Endpoint',
      noneClientId: '(None)',
      change: {
        edit: 'Edit',
        editTitle: 'Edit allowed groups: {endpoint}',
        close: 'Close',
        groupsLegend: 'Groups allowed through the gateway',
        requiredHint: 'Required group (cannot be removed)',
        currentUnrestricted: 'Today this endpoint has no group check; selecting groups will start restricting access.',
        unrestricted: '(no group check)',
        writerUnconfigured: 'The Git write path is not configured on this server; previews work but submitting will be refused.',
        reasonLabel: 'Reason (optional)',
        reasonPlaceholder: 'Why is this change needed?',
        preview: 'Preview',
        previewing: 'Previewing...',
        previewTitle: 'Preview of the Git change',
        beforeLabel: 'Before',
        afterLabel: 'After',
        sourceCommit: 'Based on commit',
        submit: 'Open pull request',
        submitting: 'Submitting...',
        submitted: 'Request submitted. A pull request was opened for review.',
        submitInProgress: 'The request was accepted but its pull request is not confirmed yet. Watch the open requests list; do not submit the same selection again.',
        submitEnded: 'The request ended as {stage}. No pull request is open. Check the selection and preview again to submit it as a new request.',
        previewStale: 'The selection changed after the preview. Preview again before submitting.',
        openTitle: 'Open change requests',
        openSubtitle: 'Requests that are not yet applied. Refreshed every 30 seconds.',
        endpointLabel: 'Endpoint',
        createdLabel: 'Created',
        openPr: 'Pull request #{number}',
        noPr: 'No pull request yet',
        mergedNote: 'Merged, awaiting apply. This stays until ArgoCD reports both applications synced to the merge.',
        stageSubmitted: 'Submitted',
        stagePrOpen: 'Pull request open',
        stageUnknownRecovering: 'Recovering',
        stageMerged: 'Merged',
        stageApplied: 'Applied',
        stageRejected: 'Rejected',
        stageFailed: 'Failed',
        cancelRequest: 'Cancel request',
        cancelConfirmTitle: 'Close the pull request and release the lock?',
        cancelReasonLabel: 'Reason (optional)',
        cancelConfirm: 'Yes, cancel request',
        cancelKeep: 'Keep request',
        cancelling: 'Cancelling...',
        serverMessage: 'Server message',
        errStaleBase: 'The base changed, preview again.',
        errOpenRequestExists: 'Another change request is already open. Wait for it or cancel it first.',
        errGitWriterUnconfigured: 'The Git write path is not configured, so nothing can be submitted yet.',
        errAuditUnavailable: 'The audit store is unavailable. Nothing was changed; try again later.',
        errConsumerNotDeployed: 'The SSO change consumer is not deployed yet.',
        errNoEffectiveChange: 'This selection does not change anything.',
        errPatchRejected: 'The server rejected this selection.',
        errRequestNotActive: 'This request is no longer active.',
        errGithubUnavailable: 'GitHub could not be reached. The request was left as it was; try again.',
        errForbidden: 'Only members of the admins group can change SSO groups.',
        errIdempotencyMismatch: 'This request key was already used for a different selection. Preview again.',
        errIdempotencyKeyCollision: 'The request key collided with an earlier request. A new key was created; submit again.',
        errRequestInFlight: 'The request was submitted moments ago and may still be creating its pull request. Retry shortly.',
        errGeneric: 'The request failed.',
      },
    },
    status: {
      healthy: 'Healthy',
      degraded: 'Degraded',
      stale: 'Stale',
      unknown: 'Unknown',
      unavailable: 'Unavailable',
    },
    alerts: {
      title: 'Platform alerts',
      subtitle: 'Alerts Alertmanager delivered to the internal portal (Beluga Manager): firing and recently resolved',
      authorityNotice: 'Alertmanager is the authority on alert state. This view shows what the portal received; resolved alerts are kept for 30 days.',
      stateLabel: 'State',
      stateActive: 'Firing',
      stateResolved: 'Resolved',
      stateAll: 'All',
      severityFilterLabel: 'Severity',
      allSeverities: 'All severities',
      severityNames: { critical: 'Critical', warning: 'Warning', info: 'Info', unknown: 'Unclassified' },
      statusFiring: 'Firing',
      statusResolved: 'Resolved',
      startedLabel: 'Started',
      endedLabel: 'Ended',
      lastReceivedLabel: 'Last received',
      runbookLink: 'Runbook',
      staleLabel: 'Not re-delivered for over 12 hours: it may already be resolved',
      emptyState: 'No alerts match.',
      unavailable: 'The alert store is unavailable (portal receiver off or the Manager database is unreachable).',
      heartbeatTitle: 'Alerting pipeline heartbeat (Watchdog)',
      heartbeatOk: 'OK',
      heartbeatStale: 'Late',
      heartbeatNever: 'Never received',
      heartbeatLastSeen: 'Last received',
    },
    severity: {
      info: 'Info',
      warning: 'Warning',
      error: 'Error',
    },
    common: {
      status: 'Status',
      healthy: 'Healthy',
      degraded: 'Degraded',
      running: 'Running',
      ready: 'Ready',
      version: 'Version',
      endpoint: 'Endpoint',
      refresh: 'Refresh',
      language: 'Language',
      openInNewTab: 'Open in new tab',
      theme: 'Theme',
      lightMode: 'Light (Default)',
      darkMode: 'Dark Mode',
      figmaSpec: 'Figma Design System',
      figmaConnected: 'Figma DS Linked',
      loading: 'Loading...',
      editorLoading: 'Loading SQL editor...',
      editorLoadFailed: 'The SQL editor failed to load. The SQL is shown below as plain text.',
      retry: 'Retry',
      loadError: 'Failed to load data',
      errorsCount: '{count} error(s)',
      warningsCount: '{count} warning(s)',
      copied: 'Copied',
      themeLight: 'Light',
      themeDark: 'Dark',
      cluster: 'Cluster',
      controlPlane: 'Control Plane',
      gatewayLabel: 'Gateway:',
      targetLabel: 'Target:',
    },
    figmaModal: {
      title: 'Beluga Design System (Figma Spec)',
      subtitle: 'WCAG AAA High-Contrast & Dual-Theme Tokens',
      contrastPrinciples: 'Figma Readability Principles & High-Contrast Layering',
      contrastDescription: 'Contrast ratio maintained at 7:1 (WCAG AAA) across both dark and light modes to maximize legibility for table grids, pipeline topology, and SQL editor across token layers (Canvas → Surface → Card → Control).',
      tokensComparison: 'Design Tokens Comparison:',
      contrastVerified: 'High-Contrast Verified',
      lightModeTitle: 'Light Mode',
      darkModeTitle: 'Dark Mode',
      defaultTag: 'Default',
      layeredTag: 'Layered',
      specLabel: 'Beluga UI Design System Specification',
      openInFigma: 'Open Design in Figma',
      tokenCanvas: 'Canvas',
      tokenSurfaceCard: 'Surface Card',
      tokenTextPrimary: 'Text Primary',
      tokenAccentCyan: 'Accent Cyan',
    },
    graph: {
      graphView: 'Graph View',
      tableView: 'Table View',
      nodesTitle: 'Nodes',
      edgesTitle: 'Connections',
      nodeLabel: 'Node',
      typeLabel: 'Type',
      statusLabel: 'Status',
      connectionsLabel: 'Connections',
      sourceLabel: 'Source',
      targetLabel: 'Target',
      relationLabel: 'Relation',
      confidenceLabel: 'Confidence',
      keyboardHint: 'Press Tab to enter the graph, arrow keys to move between nodes, Enter or Space to select',
      emptyState: 'No nodes or connections to display',
      textAlternative: 'Accessible table alternative for graph topology',
      viewDetails: 'View details',
      selectedNode: 'Selected Node',
      summary: 'Topology graph with {nodes} nodes and {edges} connections',
      edgeLabel: '{source} connects to {target}',
      dataIssuesNotice: 'Graph data issues: {duplicates} duplicate id(s) ignored (first occurrence kept), {dangling} connection(s) to missing nodes omitted',
    },
    auth: {
      loginTitle: 'Sign in to Beluga Manager',
      loginDescription: 'Sign in with your organization SSO (Keycloak) account to use the Manager API.',
      loginButton: 'Sign in with SSO',
      redirecting: 'Redirecting to sign-in…',
      signingIn: 'Signing in...',
      sessionExpired: 'Your session expired or was rejected. Please sign in again.',
      loggedOut: 'You have signed out.',
      loginFailed: 'Sign-in failed',
      loginStateMismatch: 'This sign-in request expired or was started in another tab. Please sign in again in this tab.',
      userLabel: 'User',
      groupsLabel: 'Groups',
      noGroups: 'No groups',
      logout: 'Sign out',
      loginDisabled: 'Login disabled',
      loginDisabledHint: 'No oidc section in /config.json, so API calls are sent without credentials (local development mode).',
      fixtureData: 'Fixture data',
      fixtureDataHint: 'Some components are in stub mode, so built-in fixture data is shown (not live state). Stub components: ',
      forbiddenTitle: 'Access denied',
      forbiddenDescription: 'You are signed in but not permitted to view this data (HTTP 403). Ask an administrator about the required group membership.',
    },
  },
};
