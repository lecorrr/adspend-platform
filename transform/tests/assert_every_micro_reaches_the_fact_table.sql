-- Spend per account is the same in the landing table and in the fact table: the joins on the
-- way may neither drop nor duplicate a row.
with landed as (
    select platform, account_id, sum(spend_micros) as spend_micros
    from {{ source('landing', 'landing_campaign_day') }}
    group by platform, account_id
),

modelled as (
    select platform, account_id, sum(spend_micros) as spend_micros
    from {{ ref('fct_campaign_days') }}
    group by platform, account_id
)

select
    coalesce(landed.platform, modelled.platform) as platform,
    coalesce(landed.account_id, modelled.account_id) as account_id,
    landed.spend_micros as landed_micros,
    modelled.spend_micros as modelled_micros
from landed
full outer join modelled
    on modelled.platform = landed.platform
    and modelled.account_id = landed.account_id
where landed.spend_micros is distinct from modelled.spend_micros
