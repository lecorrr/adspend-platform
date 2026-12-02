select
    client_id,
    month,
    count(distinct platform) as platforms,
    count(distinct campaign_id) as campaigns,
    {{ report_metrics() }}
from {{ ref('fct_campaign_days') }}
group by client_id, month
