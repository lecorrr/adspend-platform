select
    client_id,
    platform,
    month,
    count(distinct campaign_id) as campaigns,
    {{ report_metrics() }}
from {{ ref('fct_campaign_days') }}
group by client_id, platform, month
