# Beluga Data Platform Makefile

.PHONY: up down status test test-agent test-qa-report dbt-check lint validate validate-parallel drift-live clean help release-evidence release-evidence-verify release-evidence-dryrun release-preflight release-pull-check acceptance-report column-lineage-pr-impact

help:
	@echo "Beluga Data Platform Helper Targets:"
	@echo "  make up         - Host RAM 감지 후 전체 클러스터 기동 및 GitOps 배포"
	@echo "  make down       - Vagrant VM 전체 삭제"
	@echo "  make status     - VM 및 K8s 클러스터 파드 상태 확인"
	@echo "  make test       - tests/ 전체 검증 스크립트 실행 (라이브 클러스터 필요)"
	@echo "  make test-agent - Operations Agent policy/security 단위 검증"
	@echo "  make test-qa-report - Release QA report generator 회귀 검증"
	@echo "  make dbt-check  - dbt DuckDB fixture 빌드·Gold 차단·Trino 오프라인 parse (DBT_BIN 선택 가능)"
	@echo "  make lint       - shellcheck 및 helm lint 검증"
	@echo "  make validate   - helm template 렌더 + YAML 문법 + 정적 preflight 검증 (클러스터 불필요, CI용)"
	@echo "  make release-evidence - 릴리스 SBOM/증적 번들 생성 (RELEASE_VERSION, RELEASE_COMMIT 필요, Issue #100)"
	@echo "  make validate-parallel - make validate와 같은 검사를 여러 개씩 동시에 실행 (VALIDATE_JOBS로 개수 지정, CI가 사용)"
	@echo "  make drift-live - 라이브 클러스터 GitOps drift 읽기 전용 점검 (KUBECONFIG 필요, Issue #39; validate에 포함되지 않음)"
	@echo "  make release-preflight - 릴리스 사전 점검: validate + RELEASE_REV 대비 라이브 drift + 인증서/CA 신뢰 검사 (프로모션 전=현재 배포된 SHA, 동기화 후=릴리스 SHA; KUBECONFIG 필수, Issue #39 T7)"
	@echo "  make acceptance-report - 릴리스 인수 실행·보고서: run-all 매트릭스 항목을 하나씩 실행해 로그·results.json·qa-input.json·qa-report.md 생성 (RELEASE_REV, KUBECONFIG 필수; PREFLIGHT_META 생략 시 release-preflight가 not-run=fail이라 항상 exit 1, Issue #23)"
	@echo "  make release-pull-check - 릴리스 직전: 모든 digest 고정 이미지가 레지스트리에 남아 있는지 확인 (네트워크 필요, CI 미포함, Issue #777)"
	@echo "  make tools-check - tools/ Rust 워크스페이스 fmt·clippy·test·의존성 라이선스·골든 벡터 (cargo·crates.io·python3 필요, Issue #77/#44; validate에 포함되지 않음)"
	@echo "  make clean      - 임시 파일 및 Kubeconfig 캐시 삭제"

up:
	bash scripts/up.sh

down:
	vagrant destroy -f

status:
	vagrant status
	@if [ -f .kube/config ]; then \
		KUBECONFIG=.kube/config kubectl get nodes -o wide; \
		KUBECONFIG=.kube/config kubectl get pods -A; \
	fi

test:
	bash tests/run-all.sh

test-agent:
	python3 tests/13-operations-agent-security.py

test-qa-report:
	python3 tests/test_release_qa_report.py

export DBT_BIN ?= dbt
dbt-check:
	python3 scripts/ci/check-dbt-project.py

# Issue #19: compares BASE_SHA with HEAD_SHA (env); writes to $GITHUB_STEP_SUMMARY, else stdout.
column-lineage-pr-impact:
	@python3 scripts/ci/column-lineage-pr-impact.py

lint:
	@echo "Running shellcheck..."
	find scripts/ tests/ demo/ csp/ -name "*.sh" -exec shellcheck {} +
	@echo "Running helm lint..."
	helm lint gitops/charts/beluga-platform
	helm lint gitops/charts/beluga-data

# 클러스터 없이 도는 정적 검증 (CI용) — "렌더 통과"만 증명하고 런타임 동작은
# 증명하지 않는다 (docs/development.md 검증 레벨 구분 참고).
# (#78) API_CONTRACT_BASE_REF / API_CONTRACT_REQUIRE_BASE는 환경 변수로만 check-api-contract-drift.py와
# check-domain-api-compat.py(#251)에 전달한다. 레시피 줄에 보간하지 않는다 (따옴표가 든 ref가 셸 인용을 탈출한다).
validate:
	@echo "Checking static column lineage and negative fixtures (Issue #88)..."
	python3 tests/test_column_lineage.py
	python3 tests/test_column_lineage_dbt.py
	python3 scripts/ci/check-column-lineage.py --check
	python3 tests/test_column_lineage_impact.py
	python3 tests/test_column_lineage_pr_impact.py
	python3 scripts/ci/check-column-lineage-sensitivity.py
	@echo "Checking static governance report from the registry (Issue #19 task 2)..."
	python3 tests/test_governance_report.py
	python3 scripts/ci/check-governance-report.py --check
	@echo "Checking Lakekeeper authorization render contract..."
	bash tests/15-lakekeeper-authz-render.sh
	@echo "Checking Flink signer token-exchange render contract..."
	bash tests/17-flink-signer-token-exchange-render.sh
	@echo "Checking BELUGA_PROFILE validation..."
	bash tests/18-profile-validation.sh
	@echo "Checking Kakao Cloud overlay static contract..."
	bash tests/19-kakao-overlay-static.sh
	@echo "Checking profile GitOps static contract..."
	bash tests/26-profile-gitops-static.sh
	@echo "Checking OpenMetadata confidential OIDC auth render contract..."
	bash tests/21-openmetadata-auth-render.sh
	@echo "Rendering beluga-platform chart..."
	helm template gitops/charts/beluga-platform > /dev/null
	@echo "Rendering beluga-data chart..."
	helm template gitops/charts/beluga-data > /dev/null
	@echo "Validating YAML syntax (policies/, gitops/apps/, gitops/values/)..."
	python3 scripts/ci/validate-yaml.py policies gitops/apps gitops/values
	@echo "Checking VERSIONS.md against rendered manifest image tags..."
	python3 scripts/ci/check-version-consistency.py
	@echo "Checking VERSIONS.md license policy..."
	python3 scripts/ci/check-license-policy.py
	@echo "Checking ODCS data contract profile and DDL drift (Issue #91)..."
	python3 scripts/ci/check-data-contracts.py --self-test
	@echo "Checking representative data schema standards (Issue #33)..."
	python3 scripts/ci/check-data-standards.py
	python3 tests/test_data_standards_lineage_edges.py
	@echo "Checking every contracts/apis/<dir> contract: drift, version-bump rule, renamed/removed contracts (Issue #78)..."
	python3 scripts/ci/check-api-contract-drift.py --all
	python3 tests/test_api_contract_drift.py
	@echo "Checking Domain API /api/v1 compatibility with the base revision (Issue #251)..."
	python3 scripts/ci/check-domain-api-compat.py
	python3 tests/test_domain_api_compat.py
	@echo "Checking offline external API extractor library (Issue #77 slice)..."
	python3 tests/test_api_extract.py
	@echo "Checking shop CDC source onboarding contract (Issue #71)..."
	python3 scripts/ci/check-source-onboarding.py
	python3 tests/test_source_onboarding.py
	@echo "Checking dbt source columns/types against the Flink sink DDL and PostgreSQL origin (Issues #71, #91)..."
	python3 scripts/ci/check-dbt-source-drift.py
	python3 tests/test_dbt_source_drift.py
	@echo "Checking the dbt CI lock against the dbt image lock (D-DBT-8)..."
	python3 tests/test_dbt_lock_parity.py
	@echo "Checking intake run-record reconciliation fixtures (Issue #82, offline slice)..."
	python3 scripts/intake_reconcile.py tests/fixtures/intake-run-records/good.json > /dev/null
	python3 tests/test_intake_reconcile.py
	python3 tests/test_intake_reconcile_live.py
	@echo "Checking intake negative fixtures fail closed (exit 1 = non-matched verdict, exit 2 = malformed)..."
	@for f in mismatch-missing duplicate-transfer partial-transfer checksum-mismatch snapshot-mismatch duplicate-run-id replay-different-counts quarantined mismatch-flagged pending-reconciling pending-landed no-evidence over-delivery-within-tolerance under-delivery-batch; do python3 scripts/intake_reconcile.py tests/fixtures/intake-run-records/$$f.json > /dev/null 2>&1; rc=$$?; if [ $$rc -ne 1 ]; then echo "intake fixture $$f: expected exit 1, got $$rc"; exit 1; fi; done
	@for f in unknown-source bad-uuid bad-window inconsistent-status committed-without-reconciliation-status non-ascii-snapshot-id non-ascii-timestamp; do python3 scripts/intake_reconcile.py tests/fixtures/intake-run-records/$$f.json > /dev/null 2>&1; rc=$$?; if [ $$rc -ne 2 ]; then echo "intake fixture $$f: expected exit 2, got $$rc"; exit 1; fi; done
	python3 tests/test_cdc_slot_wal_retention.py
	python3 tests/test_shop_producer.py
	python3 tests/test_maintenance_dag.py
	python3 tests/test_flink_ha_handle_guard.py
	python3 tests/test_operator_workload_security_context.py
	python3 tests/test_opensearch_pvc.py
	python3 tests/test_trino_opa_policy.py
	python3 tests/test_trino_mask_e2e.py
	python3 tests/test_kafka_tls_listener.py
	python3 tests/test_kafka_tls_negative.py
	python3 tests/test_flink_sql_submit_guard.py
	python3 tests/test_connect_liveness.py
	python3 tests/test_debezium_secret_ref.py
	python3 tests/test_debezium_connect_image.py
	python3 tests/test_governance_node_placement.py
	python3 tests/test_control_plane_headroom.py
	python3 tests/test_k3s_datastore.py
	python3 tests/test_pod_dns_upstream.py
	python3 tests/test_cluster_dns_ha.py
	python3 tests/test_seaweedfs_sync_writes.py
	python3 tests/test_seaweedfs_backup_copy.py
	python3 tests/test_postgres_restore_drill.py
	python3 tests/test_cnpg_barman_plugin.py
	python3 tests/test_airflow_remote_logging.py
	python3 tests/test_orchestration_netpol.py
	python3 tests/test_analytics_netpol.py
	python3 tests/test_database_netpol.py
	python3 tests/test_streaming_netpol.py
	python3 tests/test_kafka_broker_cli_guard.py
	python3 tests/test_cert_manager_netpol.py
	python3 tests/test_argocd_netpol.py
	python3 tests/test_deny_restart.py
	python3 tests/test_cilium_endpoint_wait.py
	python3 tests/test_pod_log_scan.py
	python3 tests/test_storage_netpol_bucket_standin.py
	python3 tests/test_iam_netpol.py
	python3 tests/test_keycloak_security_audit_render.py
	python3 tests/test_keycloak_client_scopes.py
	python3 tests/test_platform_system_netpol.py
	python3 tests/test_airflow_bounded_shutdown.py
	python3 tests/test_airflow_parallelism_bound.py
	python3 tests/test_airflow_triggerer.py
	python3 tests/test_openldap_tls_hook.py
	@echo "Checking reviewed VERSIONS.md license changes (base optional)..."
	python3 scripts/ci/check-license-change.py $(if $(LICENSE_BASE_REF),--base-ref '$(LICENSE_BASE_REF)')
	@echo "Running static preflight test 11 (Identity plaintext endpoints)..."
	bash tests/11-identity-plaintext-preflight.sh
	@echo "Checking dependency pins, hashes, and negative self-tests..."
	python3 scripts/ci/check-dependency-integrity.py
	@echo "Checking upstream artifact SHA-256 pins fail closed (Issue #103)..."
	python3 scripts/ci/check-upstream-artifacts.py
	@echo "Checking Dockerfile verified downloads and Flink jar substitution (D-UPS-14, Issue #103)..."
	python3 tests/test_dockerfile_verified_downloads.py
	@echo "Checking the Vagrant box pin: exact version, SHA-256 lock, VERSIONS.md (D-UPS-13, Issue #103)..."
	python3 scripts/cluster/vagrant-box-pin.py check
	python3 tests/test_vagrant_box_pin.py
	@echo "Checking pod-start Python locks (D-UPS-8)..."
	python3 scripts/ci/check-runtime-pylocks.py
	python3 tests/test_runtime_pylocks.py
	@echo "Checking pin ratchet base-ref handling (Issue #103)..."
	python3 tests/test_pin_base_ref.py
	@echo "Checking Helm chart version and image pin enforcement (Issue #103)..."
	python3 scripts/ci/check-pin-enforcement.py
	@echo "Checking image digest substitution fails against VERSIONS.md (D-UPS-15, Issue #103)..."
	python3 tests/test_image_digest_lock.py
	@echo "Checking Dockerfile base digest substitution fails against VERSIONS.md (D-UPS-16, Issue #103)..."
	python3 tests/test_dockerfile_base_lock.py
	@echo "Checking no domain-api image built on Node 26.15.0 is pinned (CVE-2026-143945, #757)..."
	python3 tests/test_manager_affected_images.py
	@echo "Checking bootstrap image digests and the upstream image inventory against VERSIONS.md (D-UPS-17, Issue #103)..."
	python3 tests/test_bootstrap_image_lock.py
	@echo "Checking build-time base overrides, ONBUILD and tests/ probe image pins (D-UPS-18, Issue #103)..."
	python3 tests/test_build_override_lock.py
	@echo "Checking content-lock detection escapes (D-UPS-19, Issue #103)..."
	python3 tests/test_content_lock_escapes.py
	@echo "Checking bootstrap image lock follow-ups: kubectl patch, env overrides, Python, Kustomize resources, submodules (D-UPS-20, Issue #103)..."
	python3 tests/test_image_lock_followups.py
	@echo "Checking helm value overrides of chart images (--set, -f, --post-renderer) against VERSIONS.md (D-UPS-25, Issue #103)..."
	python3 tests/test_helm_override_lock.py
	@echo "Checking pinned inputs against the reviewed dependency quarantine list (D-UPS-26, Issue #103)..."
	python3 scripts/ci/check-quarantine.py
	python3 tests/test_quarantine.py
	@echo "Checking VERSIONS.md against NOTICE consistency..."
	python3 scripts/ci/check-notice-consistency.py
	@echo "Checking rendered TLS certificate inventory and renewal policy..."
	python3 scripts/ci/check-certificate-inventory.py
	python3 scripts/ci/check-alerting-pipeline.py
	python3 tests/test_alerting_pipeline_contract.py
	python3 tests/test_cnpg_backup_alerts.py
	python3 tests/test_cnpg_cert_expiry.py
	python3 tests/test_service_down_alerts.py
	python3 tests/test_ca_staleness_alerts.py
	python3 tests/test_ca_trust_freshness.py
	python3 tests/test_alertmanager_receiver.py
	python3 tests/test_alertmanager_portal_receiver.py
	@echo "Checking NetworkPolicy coverage ratchet (Issue #11)..."
	python3 scripts/ci/check-networkpolicy-coverage.py
	@echo "Checking rendered Kubernetes security baseline ratchet (Issue #125)..."
	python3 scripts/ci/check-k8s-security-baseline.py > /dev/null
	python3 tests/15-k8s-security-baseline-inventory.py
	@echo "Checking Makefile vs documented CI stage parity..."
	python3 scripts/ci/check-ci-stage-parity.py
	@echo "Running static preflight test 13 (Flink SQL idempotency)..."
	bash tests/13-flink-sql-idempotent.sh
	@echo "Running static preflight test 14 (Policy compiler seam)..."
	bash tests/14-policy-compiler-seam.sh
	@echo "Running release QA report generator regression tests..."
	python3 tests/test_release_qa_report.py
	@echo "Running live GitOps drift check offline unit tests (Issue #39)..."
	python3 tests/test_live_drift.py
	@echo "Running release preflight wrapper offline unit tests (Issue #39 T7)..."
	python3 tests/test_release_preflight.py
	python3 tests/test_release_certificate_check.py
	@echo "Checking that expired, wrong-hostname and untrusted-CA certificates are refused (#47)..."
	python3 tests/test_tls_rejection.py
	@echo "Running release pull check offline unit tests (Issue #777)..."
	python3 tests/test_release_pull_check.py
	@echo "Running release acceptance runner offline unit tests (Issue #23)..."
	python3 tests/test_acceptance_run.py
	@echo "Checking Manager live RBAC against workload adapter targets..."
	python3 -m unittest tests/test_manager_live_rbac.py
	@echo "Running release license inventory regression tests..."
	python3 -m unittest tests/test_release_license_inventory.py
	@echo "Checking declared resource sizing per profile (Issue #40)..."
	python3 -m unittest tests/test_sizing_report.py
	python3 scripts/generate_sizing_report.py --check
	@echo "Checking rendered image tags are immutable (pinned tag or digest, issue #10)..." && python3 scripts/ci/check-image-tag-immutability.py
	python3 scripts/ci/check-run-all-completeness.py
	@echo "Checking release verification matrix completeness and generated docs (Issue #23)..."
	python3 scripts/ci/check-release-verification-matrix.py
	python3 tests/test_release_verification_matrix.py
	python3 scripts/ci/check-kafka-listener-security.py
	python3 scripts/ci/check-apisix-route-rate-limit.py
	python3 scripts/ci/check-apisix-request-size-limit.py
	python3 scripts/ci/check-apisix-access-log.py
	@echo "Checking manager audit DB render contract (ADR-0009 rollout 3)..."
	python3 scripts/ci/check-manager-db.py
	@echo "Checking manager GitHub writer / ArgoCD reader render contract (ADR-0009 rollout 4)..."
	python3 scripts/ci/check-manager-github.py
	python3 tests/test_manager_catalog_reader_render.py
	python3 tests/test_manager_query_history_render.py
	python3 tests/test_manager_quality_reader_render.py
	@echo "Checking Trino bearer-token audience enforcement (D-TAUD-1)..."
	python3 tests/test_trino_audience_render.py
	python3 tests/test_trino_catalog_token_refresh.py
	@echo "Checking SSO admin login and Superset local admin separation (D-ADMIN-1/2)..."
	python3 tests/test_admin_identity_render.py
	@echo "Checking postgres-main connection budget (D-PGCONN-1)..."
	python3 tests/test_postgres_connection_budget.py
	@echo "Checking postgres-main memory budget (D-PGMEM-1/2)..."
	python3 tests/test_postgres_memory_budget.py
	@echo "Checking Superset metadata DB wiring (D-SSDB-1)..."
	python3 tests/test_superset_metadata_db.py
	python3 tests/test_superset_sql_role.py
	@echo "Checking Manager composition catalog names real workloads (D-MCOMP-1)..."
	python3 tests/test_manager_composition_catalog.py
	python3 scripts/ci/check-identity-bootstrap-ropc.py
	@echo "Checking for secrets in process arguments and Pod specs (Issue #3)..."
	python3 tests/test_secret_argv.py
	python3 tests/test_secret_argv_runtime.py
	python3 scripts/ci/check-secret-argv.py
	@echo "Checking Gateway SSO static contracts (Issue #16/D-SSO)..."
	python3 scripts/ci/check-gateway-sso.py
	@echo "Checking rendered ArgoCD hook revisions and sensitivity (Issue #404)..."
	python3 scripts/ci/check-hook-revisions.py
	@echo "Checking rendered Job shell syntax (openfga on/off)..."
	python3 scripts/ci/check-rendered-shell-syntax.py
	@echo "Checking CloudNativePG Postgres backup configuration (Issue #46)..."
	python3 scripts/ci/check-postgres-backup-config.py
	@echo "Checking SeaweedFS volume limits (Issue #5)..."
	python3 scripts/ci/check-seaweedfs-volume-limits.py
	python3 scripts/ci/check-seaweedfs-fsync.py
	@echo "Checking platform asset inventory drift (Issue #42)..."
	python3 scripts/ci/check-platform-asset-inventory.py
	@echo "Checking external network endpoint inventory ratchet (Issue #36)..."
	python3 scripts/ci/check-external-endpoints.py
	python3 tests/test_external_endpoints.py
	@echo "Checking CI Harden-Runner blocking egress policy (D-CI-EGRESS-1, #103)..."
	python3 scripts/ci/check-harden-runner-policy.py
	python3 tests/test_harden_runner_policy.py
	@echo "Checking active privileged-activity logging controls: OPA decision logs, Keycloak events (Issue #44)..."
	python3 scripts/ci/check-audit-logging-controls.py
	python3 tests/test_audit_logging_controls.py
	@echo "Checking access-trace evidence join fixtures (Issue #9)..."
	python3 tests/test_access_trace.py
	@echo "Checking central audit log store render and judging fixtures (ADR-0016)..."
	python3 tests/test_central_log_store.py
	python3 tests/test_keycloak_login_failure_alert.py
	@echo "Checking query latency judging fixtures (Issue #23)..."
	python3 tests/test_query_latency.py
	@echo "Checking security control-to-evidence map (Issue #50)..."
	python3 scripts/ci/check-control-evidence-map.py
	python3 tests/test_control_evidence_map.py
	@echo "Checking security exception register (Issue #50 C18, #125 T-017)..."
	python3 scripts/ci/check-security-exceptions.py
	python3 tests/test_security_exceptions.py
	@echo "Running independent-review status helper tests..."
	python3 tests/test_mark_review_pass.py
	@echo "Checking credentials.sh reveals secrets only on request (issue #3)..."
	python3 tests/test_credentials_script.py
	@echo "Running live-test fail-closed regression tests (EXPECTED_NODES, declared Flink)..."
	python3 tests/test_live_test_portability.py
	@echo "Checking bootstrap readiness waits fail closed (D-WAIT-1)..."
	python3 tests/test_bootstrap_waits.py
	python3 tests/test_bootstrap_limitranges.py
	python3 tests/test_infra_limitranges.py
	python3 tests/test_bootstrap_namespace_labels.py
	python3 tests/test_grafana_ini_no_external_calls.py
	python3 tests/test_node_clock_sanity.py
	@echo "Checking node time sync provisioning against the approved sources (Issue #45)..."
	python3 scripts/ci/check-time-sync.py
	python3 tests/test_time_sync_policy.py
	python3 tests/test_pipeline_e2e.py
	@echo "Checking licence texts and source manifests of the Beluga images (Issue #777)..."
	python3 scripts/ci/check-image-source-manifests.py
	python3 tests/test_image_source_manifests.py
	python3 tests/test_image_source_bundle.py
	@echo "Checking the opt-in new-table default-deny live test structure (Issue #8, D-PII-7)..."
	python3 tests/test_new_table_default_deny.py
	@echo "Checking the parallel validate runner records every recipe line and reports failures..."
	python3 tests/test_run_validate_parallel.py
	@echo "Checking release SBOM/evidence bundle fail-closed tests and dry-run (Issue #100)..."
	python3 tests/test_release_evidence.py
	$(MAKE) --no-print-directory release-evidence-dryrun

# Same checks as `validate`, VALIDATE_JOBS at a time (default: CPU count, max 4). The `validate` recipe above stays the
# only list: the runner records it from make and fails closed if the recording is short. CI uses this target.
validate-parallel:
	@python3 scripts/ci/run-validate-parallel.py $(MAKE) --no-print-directory validate

# Issue #100 release evidence. Real release: RELEASE_VERSION=vX.Y.Z RELEASE_COMMIT=<sha>
# (release.yml passes both via env); the build identity (run id/attempt, workflow ref, ref, sha)
# comes from GitHub's default variables, so `release-evidence` fails outside GitHub Actions.
# The dry-run builds and verifies a throwaway bundle from the real repo data with a
# placeholder identity and `builder: local`, never publishing it.
# RELEASE_* are read from the (exported) environment inside the recipe shell, never
# expanded by make into the command text: a tag name is attacker-influenced input
# (shell-injection, review of #181). The scripts re-validate both with a strict regex.
# #31: RELEASE_SAST_DIR holds the Trivy reports + identity of the sast.yml run the release gate verified
# (release.yml downloads them into sast-evidence/); the dry-run uses zero-finding fixtures.
export RELEASE_OUT ?= dist/evidence
export RELEASE_SAST_DIR ?= sast-evidence
release-evidence:
	python3 scripts/release/evidence_bundle.py build --build-identity github-actions --out "$$RELEASE_OUT" --version "$$RELEASE_VERSION" --commit "$$RELEASE_COMMIT" --sast-dir "$$RELEASE_SAST_DIR"

release-evidence-verify:
	python3 scripts/release/evidence_bundle.py verify "$$RELEASE_OUT" $${RELEASE_COMMIT:+--expect-commit "$$RELEASE_COMMIT"}

release-evidence-dryrun:
	@d="$$(mktemp -d)" && trap 'rm -rf "$$d"' EXIT && \
	python3 scripts/release/evidence_bundle.py build --build-identity local --out "$$d/evidence" --version v0.0.0 --commit 0000000000000000000000000000000000000000 --sast-dir tests/fixtures/release/sast && \
	python3 scripts/release/evidence_bundle.py verify --allow-local-build "$$d/evidence"


# Issue #39: read-only (kubectl get only) live drift check; needs a reachable cluster
# (KUBECONFIG) and is deliberately NOT part of `make validate`. Exit 0 clean, 1 unauthorized
# drift, 2 unreachable/malformed input/unverifiable expected revision (add
# DRIFT_ARGS=--skip-if-unreachable to skip an unreachable cluster instead). Without
# --expect-revision the local origin/main must equal `git ls-remote origin main` (else exit 2:
# `git fetch origin` or pass DRIFT_ARGS='--expect-revision <sha>'). DRIFT_ARGS is expanded
# UNQUOTED into the command line: treat it as trusted local operator input only.
drift-live:
	python3 scripts/ops/check-live-drift.py $(DRIFT_ARGS)

# Issue #39 T7: release preflight = KUBECONFIG set, clean tree at HEAD == RELEASE_REV, `make validate`, cluster
# identity from local kubeconfig reads, then the live drift check with --expect-revision RELEASE_REV (never
# --skip-if-unreachable; no passthrough args); writes <evidence>.meta.json. The Applications track HEAD, so run it
# on the currently deployed SHA before promotion and on the release SHA after promotion once ArgoCD has synced.
# Script exit 0 pass, 1 static gates failed / unauthorized drift, 2 tree/cluster/revision unverifiable
# (make itself exits 2 on any failure; the script code is printed as `PREFLIGHT FAIL (exit N)` / `Error N`).
# The JSON evidence goes to PREFLIGHT_OUT (default dist/preflight, gitignored via dist/). RELEASE_REV and
# PREFLIGHT_OUT are read from the environment inside the recipe shell, never expanded by make into the
# command text (same rule as release-evidence); the script re-validates RELEASE_REV as a 40-hex SHA.
export PREFLIGHT_OUT ?= dist/preflight
release-preflight:
	python3 scripts/release/preflight.py --rev "$$RELEASE_REV" --out-dir "$$PREFLIGHT_OUT"

# Issue #777: asks the public registries whether every digest pin still has its manifest. Network-dependent by
# design, so it is a release step (RELEASING.md) and never part of validate or CI.
release-pull-check:
	python3 scripts/release/pull_check.py

# Issue #23 criterion 5: release acceptance run + report. Preconditions as release-preflight (40-hex RELEASE_REV,
# KUBECONFIG set, clean tree at HEAD == RELEASE_REV), then every matrix entry invoked by tests/run-all.sh runs one by
# one (`bash tests/NN-*.sh`, per-test timeout ACCEPTANCE_TIMEOUT seconds, default 1800; no stop at the first
# failure; opt-in entries only with their matrix flag). Writes logs/, results.json, qa-input.json and qa-report.md
# (rendered by scripts/generate_release_qa_report.py) to ACCEPTANCE_OUT (default dist/acceptance/<sha12>-<UTC>/,
# gitignored). PREFLIGHT_META=<preflight .meta.json> adds make:release-preflight as a check; without it that
# release-critical entry is a `fail` check (not run), so omitting PREFLIGHT_META always gives script exit 1.
# --from-results re-checks the preflight meta file (sha256 + verdict) when it still exists. Script exit 0 every release-critical entry ran and passed,
# 1 one failed or was not run, 2 unverifiable; readiness is the report's own verdict. Through make any failure is
# make's exit 2; the script's code is printed as `ACCEPTANCE ... (exit N)` / `Error N`.
# All variables are read from the environment inside the recipe shell, never expanded by make into the command text.
acceptance-report:
	python3 scripts/release/acceptance_run.py --rev "$$RELEASE_REV" --out-dir "$$ACCEPTANCE_OUT" --owner "$$ACCEPTANCE_OWNER" --environment "$$ACCEPTANCE_ENV" --preflight-meta "$$PREFLIGHT_META" --timeout "$$ACCEPTANCE_TIMEOUT"

clean:
	rm -rf .kube/

.PHONY: research-check
research-check:
	python3 scripts/research/check-research-evidence.py

# D-NP-ORCH-2 (#125): the Airflow lock installs offline (--network none) in the pinned Airflow image.
# Needs docker and one ~1 GB image pull, so it is a separate CI step and deliberately NOT part of `make validate`.
.PHONY: airflow-lock-offline
airflow-lock-offline:
	bash scripts/ci/check-airflow-offline-install.sh

# Issue #77/#44: the Rust tools workspace (tools/: data.go.kr extractor, access-log hash chain). The toolchain is pinned in
# tools/rust-toolchain.toml. `cargo fetch` needs crates.io, so it is a separate CI job and deliberately
# NOT part of `make validate`; every later step runs --locked --offline against the fetched Cargo.lock.
# The test suite includes the dependency license allow-list (tools/datagokr/tests/dependency_licenses.rs).
.PHONY: tools-check
tools-check:
	cd tools && cargo fetch --locked
	cd tools && cargo fmt --all --check
	cd tools && cargo clippy --locked --offline --all-targets -- -D warnings
	cd tools && cargo test --locked --offline
	python3 -I tools/access-log-chain/tests/golden_check.py
