# D-PII-2 (issue #8): runtime checks of the DEPLOYED trino.rego with the OPA version the chart runs
# (tests/test_trino_opa_policy.py). Access is not widened: analysts stay denied on the PII table,
# a table that is not declared in policies/resources.yaml is denied to every group (default deny),
# and no column of the PII table is masked because no masked grant exists yet (owner decision D3
# in docs/pii-classification-enforcement.md).
package trino_deployed_test

import rego.v1

import data.trino

select(groups, schema, table) := {
	"context": {"identity": {"user": "u", "groups": groups}},
	"action": {
		"operation": "SelectFromColumns",
		"resource": {"table": {"catalogName": "iceberg", "schemaName": schema, "tableName": table, "columns": ["x"]}},
	},
}

column(groups, schema, table, col) := {
	"context": {"identity": {"user": "u", "groups": groups}},
	"action": {
		"operation": "GetColumnMask",
		"resource": {"column": {"catalogName": "iceberg", "schemaName": schema, "tableName": table, "columnName": col, "columnType": "varchar"}},
	},
}

test_analyst_denied_on_pii_table if {
	not trino.allow with input as select(["analysts"], "lake", "customers")
}

test_engineer_and_admin_read_pii_table if {
	trino.allow with input as select(["analysts", "engineers"], "lake", "customers")
	trino.allow with input as select(["admins"], "lake", "customers")
}

test_analyst_reads_internal_and_derived_tables if {
	trino.allow with input as select(["analysts"], "lake", "orders")
	trino.allow with input as select(["analysts"], "lake", "events_enriched")
	trino.allow with input as select(["analysts"], "silver_shop", "orders")
	trino.allow with input as select(["analysts"], "gold_shop", "daily_revenue")
}

test_undeclared_table_denied_to_every_group if {
	not trino.allow with input as select(["analysts"], "lake", "customers_v2")
	not trino.allow with input as select(["analysts", "engineers"], "lake", "customers_v2")
	not trino.allow with input as select(["admins"], "lake", "customers_v2")
	not trino.allow with input as select(["analysts"], "silver_shop", "customers")
}

test_no_identity_is_denied if {
	not trino.allow with input as select([], "lake", "orders")
}

test_no_mask_is_emitted_while_no_masked_grant_exists if {
	not trino.columnMask with input as column(["analysts"], "lake", "customers", "email")
	not trino.columnMask with input as column(["analysts", "engineers"], "lake", "customers", "email")
}

# issue #14: only admins may view and kill other users' queries.
query_owner_ops := {"ViewQueryOwnedBy", "FilterViewQueryOwnedBy", "KillQueryOwnedBy"}

query_of_another_user(groups, op) := {
	"context": {"identity": {"user": "u", "groups": groups}},
	"action": {"operation": op, "resource": {"user": {"user": "someone-else", "groups": ["analysts"]}}},
}

test_admin_views_and_kills_other_users_queries if {
	every op in query_owner_ops {
		trino.allow with input as query_of_another_user(["admins"], op)
	}
}

test_only_admins_view_or_kill_other_users_queries if {
	every op in query_owner_ops {
		every groups in [["analysts"], ["analysts", "engineers"], ["engineers"], ["transformers"], ["maintainers"], ["unknown"], []] {
			not trino.allow with input as query_of_another_user(groups, op)
		}
	}
}

# ADR-0015 D-DQC-2: the Manager's quality reader reads one table and lists nothing.
test_quality_reader_reads_only_the_dbt_audit_table if {
	trino.allow with input as select(["quality_readers"], "gold_shop", "dbt_run_audit")
	every target in [
		["gold_shop", "daily_revenue"], ["silver_shop", "orders"], ["lake", "orders"], ["lake", "customers"],
		["lake", "events_enriched"], ["gold_shop", "dbt_run_audit$snapshots"], ["information_schema", "tables"],
	] {
		not trino.allow with input as select(["quality_readers"], target[0], target[1])
	}
}

test_only_the_quality_reader_role_gained_the_audit_table if {
	every groups in [["analysts"], ["maintainers"], ["unknown"], []] {
		not trino.allow with input as select(groups, "gold_shop", "dbt_run_audit")
	}
}

test_quality_reader_cannot_list_write_or_see_queries if {
	table := {"table": {"catalogName": "iceberg", "schemaName": "gold_shop", "tableName": "dbt_run_audit"}}
	every op in ["ShowColumns", "FilterTables", "InsertIntoTable", "DeleteFromTable", "DropTable"] {
		not trino.allow with input as {"context": {"identity": {"user": "u", "groups": ["quality_readers"]}}, "action": {"operation": op, "resource": table}}
	}
	every op in query_owner_ops {
		not trino.allow with input as query_of_another_user(["quality_readers"], op)
	}
}
