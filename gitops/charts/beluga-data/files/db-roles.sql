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
-- tests/14-policy-compiler-seam.sh pins E1 as exact normalized text (comment lines ignored):
-- adding, removing or changing any statement here fails the seam test.

-- E1. Bootstrap wiring (spec §10.2 D-I, ADR-0013 D-PGEPI-2): the CNPG bootstrap owner and
-- service login beluga_admin joins admins, and admins keeps CONNECT (which the generated body
-- does not repeat) and TEMPORARY on shop. admins has no database CREATE (D-PGEPI-5, #558): the
-- REVOKE takes it back from clusters where the earlier GRANT ALL ran, and does nothing elsewhere.
-- beluga_admin keeps CREATE as the owner of shop.
GRANT admins TO beluga_admin;
GRANT CONNECT, TEMPORARY ON DATABASE shop TO admins;
REVOKE CREATE ON DATABASE shop FROM admins;

-- beluga_admin의 기존 직접 GRANT(구버전이 준 것)는 일부러 회수하지 않는다: 서비스 계정의 CONNECT를
-- 잘못 REVOKE하면 실행 중인 Airflow/Superset/OpenMetadata/Lakekeeper 연결이 끊긴다. 구 D19 롤
-- 정리 블록(E2)은 ADR-0013 D-PGEPI-4에 따라 제거했다(#558).
