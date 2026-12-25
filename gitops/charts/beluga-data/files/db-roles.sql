-- PostgreSQL D19 Composite Role Hierarchy & D20 LDAP User Roles
-- Spec: docs/superpowers/specs/2026-08-09-beluga-data-platform-design.md §10.1 & §10.2
-- This Job is rerun by ArgoCD on every sync; the generated grants are idempotent.

-- Prelude (hand-maintained): fail on the first SQL error even outside the generated body.
\set ON_ERROR_STOP on

-- BEGIN GENERATED BODY: policyctl compile policies --out <dir> / roles.sql
-- 자동 생성 — 직접 수정하지 말 것. 원천: policies/*.yaml

-- 1. 권한 롤 (NOLOGIN, 상속 가능)
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'admins') THEN
    CREATE ROLE admins WITH NOLOGIN INHERIT;
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'analysts') THEN
    CREATE ROLE analysts WITH NOLOGIN INHERIT;
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'engineers') THEN
    CREATE ROLE engineers WITH NOLOGIN INHERIT;
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'maintainers') THEN
    CREATE ROLE maintainers WITH NOLOGIN INHERIT;
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'quality_readers') THEN
    CREATE ROLE quality_readers WITH NOLOGIN INHERIT;
  END IF;
END $$;
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'transformers') THEN
    CREATE ROLE transformers WITH NOLOGIN INHERIT;
  END IF;
END $$;

-- 2. 롤 상속 (D19)
GRANT engineers TO admins;
GRANT analysts TO engineers;

-- 3. 스키마 및 테이블 권한 (allow-by-role, 명시적 GRANT만)
GRANT USAGE ON SCHEMA public TO analysts;
GRANT USAGE ON SCHEMA public TO engineers;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.customers TO engineers;
GRANT SELECT ON TABLE public.orders TO analysts;
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE public.orders TO engineers;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO engineers;

-- 4. LOGIN 계정 (D20, LDAP uid — 하이픈 보존, toPgRole() 미적용)
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga-admin') THEN
    CREATE ROLE "beluga-admin" WITH LOGIN INHERIT;
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga-analyst') THEN
    CREATE ROLE "beluga-analyst" WITH LOGIN INHERIT;
  END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga-engineer') THEN
    CREATE ROLE "beluga-engineer" WITH LOGIN INHERIT;
  END IF;
END $$;

-- 5. LOGIN 계정을 정책 롤에 바인딩
GRANT admins TO "beluga-admin";
GRANT analysts TO "beluga-analyst";
GRANT engineers TO "beluga-engineer";

-- 6. CONNECT 권한 (테이블 그랜트 + 해당 DB의 LOGIN memberOf 교집합에서 유도)
GRANT CONNECT ON DATABASE shop TO analysts;
GRANT CONNECT ON DATABASE shop TO engineers;
-- END GENERATED BODY

-- Epilogue (hand-maintained, ADR-0013): only what policies/ cannot express. Everything the
-- compiler can generate (policy roles, D20 LOGIN accounts from policies/logins.yaml, their
-- memberships, CONNECT, schema/table/sequence grants) is declared in policies/ instead.
-- tests/14-policy-compiler-seam.sh pins E1 and the E2 block as exact normalized text
-- (comment lines ignored): adding, removing or changing any statement here fails the seam test.

-- E1. Bootstrap wiring (spec §10.2 D-I, ADR-0013 D-PGEPI-2): the CNPG bootstrap owner and
-- service login beluga_admin joins admins, and admins keeps database-level ALL on shop
-- (CONNECT, CREATE, TEMPORARY — this also covers admins' CONNECT, which the generated body
-- does not repeat). Kept verbatim; narrowing ALL is a separate least-privilege decision.
GRANT admins TO beluga_admin;
GRANT ALL PRIVILEGES ON DATABASE shop TO admins;

-- E2. Task 18 마이그레이션: 구버전이 만든 D19 특권 롤(beluga_analyst/beluga_engineer)을 정리한다.
-- 멱등 — 이미 정리된 클러스터에서는 IF EXISTS가 전부 거짓이라 아무 것도 하지 않는다.
-- beluga_admin은 정리 대상이 아니다: D19 특권 롤로 실제로 존재해 본 적이 없다(구스크립트의
-- `CREATE ROLE beluga_admin` 시도는 CNPG owner 선점으로 IF NOT EXISTS에 걸려 항상 스킵됐다).
-- beluga_admin에 남아있는 기존 직접 GRANT(3번 구버전이 TO beluga_admin으로 준 것들)는 일부러
-- 건드리지 않는다 — REVOKE ALL ON DATABASE/REVOKE CONNECT를 서비스 계정에 잘못 실행하면 실행
-- 중인 Airflow/Superset/OpenMetadata/Lakekeeper 연결을 그 자리에서 끊을 위험이 있고, E1의
-- admins 멤버십과 중복돼도 해가 없다(같은 권한을 두 경로로 받을 뿐) — 안전보다 정리를
-- 앞세우지 않는다.
DO $$
BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga_engineer') THEN
    -- 구 default privileges 항목을 먼저 지운다 — 남아있으면 DROP ROLE이 dependency 에러로 실패한다.
    ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM beluga_engineer;
    REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM beluga_engineer;
    REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM beluga_engineer;
    REVOKE CONNECT ON DATABASE shop FROM beluga_engineer;
    REVOKE USAGE ON SCHEMA public FROM beluga_engineer;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga_analyst') THEN
      REVOKE beluga_analyst FROM beluga_engineer;
    END IF;
    REVOKE beluga_engineer FROM "beluga-engineer";
    REVOKE beluga_engineer FROM "beluga-admin";
    DROP ROLE beluga_engineer;
  END IF;
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga_analyst') THEN
    REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM beluga_analyst;
    REVOKE CONNECT ON DATABASE shop FROM beluga_analyst;
    REVOKE USAGE ON SCHEMA public FROM beluga_analyst;
    REVOKE beluga_analyst FROM "beluga-analyst";
    DROP ROLE beluga_analyst;
  END IF;
END $$;
