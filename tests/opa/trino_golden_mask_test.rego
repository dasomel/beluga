# D-PII-2 (issue #8): masked access, demonstrated at the policy-engine level. The compiler's golden
# output (manager/packages/policy-compiler/tests/golden/trino.rego, compiled from
# tests/fixtures/sample.yaml and pinned byte-for-byte by compiler-rego.test.ts) contains an analyst
# grant on lake.customers with `columnMask: {email: hash}` and a row filter, next to an engineer
# grant with `allowUnmasked: true`. Evaluated here with the OPA version the chart deploys
# (tests/test_trino_opa_policy.py) to show what Trino receives for each identity.
package trino_golden_mask_test

import rego.v1

import data.trino

column(groups, col) := {
	"context": {"identity": {"user": "u", "groups": groups}},
	"action": {
		"operation": "GetColumnMask",
		"resource": {"column": {"catalogName": "iceberg", "schemaName": "lake", "tableName": "customers", "columnName": col, "columnType": "varchar"}},
	},
}

table(groups) := {
	"context": {"identity": {"user": "u", "groups": groups}},
	"action": {
		"operation": "GetRowFilters",
		"resource": {"table": {"catalogName": "iceberg", "schemaName": "lake", "tableName": "customers"}},
	},
}

test_analyst_gets_the_declared_mask_for_the_sensitive_column if {
	mask := trino.columnMask with input as column(["analysts"], "email")
	mask == {"expression": "to_hex(sha256(cast(email as varbinary)))"}
}

test_engineer_with_allow_unmasked_gets_no_mask if {
	# An engineer token also carries `analysts` (Keycloak expands composites); the analyst
	# grant's mask must still not apply to the engineer.
	not trino.columnMask with input as column(["analysts", "engineers"], "email")
}

test_non_sensitive_column_is_not_masked if {
	not trino.columnMask with input as column(["analysts"], "customer_id")
}

test_analyst_gets_the_row_filter_and_engineer_does_not if {
	filters := trino.rowFilters with input as table(["analysts"])
	filters == {{"expression": "region = 'KR'"}}
	count(trino.rowFilters) == 0 with input as table(["analysts", "engineers"])
}
