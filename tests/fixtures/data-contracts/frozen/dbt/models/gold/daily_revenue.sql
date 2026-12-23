-- Contract-enforced (schema.yml). completed_order_count is cast to bigint because
-- DuckDB widens sum(integer) to HUGEINT while Trino returns BIGINT; on Trino the cast
-- is a no-op and on DuckDB it narrows a count that cannot exceed count(*) (BIGINT).
select
  cast(updated_at as date) as order_date,
  count(*) as order_count,
  cast(sum(case when status = 'completed' then 1 else 0 end) as bigint)
    as completed_order_count,
  cast(sum(case when status = 'completed' then total_amount else 0 end)
    as decimal(18,2)) as completed_revenue
from {{ ref('orders') }}
group by cast(updated_at as date)
