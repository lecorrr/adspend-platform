{#
  Every client the warehouse knows: the ones listed now, and any that only the history or the
  budgets still hold, named by their id. The first and last day are the complete ones with
  campaign data.
#}
with listed as (
    select
        client_id,
        client_name
    from {{ ref('stg_clients') }}
),

seen as (
    select
        client_id,
        min(day) as first_day,
        max(day) as last_day
    from {{ ref('fct_campaign_days') }}
    where day <= {{ days_before(as_of_date(), 1) }}
    group by client_id
),

ids as (
    select client_id from listed
    union distinct
    select client_id from seen
    union distinct
    select client_id from {{ ref('stg_budgets') }}
)

select
    ids.client_id,
    coalesce(listed.client_name, ids.client_id) as client_name,
    listed.client_id is not null as is_listed,
    seen.first_day,
    seen.last_day
from ids
left join listed on listed.client_id = ids.client_id
left join seen on seen.client_id = ids.client_id
