-- Complete days only: the as-of day is still under way, so its spend is not yet the day's.
select
    client_id,
    platform,
    month,
    count(distinct campaign_id) as campaigns,
    {{ report_metrics() }}
from {{ ref('fct_campaign_days') }}
where day <= {{ days_before(as_of_date(), 1) }}
group by client_id, platform, month
