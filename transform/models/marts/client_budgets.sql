-- The budgets as a table, so readers of the marts need no access to the landing tables.
select
    client_id,
    month,
    budget_uah
from {{ ref('stg_budgets') }}
